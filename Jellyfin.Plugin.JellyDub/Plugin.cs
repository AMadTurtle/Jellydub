using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using Jellyfin.Plugin.JellyDub.Configuration;
using MediaBrowser.Common.Configuration;
using MediaBrowser.Common.Plugins;
using MediaBrowser.Model.Plugins;
using MediaBrowser.Model.Serialization;

namespace Jellyfin.Plugin.JellyDub;

/// <summary>
/// JellyDub: generates AI English dub audio tracks for anime.
/// </summary>
public class Plugin : BasePlugin<PluginConfiguration>, IHasWebPages
{
    public Plugin(IApplicationPaths applicationPaths, IXmlSerializer xmlSerializer)
        : base(applicationPaths, xmlSerializer)
    {
        Instance = this;
        // Kept outside plugins/ (a stray folder there would show up as a ghost plugin).
        WorkerScriptPath = ExtractWorkerScript(Path.Combine(applicationPaths.DataPath, "jellydub"));
    }

    public override string Name => "JellyDub";

    public override Guid Id => Guid.Parse("6b0f5f8e-2a8c-4d4e-9c3f-5d1a7e2b9c41");

    public override string Description => "Automatically generates AI English dub audio tracks for anime using Whisper and text-to-speech.";

    public static Plugin? Instance { get; private set; }

    /// <summary>Gets the path of the bundled Python worker, written to the plugin's data folder.</summary>
    public string WorkerScriptPath { get; }

    public IEnumerable<PluginPageInfo> GetPages()
    {
        return new[]
        {
            new PluginPageInfo
            {
                Name = Name,
                EmbeddedResourcePath = string.Format(CultureInfo.InvariantCulture, "{0}.Configuration.configPage.html", GetType().Namespace)
            }
        };
    }

    private string ExtractWorkerScript(string dir)
    {
        Directory.CreateDirectory(dir);
        // voicebox.py must sit next to jellydub.py: the worker launches it from its own folder.
        foreach (var name in new[] { "jellydub.py", "voicebox.py" })
        {
            using var stream = GetType().Assembly.GetManifestResourceStream($"{GetType().Namespace}.Worker.{name}")
                ?? throw new InvalidOperationException($"Embedded worker script {name} missing");
            using var file = File.Create(Path.Combine(dir, name));
            stream.CopyTo(file);
        }

        return Path.Combine(dir, "jellydub.py");
    }
}
