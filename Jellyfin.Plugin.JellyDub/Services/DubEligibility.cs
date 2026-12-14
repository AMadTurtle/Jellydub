using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using Jellyfin.Plugin.JellyDub.Configuration;
using MediaBrowser.Controller.Entities;
using MediaBrowser.Controller.Entities.Movies;
using MediaBrowser.Controller.Entities.TV;
using MediaBrowser.Controller.Library;
using MediaBrowser.Model.Entities;

namespace Jellyfin.Plugin.JellyDub.Services;

/// <summary>
/// Decides which items get dubbed and where their sidecar files go.
/// </summary>
public class DubEligibility
{
    private readonly ILibraryManager _libraryManager;
    private readonly IMediaSourceManager _mediaSourceManager;

    public DubEligibility(ILibraryManager libraryManager, IMediaSourceManager mediaSourceManager)
    {
        _libraryManager = libraryManager;
        _mediaSourceManager = mediaSourceManager;
    }

    private static PluginConfiguration Config => Plugin.Instance!.Configuration;

    public static IReadOnlyList<string> ConfiguredLibraries() =>
        Config.Libraries
            .Split(new[] { ',', '\n', '\r' }, StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries)
            .ToList();

    /// <summary>Sidecar audio path, e.g. "Show S01E01.English AI Dub.en.mka".</summary>
    public static string AudioPath(BaseItem item) => SidecarBase(item) + ".en.mka";

    /// <summary>Sidecar subtitle path, e.g. "Show S01E01.English AI Dub.en.srt".</summary>
    public static string SubtitlePath(BaseItem item) => SidecarBase(item) + ".en.srt";

    private static string SidecarBase(BaseItem item)
    {
        var dir = Path.GetDirectoryName(item.Path)!;
        var stem = Path.GetFileNameWithoutExtension(item.Path);
        var title = string.Concat(Config.TrackTitle.Split(Path.GetInvalidFileNameChars())).Replace(".", " ", StringComparison.Ordinal).Trim();
        if (title.Length == 0)
        {
            title = "AI Dub";
        }

        return Path.Combine(dir, $"{stem}.{title}");
    }

    public static bool IsDubbable(BaseItem item) =>
        (item is Episode || item is Movie)
        && !item.IsVirtualItem
        && !string.IsNullOrEmpty(item.Path)
        && File.Exists(item.Path);

    public static bool AlreadyDubbed(BaseItem item) => File.Exists(AudioPath(item));

    /// <summary>True if the item lives in a configured library (or has the Anime genre when enabled).</summary>
    public bool InScope(BaseItem item)
    {
        var libraries = ConfiguredLibraries();
        if (libraries.Count > 0)
        {
            var folders = _libraryManager.GetCollectionFolders(item);
            if (folders.Any(f => libraries.Contains(f.Name, StringComparer.OrdinalIgnoreCase)))
            {
                return true;
            }
        }

        if (Config.IncludeAnimeGenreAnywhere || libraries.Count == 0)
        {
            var genres = item.Genres ?? Array.Empty<string>();
            var seriesGenres = (item as Episode)?.Series?.Genres ?? Array.Empty<string>();
            return genres.Concat(seriesGenres).Any(g => g.Equals("Anime", StringComparison.OrdinalIgnoreCase));
        }

        return false;
    }

    /// <summary>True if the file already carries an English audio track (other than ours).</summary>
    public bool HasEnglishAudio(BaseItem item)
    {
        var ours = AudioPath(item);
        var audio = _mediaSourceManager.GetMediaStreams(item.Id).Where(s => s.Type == MediaStreamType.Audio).ToList();
        if (audio.Count == 0)
        {
            // Not probed yet (scan still running). Treat as "has English" so we don't dub a real dub;
            // the nightly task will look again once streams are known.
            return true;
        }

        return audio
            .Any(s => (string.Equals(s.Language, "eng", StringComparison.OrdinalIgnoreCase)
                          || string.Equals(s.Language, "en", StringComparison.OrdinalIgnoreCase))
                      && !string.Equals(s.Path, ours, StringComparison.Ordinal));
    }

    /// <summary>Full check used by the automatic triggers. Manual requests skip scope checks.</summary>
    public bool ShouldAutoDub(BaseItem item, out string reason)
    {
        if (!IsDubbable(item))
        {
            reason = "not a local episode or movie";
            return false;
        }

        if (AlreadyDubbed(item))
        {
            reason = "already dubbed";
            return false;
        }

        if (!InScope(item))
        {
            reason = "not in an anime library";
            return false;
        }

        if (Config.SkipIfEnglishAudioExists && HasEnglishAudio(item))
        {
            reason = "already has English audio";
            return false;
        }

        reason = string.Empty;
        return true;
    }
}
