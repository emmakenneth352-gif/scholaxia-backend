using System.IO.Pipes;
using System.Security.AccessControl;
using System.Security.Principal;
using System.Text;
using System.Text.Json;
using SafeLearners.Core;

namespace SafeLearners.Guard;

/// <summary>JSON over named pipe server for the control app and session agent.</summary>
public sealed class PipeServer
{
    private static readonly JsonSerializerOptions JsonOpts = new() { WriteIndented = false };
    private readonly GuardEngine _engine;
    private readonly CancellationToken _token;

    public PipeServer(GuardEngine engine, CancellationToken token)
    {
        _engine = engine;
        _token = token;
    }

    private static NamedPipeServerStream CreatePipe()
    {
        var security = new PipeSecurity();
        security.AddAccessRule(new PipeAccessRule(
            new SecurityIdentifier(WellKnownSidType.LocalSystemSid, null), PipeAccessRights.FullControl, AccessControlType.Allow));
        security.AddAccessRule(new PipeAccessRule(
            new SecurityIdentifier(WellKnownSidType.BuiltinAdministratorsSid, null), PipeAccessRights.FullControl, AccessControlType.Allow));
        security.AddAccessRule(new PipeAccessRule(
            new SecurityIdentifier(WellKnownSidType.AuthenticatedUserSid, null),
            PipeAccessRights.ReadWrite | PipeAccessRights.CreateNewInstance, AccessControlType.Allow));
        return NamedPipeServerStreamAcl.Create(
            SlConstants.GuardPipeName, PipeDirection.InOut,
            NamedPipeServerStream.MaxAllowedServerInstances,
            PipeTransmissionMode.Byte, PipeOptions.Asynchronous, 65536, 65536, security);
    }

    public async Task RunAsync()
    {
        while (!_token.IsCancellationRequested)
        {
            NamedPipeServerStream? pipe = null;
            try
            {
                pipe = CreatePipe();
                await pipe.WaitForConnectionAsync(_token);
                _ = Task.Run(() => HandleConnectionAsync(pipe), _token);
            }
            catch (OperationCanceledException)
            {
                try { pipe?.Dispose(); } catch { }
                break;
            }
            catch (Exception ex)
            {
                SlLog.Write(SlConstants.GuardLogPath, "Pipe accept error: " + ex.Message);
                try { pipe?.Dispose(); } catch { }
                await Task.Delay(500, _token);
            }
        }
    }

    private async Task HandleConnectionAsync(NamedPipeServerStream pipe)
    {
        try
        {
            using (pipe)
            using (var reader = new StreamReader(pipe, Encoding.UTF8, false, 4096, leaveOpen: true))
            using (var writer = new StreamWriter(pipe, new UTF8Encoding(false), 4096, leaveOpen: true) { AutoFlush = true })
            {
                var line = await reader.ReadLineAsync();
                var response = new PipeResponse { Ok = false, Error = "Empty request" };
                if (!string.IsNullOrWhiteSpace(line))
                {
                    try
                    {
                        var request = JsonSerializer.Deserialize<PipeRequest>(line, JsonOpts) ?? new PipeRequest();
                        response = _engine.HandlePipeRequest(request);
                    }
                    catch (Exception ex)
                    {
                        response = new PipeResponse { Ok = false, Error = "Bad request: " + ex.Message };
                    }
                }
                await writer.WriteLineAsync(JsonSerializer.Serialize(response, JsonOpts));
            }
        }
        catch (Exception ex)
        {
            SlLog.Write(SlConstants.GuardLogPath, "Pipe handle error: " + ex.Message);
        }
    }
}
