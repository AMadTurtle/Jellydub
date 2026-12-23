using MediaBrowser.Model.Plugins;

namespace Jellyfin.Plugin.JellyDub.Configuration;

public class PluginConfiguration : BasePluginConfiguration
{
    // ---- Which items ------------------------------------------------------------

    /// <summary>Gets or sets library names to dub, separated by commas or new lines. Empty = use the genre filter.</summary>
    public string Libraries { get; set; } = "Anime";

    /// <summary>Gets or sets a value indicating whether items tagged with the "Anime" genre in any library qualify too.</summary>
    public bool IncludeAnimeGenreAnywhere { get; set; } = false;

    /// <summary>Gets or sets a value indicating whether to skip items that already have an English audio track (a real dub).</summary>
    public bool SkipIfEnglishAudioExists { get; set; } = true;

    // ---- Triggers ---------------------------------------------------------------

    /// <summary>Gets or sets a value indicating whether new items are dubbed automatically when added.</summary>
    public bool DubOnItemAdded { get; set; } = true;

    /// <summary>Gets or sets the seconds to wait after an item is added before dubbing (lets the file finish copying).</summary>
    public int ItemAddedDelaySeconds { get; set; } = 120;

    /// <summary>Gets or sets the maximum number of items the scheduled task queues per run (0 = no limit).</summary>
    public int ScheduledTaskMaxItems { get; set; } = 25;

    // ---- Worker -----------------------------------------------------------------

    /// <summary>Gets or sets the Python interpreter with faster-whisper and a TTS engine installed.</summary>
    public string PythonPath { get; set; } = "/opt/jellydub/venv/bin/python";

    public string SourceLanguage { get; set; } = "ja";

    public string WhisperModel { get; set; } = "large-v3";

    /// <summary>Gets or sets auto, cuda or cpu.</summary>
    public string Device { get; set; } = "auto";

    /// <summary>Gets or sets chatterbox, kokoro, piper or xtts.</summary>
    public string TtsEngine { get; set; } = "kokoro";

    /// <summary>Gets or sets the voice: Kokoro voice id, Piper .onnx path, or XTTS fallback speaker.</summary>
    public string Voice { get; set; } = "af_heart";

    /// <summary>Gets or sets a value indicating whether Chatterbox/XTTS clone each original speaker's voice.</summary>
    public bool CloneVoices { get; set; } = true;

    /// <summary>Gets or sets a value indicating whether to detect who's speaking and give each character one consistent voice.</summary>
    public bool CastVoices { get; set; } = true;

    /// <summary>Gets or sets the Python of the separate voice environment (Chatterbox + speaker detection).</summary>
    public string VoicePythonPath { get; set; } = "/opt/jellydub/venv-voice/bin/python";

    /// <summary>Gets or sets how strongly the dub follows the original acting (0 = flat, 1 = maximum).</summary>
    public double Expressiveness { get; set; } = 0.6;

    /// <summary>Gets or sets Chatterbox's CFG weight; lower carries less Japanese accent over and slows pacing.</summary>
    public double AccentControl { get; set; } = 0.3;

    /// <summary>Gets or sets a value indicating whether to add subtle room tone so dry TTS sits in the scene.</summary>
    public bool BlendVoices { get; set; } = true;

    /// <summary>Gets or sets a value indicating whether Demucs removes the original voices (cleaner, slower).</summary>
    public bool SeparateVocals { get; set; } = false;

    public double MaxSpeedup { get; set; } = 1.35;

    /// <summary>Gets or sets a value indicating whether to also write the English translation as an .srt.</summary>
    public bool WriteSubtitles { get; set; } = true;

    /// <summary>Gets or sets the title shown in Jellyfin's audio menu; also forms the sidecar file name.</summary>
    public string TrackTitle { get; set; } = "English AI Dub";

    /// <summary>Gets or sets the scratch directory for the worker. Empty = system temp.</summary>
    public string WorkDirectory { get; set; } = string.Empty;

    /// <summary>Gets or sets the Whisper model cache directory. Empty = default Hugging Face cache.</summary>
    public string ModelDirectory { get; set; } = string.Empty;

    /// <summary>Gets or sets the hard timeout per episode, in minutes.</summary>
    public int TimeoutMinutes { get; set; } = 240;

    // ---- Speaches (OpenAI-compatible speech server) ----

    /// <summary>Gets or sets what turns the Japanese audio into English text: "local" (Whisper in the worker) or "speaches".</summary>
    public string TranscribeWith { get; set; } = "local";

    /// <summary>Gets or sets the Speaches server address, e.g. http://127.0.0.1:8010.</summary>
    public string SpeachesUrl { get; set; } = string.Empty;

    /// <summary>Gets or sets the Speaches API key, if the server has one set (passed to the worker by environment, not on the command line).</summary>
    public string SpeachesApiKey { get; set; } = string.Empty;

    /// <summary>Gets or sets the Speaches model used for transcription + translation.</summary>
    public string SpeachesSttModel { get; set; } = "Systran/faster-whisper-large-v3";

    /// <summary>Gets or sets the Speaches model used for speech (when the voice engine is "speaches").</summary>
    public string SpeachesTtsModel { get; set; } = "speaches-ai/Kokoro-82M-v1.0-ONNX";

    // ---- Script: where the English lines come from, and the language model that polishes them ----

    /// <summary>Gets or sets the script source: "whisper" (translate the audio), "subtitles" (English subtitles only), or "auto" (subtitles if found, else Whisper).</summary>
    public string ScriptFrom { get; set; } = "whisper";

    /// <summary>Gets or sets a value indicating whether to keep -san/-kun/-sama in the script.</summary>
    public bool KeepHonorifics { get; set; } = false;

    /// <summary>Gets or sets the language model that rewrites lines as natural dialogue: "off", "ollama", "speaches" (Speaches forwards to Ollama) or "custom" (any OpenAI-compatible server).</summary>
    public string LlmBackend { get; set; } = "off";

    /// <summary>Gets or sets the server address for the "ollama" (blank = http://127.0.0.1:11434) and "custom" backends.</summary>
    public string LlmUrl { get; set; } = string.Empty;

    /// <summary>Gets or sets the model name on that server, e.g. qwen2.5:7b-instruct.</summary>
    public string LlmModel { get; set; } = "qwen2.5:7b-instruct";

    /// <summary>Gets or sets the API key for the "custom" backend (passed to the worker by environment).</summary>
    public string LlmApiKey { get; set; } = string.Empty;

    /// <summary>Gets or sets a value indicating whether the language model rewrites lines as natural dialogue (needs a model server).</summary>
    public bool RewriteLines { get; set; } = true;

    /// <summary>Gets or sets a value indicating whether the language model directs each line: how to act it and which words to stress (needs a model server).</summary>
    public bool EmphasizeWords { get; set; } = true;

    /// <summary>Gets or sets a value indicating whether the original actor's stress and pauses are copied onto the English words.</summary>
    public bool MatchEmphasis { get; set; } = true;

    /// <summary>Gets or sets a value indicating whether stressed words are written in capitals for Chatterbox and XTTS (experimental).</summary>
    public bool EmphasisCaps { get; set; } = false;

    /// <summary>Gets or sets pronunciation notes, one "term = how to say it" per line. A /phonemes/ value works with Kokoro.</summary>
    public string Pronunciations { get; set; } = string.Empty;

    // ---- Dials (ranges, labels and presets are in tuning.json; tests/test_consistency.py checks that the defaults agree) ----

    /// <summary>Gets or sets the dub voices' level in the mix, in dB.</summary>
    public double DubVolume { get; set; } = 0;

    /// <summary>Gets or sets a change to the original soundtrack's level, in dB.</summary>
    public double MusicVolume { get; set; } = 0;

    /// <summary>Gets or sets how much the soundtrack dips while someone speaks (0 to 1).</summary>
    public double MusicDip { get; set; } = 0;

    /// <summary>Gets or sets how much room sound the voices get (0 to 1). Off when BlendVoices is false.</summary>
    public double RoomTone { get; set; } = 0.5;

    /// <summary>Gets or sets how closely the original stress and pauses are followed (0 to 1). Off when MatchEmphasis is false.</summary>
    public double EmphasisAmount { get; set; } = 0.5;

    /// <summary>Gets or sets how much Chatterbox varies its delivery.</summary>
    public double VoiceVariation { get; set; } = 0.8;

    /// <summary>Gets or sets the base speaking speed.</summary>
    public double VoicePace { get; set; } = 1;

    /// <summary>Gets or sets a shift for every dubbed line, in milliseconds (negative = earlier).</summary>
    public int VoiceTiming { get; set; } = 0;

    /// <summary>Gets or sets how freely the language model rewrites lines (0 to 1).</summary>
    public double RewriteFreedom { get; set; } = 0.3;

    /// <summary>Gets or sets how long rewritten lines may be, in characters per second.</summary>
    public int LineLength { get; set; } = 17;

    /// <summary>Gets or sets how readily voices are split into separate characters (-0.1 merges more, 0.1 splits more).</summary>
    public double CastSplit { get; set; } = 0;

    /// <summary>Gets or sets the most characters per episode.</summary>
    public int MaxCharacters { get; set; } = 10;

    /// <summary>Gets or sets the seconds of original dialogue used to clone each character.</summary>
    public int ReferenceSeconds { get; set; } = 10;

    /// <summary>Gets or sets the dub track's bitrate in kbps.</summary>
    public int AudioBitrate { get; set; } = 160;

    // ---- Web integration ----

    /// <summary>Gets or sets a value indicating whether admins get a Dub button on item pages (needs the File Transformation plugin).</summary>
    public bool ShowItemPageButton { get; set; } = false;

    /// <summary>Gets or sets a value indicating whether to add a JellyDub page to the sidebar (needs the Plugin Pages plugin).</summary>
    public bool RegisterPluginPage { get; set; } = false;
}
