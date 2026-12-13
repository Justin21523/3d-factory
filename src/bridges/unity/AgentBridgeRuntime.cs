// AgentBridgeRuntime.cs (Unity 6000.4.9f1 Parity with AgentBridge v1, DR-3 Specification)
// Protected by compile symbols so release player builds contain zero AgentBridge code.
#if UNITY_EDITOR || DEVELOPMENT_BUILD || AGENT_BRIDGE_ENABLED
using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Threading;
using UnityEngine;
using UnityEngine.Experimental.Rendering;
using UnityEngine.Rendering;

public interface IAgentSimulatable
{
    void SimReset(int seed);
    void SimApplyAction(string actionJson);
    void SimTick(float fixedDt);
    string SimGetStateJson();
    float[] SimGetVector();
}

public sealed class AgentBridgeRuntime : MonoBehaviour
{
    public const string BridgeVersion = "1.0.0";
    public const string Protocol = "agentbridge-v1";
    public enum ClockMode { STEP_LOCK, PAUSED_CHUNK_STEP, ASYNC_DUAL_CLOCK }

    [SerializeField] private Camera observeCamera;
    [SerializeField] private int captureWidth = 640;
    [SerializeField] private int captureHeight = 360;

    private readonly List<IAgentSimulatable> _simulatables = new();
    private readonly List<Animator> _animators = new();
    private readonly ConcurrentQueue<string> _l0Errors = new();
    private readonly ConcurrentQueue<RpcRequest> _inboundQueue = new();
    private readonly List<string> _warnings = new();

    private TcpListener _listener;
    private TcpClient _activeClient;
    private NetworkStream _activeStream;
    private Thread _acceptThread;
    private volatile bool _running;
    private volatile bool _shuttingDown;

    private RenderTexture _rt;
    private byte[] _latestAsyncJpeg = Array.Empty<byte>();
    private ClockMode _mode = ClockMode.PAUSED_CHUNK_STEP;
    private float _timeScale = 1f;
    private readonly float _fixedDt = 1f / 60f;
    private int _episodeId;
    private int _stepSeq;
    private int _totalTicks;
    private int _droppedStaleActions;

    private struct RpcRequest
    {
        public string IdToken;
        public string Method;
        public string RawLine;
    }

    public void RegisterSimulatable(IAgentSimulatable sim)
    {
        if (sim != null && !_simulatables.Contains(sim)) _simulatables.Add(sim);
    }

    public void RegisterAnimator(Animator anim)
    {
        if (anim != null && !_animators.Contains(anim)) _animators.Add(anim);
    }

    private void Awake()
    {
        Application.logMessageReceivedThreaded += OnUnityLog;
        SetClockMode(ClockMode.PAUSED_CHUNK_STEP, 1f);

        if (SystemInfo.graphicsDeviceType != GraphicsDeviceType.Null && observeCamera != null)
        {
            _rt = new RenderTexture(captureWidth, captureHeight, 24, RenderTextureFormat.ARGB32);
            observeCamera.targetTexture = _rt;
            observeCamera.enabled = false;
        }

        StartTcpBridge();
    }

    private void StartTcpBridge()
    {
        int port = 0;
        string envPort = Environment.GetEnvironmentVariable("AGENT_BRIDGE_PORT");
        if (!string.IsNullOrEmpty(envPort) && int.TryParse(envPort, out int parsed))
        {
            port = parsed;
        }

        _listener = new TcpListener(IPAddress.Loopback, port);
        _listener.Start();
        _running = true;

        int boundPort = ((IPEndPoint)_listener.LocalEndpoint).Port;
        _acceptThread = new Thread(AcceptLoop) { IsBackground = true, Name = "AgentBridgeAccept" };
        _acceptThread.Start();

        Debug.Log($"AGENT_BRIDGE_READY {{\"host\":\"127.0.0.1\",\"port\":{boundPort},\"bridge_version\":\"{BridgeVersion}\",\"protocol\":\"{Protocol}\"}}");
    }

    private void AcceptLoop()
    {
        while (_running && !_shuttingDown)
        {
            try
            {
                var client = _listener.AcceptTcpClient();
                client.NoDelay = true;
                _activeClient?.Close();
                _activeClient = client;
                _activeStream = client.GetStream();

                using var reader = new StreamReader(_activeStream, Encoding.UTF8, false, 4096, leaveOpen: true);
                while (_running && !_shuttingDown && client.Connected)
                {
                    string line = reader.ReadLine();
                    if (line == null) break;
                    if (string.IsNullOrWhiteSpace(line)) continue;
                    var req = ParseMinimalRpc(line);
                    _inboundQueue.Enqueue(req);
                }
            }
            catch (SocketException)
            {
                break;
            }
            catch (ObjectDisposedException)
            {
                break;
            }
            catch (Exception ex)
            {
                _l0Errors.Enqueue($"AcceptLoop: {ex.Message}");
            }
        }
    }

    private void Update()
    {
        while (_inboundQueue.TryDequeue(out var req))
        {
            HandleRpcOnMainThread(req);
        }
    }

    private void HandleRpcOnMainThread(RpcRequest req)
    {
        try
        {
            string resultJson;
            switch (req.Method)
            {
                case "reset":
                {
                    int seed = ExtractIntField(req.RawLine, "seed", 0);
                    resultJson = CmdReset(seed);
                    break;
                }
                case "step":
                {
                    int defaultTicks = _mode == ClockMode.STEP_LOCK ? 1 : 12;
                    int ticks = Math.Max(1, ExtractIntField(req.RawLine, "ticks", defaultTicks));
                    int reqE = ExtractIntField(req.RawLine, "episode_id", _episodeId);
                    int reqK = ExtractIntField(req.RawLine, "step_seq", _stepSeq);
                    resultJson = CmdStep(req.RawLine, ticks, reqE, reqK);
                    break;
                }
                case "observe":
                {
                    bool includeRgb = ExtractBoolField(req.RawLine, "include_rgb", false);
                    resultJson = CmdObserve(includeRgb);
                    break;
                }
                case "get_telemetry":
                    resultJson = CmdTelemetry();
                    break;
                case "set_clock_mode":
                {
                    string modeStr = ExtractStringField(req.RawLine, "mode", _mode.ToString());
                    float ts = ExtractFloatField(req.RawLine, "time_scale", _timeScale);
                    if (!Enum.TryParse(modeStr, out ClockMode parsedMode))
                    {
                        SendRpcError(req.IdToken, -32602, $"Invalid clock mode: {modeStr}");
                        return;
                    }
                    SetClockMode(parsedMode, ts);
                    resultJson = $"{{\"clock_mode\":\"{_mode}\",\"time_scale\":{_timeScale.ToString(CultureInfo.InvariantCulture)},\"fixed_dt\":{_fixedDt.ToString(CultureInfo.InvariantCulture)}}}";
                    break;
                }
                default:
                    SendRpcError(req.IdToken, -32601, $"Method not found: {req.Method}");
                    return;
            }
            SendRpcResult(req.IdToken, resultJson);
        }
        catch (Exception ex)
        {
            _l0Errors.Enqueue($"RPC({req.Method}): {ex.Message}");
            SendRpcError(req.IdToken, -32000, ex.Message);
        }
    }

    public void SetClockMode(ClockMode mode, float timeScale)
    {
        _mode = mode;
        _timeScale = Mathf.Clamp(timeScale, 0.01f, 100f);
        if (mode == ClockMode.ASYNC_DUAL_CLOCK)
        {
            Time.timeScale = _timeScale;
            Physics.simulationMode = SimulationMode.FixedUpdate;
            Physics.autoSyncTransforms = true;
        }
        else
        {
            Time.timeScale = 0f;
            Physics.simulationMode = SimulationMode.Script;
            Physics.autoSyncTransforms = false;
        }
    }

    private string CmdReset(int seed)
    {
        _episodeId += 1;
        _stepSeq = 0;
        _droppedStaleActions = 0;
        UnityEngine.Random.InitState(seed);
        for (int i = 0; i < _simulatables.Count; i++)
        {
            _simulatables[i].SimReset(seed);
        }
        string obsJson = CmdObserve(false);
        return $"{{\"episode_id\":{_episodeId},\"step_seq\":{_stepSeq},\"seed\":{seed},\"obs\":{obsJson}}}";
    }

    private string CmdStep(string rawActionLine, int ticks, int reqE, int reqK)
    {
        if (_mode == ClockMode.ASYNC_DUAL_CLOCK && (reqE != _episodeId || reqK < _stepSeq))
        {
            _droppedStaleActions += 1;
            string staleObs = CmdObserve(false);
            return $"{{\"episode_id\":{_episodeId},\"step_seq\":{_stepSeq},\"ticks_executed\":0,\"dt\":{_fixedDt.ToString(CultureInfo.InvariantCulture)},\"dropped_stale\":true,\"obs\":{staleObs}}}";
        }

        for (int i = 0; i < _simulatables.Count; i++)
        {
            _simulatables[i].SimApplyAction(rawActionLine);
        }

        if (_mode != ClockMode.ASYNC_DUAL_CLOCK)
        {
            StepDeterministic(ticks);
        }
        _stepSeq += 1;
        _totalTicks += ticks;
        string obsJson = CmdObserve(false);
        return $"{{\"episode_id\":{_episodeId},\"step_seq\":{_stepSeq},\"ticks_executed\":{ticks},\"dt\":{_fixedDt.ToString(CultureInfo.InvariantCulture)},\"dropped_stale\":false,\"obs\":{obsJson}}}";
    }

    public void StepDeterministic(int ticks)
    {
        if (_mode == ClockMode.ASYNC_DUAL_CLOCK) return;
        for (int i = 0; i < ticks; i++)
        {
            for (int j = 0; j < _simulatables.Count; j++) _simulatables[j].SimTick(_fixedDt);
            for (int j = 0; j < _animators.Count; j++) _animators[j].Update(_fixedDt);
            Physics.SyncTransforms();
            Physics.Simulate(_fixedDt);
        }
    }

    private string CmdObserve(bool includeRgb)
    {
        string structured = _simulatables.Count > 0
            ? _simulatables[0].SimGetStateJson()
            : "{\"legal_actions\":[]}";
        var vec = _simulatables.Count > 0 ? _simulatables[0].SimGetVector() : Array.Empty<float>();
        var vecBuilder = new StringBuilder("[");
        for (int i = 0; i < vec.Length; i++)
        {
            if (i > 0) vecBuilder.Append(',');
            vecBuilder.Append(vec[i].ToString(CultureInfo.InvariantCulture));
        }
        vecBuilder.Append(']');

        string frameB64 = "";
        string warnJson = "[]";
        if (includeRgb)
        {
            if (SystemInfo.graphicsDeviceType == GraphicsDeviceType.Null || _rt == null)
            {
                const string w = "include_rgb_skipped: GraphicsDeviceType.Null (-nographics) or missing observeCamera";
                if (!_warnings.Contains(w)) _warnings.Add(w);
                warnJson = $"[\"{EscapeJson(w)}\"]";
            }
            else
            {
                byte[] jpg = CaptureFrameJpeg();
                if (jpg.Length > 0) frameB64 = Convert.ToBase64String(jpg);
            }
        }
        return $"{{\"structured\":{structured},\"vector\":{vecBuilder},\"frame_jpeg\":\"{frameB64}\",\"warnings\":{warnJson}}}";
    }

    // Mode A/B synchronous lockstep capture; Mode C asynchronous double-buffer capture
    public byte[] CaptureFrameJpeg()
    {
        if (_shuttingDown || _rt == null || SystemInfo.graphicsDeviceType == GraphicsDeviceType.Null)
        {
            return Array.Empty<byte>();
        }
        if (_mode == ClockMode.ASYNC_DUAL_CLOCK)
        {
            observeCamera.Render();
            AsyncGPUReadback.Request(_rt, 0, TextureFormat.RGBA32, r =>
            {
                if (!r.hasError && !_shuttingDown)
                {
                    _latestAsyncJpeg = EncodeRgbaToJpeg(r.GetData<byte>().ToArray());
                }
            });
            return _latestAsyncJpeg;
        }
        observeCamera.Render();
        byte[] raw = null;
        var req = AsyncGPUReadback.Request(_rt, 0, TextureFormat.RGBA32, r =>
        {
            if (!r.hasError) raw = r.GetData<byte>().ToArray();
        });
        req.WaitForCompletion();
        return raw == null ? Array.Empty<byte>() : EncodeRgbaToJpeg(raw);
    }

    private byte[] EncodeRgbaToJpeg(byte[] rgba) =>
        ImageConversion.EncodeArrayToJPG(
            rgba,
            GraphicsFormat.R8G8B8A8_SRGB,
            (uint)captureWidth,
            (uint)captureHeight,
            quality: 80
        );

    private string CmdTelemetry()
    {
        var errSb = new StringBuilder("[");
        bool first = true;
        foreach (var e in _l0Errors)
        {
            if (!first) errSb.Append(',');
            first = false;
            errSb.Append('"').Append(EscapeJson(e)).Append('"');
        }
        errSb.Append(']');
        bool isNullGfx = SystemInfo.graphicsDeviceType == GraphicsDeviceType.Null;
        return $"{{\"bridge_version\":\"{BridgeVersion}\",\"protocol\":\"{Protocol}\",\"clock_mode\":\"{_mode}\",\"time_scale\":{_timeScale.ToString(CultureInfo.InvariantCulture)},\"fixed_dt\":{_fixedDt.ToString(CultureInfo.InvariantCulture)},\"episode_id\":{_episodeId},\"step_seq\":{_stepSeq},\"total_ticks\":{_totalTicks},\"dropped_stale_actions\":{_droppedStaleActions},\"headless\":{(isNullGfx ? "true" : "false")},\"errors\":{errSb}}}";
    }

    private void SendRpcResult(string idToken, string resultJson) =>
        SendRawLine($"{{\"jsonrpc\":\"2.0\",\"id\":{idToken},\"result\":{resultJson}}}\n");

    private void SendRpcError(string idToken, int code, string msg) =>
        SendRawLine($"{{\"jsonrpc\":\"2.0\",\"id\":{idToken},\"error\":{{\"code\":{code},\"message\":\"{EscapeJson(msg)}\"}}}}\n");

    private void SendRawLine(string line)
    {
        try
        {
            if (_activeStream != null && _activeClient != null && _activeClient.Connected)
            {
                byte[] bytes = Encoding.UTF8.GetBytes(line);
                _activeStream.Write(bytes, 0, bytes.Length);
                _activeStream.Flush();
            }
        }
        catch (Exception) { }
    }

    private void OnUnityLog(string cond, string stack, LogType type)
    {
        if (type is LogType.Error or LogType.Exception or LogType.Assert)
        {
            _l0Errors.Enqueue($"{type}: {cond}");
        }
    }

    private void OnDestroy()
    {
        _shuttingDown = true;
        _running = false;
        Application.logMessageReceivedThreaded -= OnUnityLog;
        try { _listener?.Stop(); } catch (Exception) { }
        try { _activeClient?.Close(); } catch (Exception) { }
        // Mitigate Unity 6000.4 exit crash (UUM-143136) before releasing RenderTexture
        AsyncGPUReadback.WaitAllRequests();
        if (_rt != null)
        {
            _rt.Release();
            Destroy(_rt);
            _rt = null;
        }
    }

    // --- Minimal zero-dependency JSON field extractors ---
    private static RpcRequest ParseMinimalRpc(string line) => new()
    {
        IdToken = ExtractRawIdToken(line),
        Method = ExtractStringField(line, "method", string.Empty),
        RawLine = line,
    };

    private static string ExtractRawIdToken(string json)
    {
        int idx = json.IndexOf("\"id\"", StringComparison.Ordinal);
        if (idx < 0) return "null";
        int colon = json.IndexOf(':', idx + 4);
        if (colon < 0) return "null";
        int i = colon + 1;
        while (i < json.Length && char.IsWhiteSpace(json[i])) i++;
        if (i >= json.Length) return "null";
        if (json[i] == '"')
        {
            int end = json.IndexOf('"', i + 1);
            return end > i ? json.Substring(i, end - i + 1) : "null";
        }
        int start = i;
        while (i < json.Length && json[i] != ',' && json[i] != '}' && !char.IsWhiteSpace(json[i])) i++;
        return i > start ? json.Substring(start, i - start) : "null";
    }

    private static string ExtractStringField(string json, string key, string fallback)
    {
        string needle = $"\"{key}\"";
        int idx = json.IndexOf(needle, StringComparison.Ordinal);
        if (idx < 0) return fallback;
        int colon = json.IndexOf(':', idx + needle.Length);
        if (colon < 0) return fallback;
        int q1 = json.IndexOf('"', colon + 1);
        if (q1 < 0) return fallback;
        int q2 = json.IndexOf('"', q1 + 1);
        return q2 > q1 ? json.Substring(q1 + 1, q2 - q1 - 1) : fallback;
    }

    private static int ExtractIntField(string json, string key, int fallback)
    {
        string needle = $"\"{key}\"";
        int idx = json.IndexOf(needle, StringComparison.Ordinal);
        if (idx < 0) return fallback;
        int colon = json.IndexOf(':', idx + needle.Length);
        if (colon < 0) return fallback;
        int i = colon + 1;
        while (i < json.Length && char.IsWhiteSpace(json[i])) i++;
        int start = i;
        while (i < json.Length && (char.IsDigit(json[i]) || json[i] == '-')) i++;
        return int.TryParse(json.Substring(start, i - start), out int v) ? v : fallback;
    }

    private static float ExtractFloatField(string json, string key, float fallback)
    {
        string needle = $"\"{key}\"";
        int idx = json.IndexOf(needle, StringComparison.Ordinal);
        if (idx < 0) return fallback;
        int colon = json.IndexOf(':', idx + needle.Length);
        if (colon < 0) return fallback;
        int i = colon + 1;
        while (i < json.Length && char.IsWhiteSpace(json[i])) i++;
        int start = i;
        while (i < json.Length && (char.IsDigit(json[i]) || json[i] == '-' || json[i] == '.')) i++;
        return float.TryParse(json.Substring(start, i - start), NumberStyles.Float, CultureInfo.InvariantCulture, out float v)
            ? v
            : fallback;
    }

    private static bool ExtractBoolField(string json, string key, bool fallback)
    {
        string needle = $"\"{key}\"";
        int idx = json.IndexOf(needle, StringComparison.Ordinal);
        if (idx < 0) return fallback;
        int colon = json.IndexOf(':', idx + needle.Length);
        if (colon < 0) return fallback;
        string rest = json.Substring(colon + 1).TrimStart();
        if (rest.StartsWith("true", StringComparison.Ordinal)) return true;
        if (rest.StartsWith("false", StringComparison.Ordinal)) return false;
        return fallback;
    }

    private static string EscapeJson(string s) =>
        (s ?? string.Empty).Replace("\\", "\\\\").Replace("\"", "\\\"").Replace("\n", "\\n").Replace("\r", "\\r");
}
#endif
