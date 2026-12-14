using System;
using System.Collections.Generic;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;
using Jellyfin.Data.Enums;
using Jellyfin.Plugin.JellyDub.Services;
using MediaBrowser.Controller.Entities;
using MediaBrowser.Controller.Library;
using MediaBrowser.Model.Tasks;
using Microsoft.Extensions.Logging;

namespace Jellyfin.Plugin.JellyDub.ScheduledTasks;

/// <summary>
/// Dashboard → Scheduled Tasks → "Dub anime missing an AI dub". Runs nightly by default.
/// </summary>
public class DubMissingTask : IScheduledTask
{
    private readonly ILibraryManager _libraryManager;
    private readonly DubQueue _queue;
    private readonly DubEligibility _eligibility;
    private readonly ILogger<DubMissingTask> _logger;

    public DubMissingTask(ILibraryManager libraryManager, DubQueue queue, DubEligibility eligibility, ILogger<DubMissingTask> logger)
    {
        _libraryManager = libraryManager;
        _queue = queue;
        _eligibility = eligibility;
        _logger = logger;
    }

    public string Name => "Dub anime missing an AI dub";

    public string Key => "JellyDubMissing";

    public string Description => "Finds anime episodes and movies without an English dub and generates an AI dub track for each.";

    public string Category => "JellyDub";

    public async Task ExecuteAsync(IProgress<double> progress, CancellationToken cancellationToken)
    {
        var config = Plugin.Instance!.Configuration;
        var candidates = FindCandidates()
            .Where(i => _eligibility.ShouldAutoDub(i, out _))
            .OrderBy(i => i.DateCreated)
            .ToList();

        if (config.ScheduledTaskMaxItems > 0)
        {
            candidates = candidates.Take(config.ScheduledTaskMaxItems).ToList();
        }

        _logger.LogInformation("JellyDub: scheduled task queued {Count} items", candidates.Count);
        if (candidates.Count == 0)
        {
            progress.Report(100);
            return;
        }

        var jobs = candidates.Select(i => _queue.Enqueue(i.Id, DisplayName(i), manual: false)).ToList();

        using var reg = cancellationToken.Register(() =>
        {
            foreach (var j in jobs)
            {
                _queue.CancelJob(j.ItemId);
            }
        });

        while (true)
        {
            var finished = jobs.Count(j => j.Completion.Task.IsCompleted);
            var running = jobs.FirstOrDefault(j => j.State == DubJobState.Running);
            var partial = running is null ? 0 : running.Progress / 100.0;
            progress.Report(Math.Min(100, (finished + partial) * 100.0 / jobs.Count));
            if (finished == jobs.Count)
            {
                break;
            }

            await Task.Delay(TimeSpan.FromSeconds(5), cancellationToken).ConfigureAwait(false);
        }
    }

    public IEnumerable<TaskTriggerInfo> GetDefaultTriggers()
    {
        // Nightly at 03:00.
        yield return Trigger("DailyTrigger", TimeSpan.FromHours(3));
    }

    private IEnumerable<BaseItem> FindCandidates()
    {
        var config = Plugin.Instance!.Configuration;
        var wanted = DubEligibility.ConfiguredLibraries();
        var parents = _libraryManager.GetVirtualFolders()
            .Where(f => wanted.Contains(f.Name, StringComparer.OrdinalIgnoreCase))
            .Select(f => Guid.TryParse(f.ItemId, out var id) ? id : Guid.Empty)
            .Where(id => id != Guid.Empty)
            .ToList();

        var seen = new HashSet<Guid>();
        if (config.IncludeAnimeGenreAnywhere || wanted.Count == 0)
        {
            // Library-wide sweep; InScope() filters to the Anime genre.
            parents.Add(Guid.Empty);
        }

        foreach (var parent in parents)
        {
            var query = new InternalItemsQuery
            {
                Recursive = true,
                IsVirtualItem = false,
                IncludeItemTypes = new[] { BaseItemKind.Episode, BaseItemKind.Movie }
            };
            if (parent != Guid.Empty)
            {
                query.ParentId = parent;
            }

            foreach (var item in _libraryManager.GetItemList(query))
            {
                if (DubEligibility.IsDubbable(item) && seen.Add(item.Id))
                {
                    yield return item;
                }
            }
        }
    }

    private static string DisplayName(BaseItem item) =>
        item is MediaBrowser.Controller.Entities.TV.Episode ep && ep.SeriesName is not null
            ? $"{ep.SeriesName} S{ep.ParentIndexNumber:00}E{ep.IndexNumber:00} - {ep.Name}"
            : item.Name;

    /// <summary>
    /// TaskTriggerInfo.Type is a string in older Jellyfin and an enum in newer builds;
    /// set it by reflection so this compiles against either.
    /// </summary>
    private static TaskTriggerInfo Trigger(string type, TimeSpan timeOfDay)
    {
        var info = new TaskTriggerInfo { TimeOfDayTicks = timeOfDay.Ticks };
        var prop = typeof(TaskTriggerInfo).GetProperty("Type")!;
        prop.SetValue(info, prop.PropertyType.IsEnum ? Enum.Parse(prop.PropertyType, type) : type);
        return info;
    }
}
