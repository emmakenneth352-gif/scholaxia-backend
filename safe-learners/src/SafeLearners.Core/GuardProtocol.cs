using System.IO.Pipes;
using System.Text;
using System.Text.Json;

namespace SafeLearners.Core;

/// <summary>Line-delimited JSON over the local SafeLearnersGuard named pipe.</summary>
public static class GuardPipeClient
{
    private static readonly JsonSerializerOptions JsonOpts = new() { WriteIndented = false };

    public static PipeResponse? TrySend(PipeRequest request, int timeoutMs = 1500)
    {
        try
        {
            using var client = new NamedPipeClientStream(".", SlConstants.GuardPipeName, PipeDirection.InOut, PipeOptions.None);
            client.Connect(timeoutMs);
            client.ReadMode = PipeTransmissionMode.Byte;
            var line = JsonSerializer.Serialize(request, JsonOpts) + "\n";
            var bytes = Encoding.UTF8.GetBytes(line);
            client.Write(bytes, 0, bytes.Length);
            client.Flush();

            using var reader = new StreamReader(client, Encoding.UTF8, false, 1024, leaveOpen: true);
            var responseLine = reader.ReadLine();
            if (string.IsNullOrWhiteSpace(responseLine)) return null;
            return JsonSerializer.Deserialize<PipeResponse>(responseLine, JsonOpts);
        }
        catch
        {
            return null;
        }
    }

    public static PipeResponse Send(PipeRequest request, int timeoutMs = 1500) =>
        TrySend(request, timeoutMs) ?? new PipeResponse { Ok = false, Error = "SafeLearnersGuard service is not reachable" };
}
