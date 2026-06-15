using ClearVoice.Api.Data;
using ClearVoice.Api.Models;
using Microsoft.EntityFrameworkCore;
using Microsoft.Extensions.Options;

namespace ClearVoice.Api.Services;

/// <summary>
/// Background hosted service that polls the TranscriptionJobs table for
/// Pending entries, dispatches them to the Python transcription microservice,
/// and marks them as Processing. Results arrive asynchronously via the
/// /api/internal/transcription/callback endpoint.
/// </summary>
public class TranscriptionWorker(
    IServiceScopeFactory scopeFactory,
    IOptions<TranscriptionOptions> opts,
    ILogger<TranscriptionWorker> logger,
    IHttpClientFactory httpClientFactory)
    : BackgroundService
{
    private readonly TranscriptionOptions _opts = opts.Value;

    protected override async Task ExecuteAsync(CancellationToken ct)
    {
        logger.LogInformation(
            "TranscriptionWorker started — polling every {Interval}s, service={Url}",
            _opts.PollIntervalSeconds, _opts.ServiceUrl);

        while (!ct.IsCancellationRequested)
        {
            try
            {
                await ProcessPendingJobsAsync(ct);
            }
            catch (Exception ex) when (ex is not OperationCanceledException)
            {
                logger.LogError(ex, "TranscriptionWorker poll cycle failed");
            }

            await Task.Delay(TimeSpan.FromSeconds(_opts.PollIntervalSeconds), ct);
        }
    }

    private async Task ProcessPendingJobsAsync(CancellationToken ct)
    {
        using var scope = scopeFactory.CreateScope();
        var db = scope.ServiceProvider.GetRequiredService<AppDbContext>();

        // Claim up to 5 pending jobs atomically
        var jobs = await db.TranscriptionJobs
            .Include(j => j.AudioFile)
            .Where(j => j.Status == TranscriptionStatus.Pending
                     && j.Attempts < _opts.MaxAttempts)
            .OrderBy(j => j.CreatedAt)
            .Take(5)
            .ToListAsync(ct);

        if (jobs.Count == 0) return;

        logger.LogInformation("Dispatching {Count} transcription job(s)", jobs.Count);

        foreach (var job in jobs)
        {
            await DispatchJobAsync(job, db, ct);
        }
    }

    private async Task DispatchJobAsync(
        TranscriptionJob job, AppDbContext db, CancellationToken ct)
    {
        job.Status    = TranscriptionStatus.Processing;
        job.StartedAt = DateTimeOffset.UtcNow;
        job.Attempts++;
        await db.SaveChangesAsync(ct);

        try
        {
            var client = httpClientFactory.CreateClient("TranscriptionService");
            var payload = new
            {
                file_id     = job.AudioFileId.ToString(),
                storage_key = job.AudioFile.StorageKey,
                language    = job.Language,
            };

            var response = await client.PostAsJsonAsync("/transcribe", payload, ct);
            response.EnsureSuccessStatusCode();

            logger.LogInformation(
                "Job dispatched: file_id={FileId} attempt={Attempt}",
                job.AudioFileId, job.Attempts);
        }
        catch (Exception ex)
        {
            logger.LogError(ex, "Dispatch failed for file_id={FileId}", job.AudioFileId);

            // If we've exhausted retries, mark as failed
            if (job.Attempts >= _opts.MaxAttempts)
            {
                job.Status       = TranscriptionStatus.Failed;
                job.ErrorMessage = ex.Message;
                job.CompletedAt  = DateTimeOffset.UtcNow;
            }
            else
            {
                // Back to Pending for next poll cycle
                job.Status = TranscriptionStatus.Pending;
            }

            await db.SaveChangesAsync(ct);
        }
    }
}
