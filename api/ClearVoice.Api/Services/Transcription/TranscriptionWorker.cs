using Amazon.S3;
using Amazon.S3.Model;
using Amazon.TranscribeService;
using Amazon.TranscribeService.Model;
using ClearVoice.Api.Data;
using ClearVoice.Api.Models;
using ClearVoice.Api.Services;
using Microsoft.EntityFrameworkCore;
using Microsoft.Extensions.Options;
using System.Text.Json;

namespace ClearVoice.Api.Services.Transcription;

public class TranscriptionWorker(
    IServiceScopeFactory scopeFactory,
    ITranscriptionQueue queue,
    IAmazonTranscribeService transcribe,
    IAmazonS3 s3,
    [FromKeyedServices("aws-s3")] IAmazonS3 awsS3,
    IHttpClientFactory httpClientFactory,
    IOptions<StorageOptions> storageOptions,
    IOptions<TranscriptionOptions> transcriptionOptions,
    ILogger<TranscriptionWorker> logger) : BackgroundService
{
    private readonly StorageOptions _storageOptions = storageOptions.Value;
    private readonly TranscriptionOptions _transcriptionOptions = transcriptionOptions.Value;

    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        while (!stoppingToken.IsCancellationRequested)
        {
            Guid fileId;
            try
            {
                fileId = await queue.DequeueAsync(stoppingToken);
            }
            catch (OperationCanceledException)
            {
                break;
            }

            try
            {
                await ProcessFileAsync(fileId, stoppingToken);
            }
            catch (Exception ex)
            {
                logger.LogError(ex, "Transcription worker failed for file {FileId}", fileId);
                await MarkFailedAsync(fileId, ex.Message, stoppingToken);
            }
        }
    }

    private async Task ProcessFileAsync(Guid fileId, CancellationToken ct)
    {
        if (!_transcriptionOptions.Enabled)
        {
            logger.LogInformation("Transcription is disabled. Skipping file {FileId}", fileId);
            return;
        }

        // When MinIO is the storage backend, files must be copied to a real AWS S3
        // bucket first because Transcribe only accepts s3:// URIs.
        var isMinioMode = !string.IsNullOrWhiteSpace(_storageOptions.S3.ServiceUrl);
        if (isMinioMode && string.IsNullOrWhiteSpace(_transcriptionOptions.StagingBucket))
        {
            logger.LogWarning(
                "Transcription skipped for file {FileId}: MinIO storage is in use but " +
                "Transcription:StagingBucket is not configured. " +
                "Set Transcription__StagingBucket to an AWS S3 bucket Transcribe can read.",
                fileId);
            return;
        }

        using var scope = scopeFactory.CreateScope();
        var db = scope.ServiceProvider.GetRequiredService<AppDbContext>();
        var audit = scope.ServiceProvider.GetRequiredService<AuditService>();

        var file = await db.AudioFiles.FirstOrDefaultAsync(f => f.Id == fileId, ct);
        if (file is null || file.IsDeleted)
            return;

        if (file.TranscriptionStatus == TranscriptionStatuses.Completed)
            return;

        file.TranscriptionStatus = TranscriptionStatuses.InProgress;
        file.TranscriptionError = null;
        await db.SaveChangesAsync(ct);

        var jobName = $"cv-{file.Id:N}-{DateTimeOffset.UtcNow.ToUnixTimeSeconds()}";
        file.TranscriptionJobName = jobName;
        await db.SaveChangesAsync(ct);

        string mediaUri;
        string? stagingKey = null;

        if (isMinioMode)
        {
            stagingKey = $"transcription-staging/{file.StorageKey}";
            logger.LogInformation(
                "Staging file {FileId} to s3://{Bucket}/{Key} for Transcribe",
                fileId, _transcriptionOptions.StagingBucket, stagingKey);

            var audioBytes = await DownloadFromMinioAsync(file.StorageKey, ct);
            await UploadToAwsAsync(stagingKey, audioBytes, file.ContentType, ct);
            mediaUri = $"s3://{_transcriptionOptions.StagingBucket}/{stagingKey}";
        }
        else
        {
            mediaUri = $"s3://{_storageOptions.S3.BucketName}/{file.StorageKey}";
        }

        try
        {
            var mediaFormat = InferMediaFormat(file.OriginalFilename);
            var startReq = new StartTranscriptionJobRequest
            {
                TranscriptionJobName = jobName,
                LanguageCode = _transcriptionOptions.LanguageCode,
                Media = new Media { MediaFileUri = mediaUri },
                MediaFormat = mediaFormat,
                Settings = new Amazon.TranscribeService.Model.Settings
                {
                    ShowSpeakerLabels = true,
                    MaxSpeakerLabels = 5,
                },
            };

            if (!string.IsNullOrWhiteSpace(_transcriptionOptions.OutputBucketName))
                startReq.OutputBucketName = _transcriptionOptions.OutputBucketName;

            await transcribe.StartTranscriptionJobAsync(startReq, ct);
            logger.LogInformation("Transcribe job {JobName} started for file {FileId}", jobName, fileId);

            var timeoutAt = DateTimeOffset.UtcNow.AddMinutes(Math.Max(1, _transcriptionOptions.MaxWaitMinutes));
            var pollDelay = TimeSpan.FromSeconds(Math.Max(2, _transcriptionOptions.PollIntervalSeconds));

            while (DateTimeOffset.UtcNow < timeoutAt)
            {
                ct.ThrowIfCancellationRequested();

                var statusResp = await transcribe.GetTranscriptionJobAsync(
                    new GetTranscriptionJobRequest { TranscriptionJobName = jobName }, ct);

                var status = statusResp.TranscriptionJob.TranscriptionJobStatus?.Value;
                if (string.Equals(status, "COMPLETED", StringComparison.OrdinalIgnoreCase))
                {
                    var transcriptUri = statusResp.TranscriptionJob.Transcript?.TranscriptFileUri;
                    if (string.IsNullOrWhiteSpace(transcriptUri))
                        throw new InvalidOperationException("AWS Transcribe completed without a transcript URI.");

                    var transcriptText = await DownloadTranscriptTextAsync(transcriptUri, ct);

                    file.TranscriptionStatus = TranscriptionStatuses.Completed;
                    file.TranscriptionText = transcriptText;
                    file.TranscriptionCompletedAt = DateTimeOffset.UtcNow;
                    file.TranscriptionError = null;
                    await db.SaveChangesAsync(ct);

                    await audit.RecordAsync(
                        AuditEventTypes.FileTranscriptionCompleted,
                        userId: "system",
                        username: "system",
                        merchantId: file.MerchantId,
                        fileId: file.Id.ToString(),
                        filename: file.OriginalFilename,
                        detail: $"AWS Transcribe completed ({transcriptText.Length} chars)",
                        ct: ct);

                    logger.LogInformation("Transcription completed for file {FileId}", fileId);
                    return;
                }

                if (string.Equals(status, "FAILED", StringComparison.OrdinalIgnoreCase))
                {
                    var reason = statusResp.TranscriptionJob.FailureReason ?? "AWS Transcribe job failed";
                    await MarkFailedInternalAsync(db, file, reason, ct);
                    return;
                }

                await Task.Delay(pollDelay, ct);
            }

            await MarkFailedInternalAsync(db, file, "Timed out waiting for AWS Transcribe job completion", ct);
        }
        finally
        {
            // Always clean up the staging file whether the job succeeded or failed.
            if (stagingKey is not null && !string.IsNullOrWhiteSpace(_transcriptionOptions.StagingBucket))
            {
                try
                {
                    await awsS3.DeleteObjectAsync(_transcriptionOptions.StagingBucket, stagingKey, ct);
                    logger.LogInformation("Deleted staging file {Key}", stagingKey);
                }
                catch (Exception ex)
                {
                    logger.LogWarning(ex, "Failed to clean up staging file {Key}", stagingKey);
                }
            }
        }
    }

    private async Task<byte[]> DownloadFromMinioAsync(string storageKey, CancellationToken ct)
    {
        using var response = await s3.GetObjectAsync(new GetObjectRequest
        {
            BucketName = _storageOptions.S3.BucketName,
            Key = storageKey,
        }, ct);
        using var ms = new MemoryStream();
        await response.ResponseStream.CopyToAsync(ms, ct);
        return ms.ToArray();
    }

    private async Task UploadToAwsAsync(string key, byte[] bytes, string contentType, CancellationToken ct)
    {
        using var stream = new MemoryStream(bytes);
        await awsS3.PutObjectAsync(new PutObjectRequest
        {
            BucketName = _transcriptionOptions.StagingBucket,
            Key = key,
            InputStream = stream,
            ContentType = contentType,
        }, ct);
    }

    private async Task MarkFailedAsync(Guid fileId, string reason, CancellationToken ct)
    {
        using var scope = scopeFactory.CreateScope();
        var db = scope.ServiceProvider.GetRequiredService<AppDbContext>();
        var file = await db.AudioFiles.FirstOrDefaultAsync(f => f.Id == fileId, ct);
        if (file is null) return;
        await MarkFailedInternalAsync(db, file, reason, ct);
    }

    private static async Task MarkFailedInternalAsync(AppDbContext db, AudioFile file, string reason, CancellationToken ct)
    {
        file.TranscriptionStatus = TranscriptionStatuses.Failed;
        file.TranscriptionError = reason.Length > 1000 ? reason[..1000] : reason;
        await db.SaveChangesAsync(ct);
    }

    private async Task<string> DownloadTranscriptTextAsync(string transcriptFileUri, CancellationToken ct)
    {
        var client = httpClientFactory.CreateClient();
        var json = await client.GetStringAsync(transcriptFileUri, ct);

        using var doc = JsonDocument.Parse(json);
        if (!doc.RootElement.TryGetProperty("results", out var results) ||
            !results.TryGetProperty("transcripts", out var transcripts) ||
            transcripts.GetArrayLength() == 0)
        {
            throw new InvalidOperationException("Unable to parse transcript payload from AWS Transcribe.");
        }

        var transcript = transcripts[0].GetProperty("transcript").GetString();
        return transcript ?? string.Empty;
    }

    private static string InferMediaFormat(string filename) =>
        Path.GetExtension(filename).ToLowerInvariant() switch
        {
            ".mp3" => "mp3",
            ".wav" => "wav",
            ".m4a" => "mp4",
            ".ogg" => "ogg",
            _ => "mp3",
        };
}

