using System.Threading.Channels;

namespace ClearVoice.Api.Services.Transcription;

public interface ITranscriptionQueue
{
    bool Enqueue(Guid fileId);
    ValueTask<Guid> DequeueAsync(CancellationToken ct);
}

public class TranscriptionQueue : ITranscriptionQueue
{
    private readonly Channel<Guid> _channel = Channel.CreateUnbounded<Guid>(new UnboundedChannelOptions
    {
        SingleReader = true,
        SingleWriter = false,
    });

    public bool Enqueue(Guid fileId) => _channel.Writer.TryWrite(fileId);

    public ValueTask<Guid> DequeueAsync(CancellationToken ct) => _channel.Reader.ReadAsync(ct);
}
