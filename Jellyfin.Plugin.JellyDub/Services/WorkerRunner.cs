using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.Threading;
using System.Threading.Tasks;
using MediaBrowser.Controller.Entities;
using MediaBrowser.Controller.MediaEncoding;
using Microsoft.Extensions.Logging;

namespace Jellyfin.Plugin.JellyDub.Services;

/// <summary>
/// Runs the bundled Python worker for one item and streams its progress back.
/// </summary>
public class WorkerRunner
{
    private readonly ILogger<WorkerRunner> _logger;
    private readonly IMediaEncoder _mediaEncoder;

    public WorkerRunner(ILogger<WorkerRunner> logger, IMediaEncoder mediaEncoder)
    {
        _logger = logger;
        _mediaEncoder = mediaEncoder;
    }

    public async Task<(bool Ok, string Error)> RunAsync(BaseItem item, DubJob job, CancellationToken ct)
    {
        var plugin = Plugin.Instance!;
        var preview = job.Preview;
        var c = preview?.Settings ?? plugin.Configuration;

        var psi = new ProcessStartInfo
        {
            FileName = c.PythonPath,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            UseShellExecute = false,
            CreateNoWindow = true
        };
        psi.Environment["PYTHONUNBUFFERED"] = "1";

        // Use the same ffmpeg Jellyfin uses (jellyfin-ffmpeg is normally not on PATH).
        if (!string.IsNullOrEmpty(_mediaEncoder.EncoderPath))
        {
            psi.Environment["JELLYDUB_FFMPEG"] = _mediaEncoder.EncoderPath;
        }

        if (!string.IsNullOrEmpty(_mediaEncoder.ProbePath))
        {
            psi.Environment["JELLYDUB_FFPROBE"] = _mediaEncoder.ProbePath;
        }

        var a = psi.ArgumentList;

        // name=value, so a negative number can't be mistaken for an option.
        void Num(string name, double value) => a.Add(name + "=" + value.ToString("0.####", CultureInfo.InvariantCulture));

        a.Add(plugin.WorkerScriptPath);
        a.Add("--input"); a.Add(item.Path);
        a.Add("--output"); a.Add(preview?.OutputPath ?? DubEligibility.AudioPath(item));
        if (preview is not null)
        {
            Num("--clip-start", preview.StartSeconds);
            Num("--clip-seconds", preview.Seconds);
            a.Add("--cache-dir"); a.Add(preview.CacheDirectory);
        }
        else if (c.WriteSubtitles)
        {
            a.Add("--srt"); a.Add(DubEligibility.SubtitlePath(item));
        }

        a.Add("--source-lang"); a.Add(c.SourceLanguage);
        a.Add("--whisper-model"); a.Add(c.WhisperModel);
        a.Add("--device"); a.Add(c.Device);
        a.Add("--tts"); a.Add(c.TtsEngine);
        a.Add("--asr"); a.Add(string.IsNullOrWhiteSpace(c.TranscribeWith) ? "local" : c.TranscribeWith);
        if (!string.IsNullOrWhiteSpace(c.SpeachesUrl))
        {
            a.Add("--speaches-url"); a.Add(c.SpeachesUrl.Trim());
            a.Add("--speaches-stt-model"); a.Add(c.SpeachesSttModel);
            a.Add("--speaches-tts-model"); a.Add(c.SpeachesTtsModel);
        }

        if (!string.IsNullOrWhiteSpace(c.SpeachesApiKey))
        {
            // Environment, not argv: the command line is visible to every user via ps.
            psi.Environment["JELLYDUB_SPEACHES_API_KEY"] = c.SpeachesApiKey.Trim();
        }
        if (!string.IsNullOrWhiteSpace(c.ScriptFrom) && c.ScriptFrom != "whisper")
        {
            a.Add("--script-from"); a.Add(c.ScriptFrom);
        }

        if (c.KeepHonorifics)
        {
            a.Add("--keep-honorifics");
        }

        var llmUrl = c.LlmBackend switch
        {
            "ollama" => string.IsNullOrWhiteSpace(c.LlmUrl) ? "http://127.0.0.1:11434" : c.LlmUrl.Trim(),
            "speaches" => c.SpeachesUrl.Trim(),
            "custom" => c.LlmUrl.Trim(),
            _ => string.Empty
        };
        if (llmUrl.Length > 0)
        {
            if (c.RewriteLines)
            {
                a.Add("--llm-rewrite");
            }

            if (c.EmphasizeWords)
            {
                a.Add("--llm-direct");
            }

            a.Add("--llm-url"); a.Add(llmUrl);
            a.Add("--llm-model"); a.Add(c.LlmModel.Trim());
            var llmKey = c.LlmBackend == "speaches" ? c.SpeachesApiKey : c.LlmApiKey;
            if (!string.IsNullOrWhiteSpace(llmKey))
            {
                psi.Environment["JELLYDUB_LLM_API_KEY"] = llmKey.Trim();
            }
        }

        if (!c.MatchEmphasis)
        {
            a.Add("--no-emphasis");
        }

        if (c.EmphasisCaps)
        {
            a.Add("--emphasis-caps");
        }

        if (!string.IsNullOrWhiteSpace(c.Pronunciations))
        {
            psi.Environment["JELLYDUB_PRONUNCIATIONS"] = c.Pronunciations;
        }

        if (!string.IsNullOrWhiteSpace(c.Voice))
        {
            a.Add("--voice"); a.Add(c.Voice);
        }

        if (!c.CloneVoices)
        {
            a.Add("--no-voice-clone");
        }

        if (!c.CastVoices)
        {
            a.Add("--no-cast");
        }

        if (!string.IsNullOrWhiteSpace(c.VoicePythonPath))
        {
            a.Add("--voice-python"); a.Add(c.VoicePythonPath);
        }

        // The dials (see tuning.json).
        Num("--dub-gain-db", c.DubVolume);
        Num("--bg-trim-db", c.MusicVolume);
        Num("--duck", c.MusicDip);
        Num("--room", c.RoomTone);
        Num("--expressiveness", c.Expressiveness);
        Num("--emphasis-amount", c.EmphasisAmount);
        Num("--variation", c.VoiceVariation);
        Num("--cfg-weight", c.AccentControl);
        Num("--pace", c.VoicePace);
        Num("--max-speedup", c.MaxSpeedup);
        Num("--offset-ms", c.VoiceTiming);
        Num("--rewrite-freedom", c.RewriteFreedom);
        Num("--chars-per-second", c.LineLength);
        Num("--cast-merge", -c.CastSplit);
        Num("--max-speakers", c.MaxCharacters);
        Num("--ref-seconds", c.ReferenceSeconds);
        a.Add("--bitrate"); a.Add(c.AudioBitrate.ToString(CultureInfo.InvariantCulture) + "k");
        if (!c.BlendVoices)
        {
            a.Add("--no-blend");
        }

        a.Add("--separate"); a.Add(c.SeparateVocals ? "demucs" : "none");
        a.Add("--track-title"); a.Add(c.TrackTitle);
        if (!string.IsNullOrWhiteSpace(c.WorkDirectory))
        {
            a.Add("--work-dir"); a.Add(c.WorkDirectory);
        }

        if (!string.IsNullOrWhiteSpace(c.ModelDirectory))
        {
            a.Add("--model-dir"); a.Add(c.ModelDirectory);
        }

        _logger.LogInformation("JellyDub: {What} {Name} ({Path})", preview is null ? "dubbing" : "previewing", item.Name, item.Path);

        using var proc = new Process { StartInfo = psi, EnableRaisingEvents = true };
        var errorTail = new Queue<string>();

        proc.OutputDataReceived += (_, e) =>
        {
            if (e.Data is null)
            {
                return;
            }

            if (e.Data.StartsWith("JELLYDUB_PROGRESS ", StringComparison.Ordinal)
                && double.TryParse(e.Data.AsSpan(18), NumberStyles.Float, CultureInfo.InvariantCulture, out var pct))
            {
                job.Progress = pct;
            }
            else if (e.Data.StartsWith("JELLYDUB_STAGE ", StringComparison.Ordinal))
            {
                job.Stage = e.Data[15..];
                _logger.LogInformation("JellyDub: {Name}: {Stage}", item.Name, job.Stage);
            }
        };
        proc.ErrorDataReceived += (_, e) =>
        {
            if (e.Data is null)
            {
                return;
            }

            // Problems the worker reports (failed lines, warnings, errors) go in the normal log;
            // everything else only at debug level.
            if (e.Data.StartsWith("WARNING", StringComparison.Ordinal)
                || e.Data.StartsWith("ERROR", StringComparison.Ordinal)
                || e.Data.StartsWith("TTS failed", StringComparison.Ordinal))
            {
                _logger.LogWarning("JellyDub worker ({Name}): {Line}", item.Name, e.Data);
            }
            else
            {
                _logger.LogDebug("JellyDub worker: {Line}", e.Data);
            }
            lock (errorTail)
            {
                errorTail.Enqueue(e.Data);
                while (errorTail.Count > 15)
                {
                    errorTail.Dequeue();
                }
            }
        };

        try
        {
            proc.Start();
        }
        catch (Exception ex)
        {
            return (false, $"Could not start Python at '{c.PythonPath}': {ex.Message}");
        }

        proc.BeginOutputReadLine();
        proc.BeginErrorReadLine();

        using var timeout = CancellationTokenSource.CreateLinkedTokenSource(ct);
        timeout.CancelAfter(TimeSpan.FromMinutes(Math.Max(5, c.TimeoutMinutes)));
        try
        {
            await proc.WaitForExitAsync(timeout.Token).ConfigureAwait(false);
        }
        catch (OperationCanceledException)
        {
            try
            {
                proc.Kill(entireProcessTree: true);
            }
            catch (InvalidOperationException)
            {
                // already exited
            }

            if (ct.IsCancellationRequested)
            {
                throw;
            }

            return (false, $"Timed out after {c.TimeoutMinutes} minutes");
        }

        if (proc.ExitCode == 0)
        {
            return (true, string.Empty);
        }

        string tail;
        lock (errorTail)
        {
            tail = string.Join('\n', errorTail);
        }

        _logger.LogError("JellyDub: worker failed for {Name} (exit {Code}):\n{Tail}", item.Name, proc.ExitCode, tail);
        var lastError = tail.Contains("ERROR: ", StringComparison.Ordinal)
            ? tail[(tail.LastIndexOf("ERROR: ", StringComparison.Ordinal) + 7)..]
            : $"exit code {proc.ExitCode}";
        return (false, lastError.Length > 500 ? lastError[..500] : lastError);
    }
}
