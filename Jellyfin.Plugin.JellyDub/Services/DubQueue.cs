using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;
using Jellyfin.Plugin.JellyDub.Configuration;

namespace Jellyfin.Plugin.JellyDub.Services;

public enum DubJobState
{
    Queued,
    Running,
    Done,
    Skipped,
    Failed,
    Cancelled
}

public class DubJob
{
    public DubJob(Guid itemId, string name, bool manual)
    {
        ItemId = itemId;
        Name = name;
        Manual = manual;
    }

    public Guid ItemId { get; }

    public string Name { get; }

    /// <summary>Gets a value indicating whether a person asked for this one (skips scope checks).</summary>
    public bool Manual { get; }

    public DubJobState State { get; set; } = DubJobState.Queued;

    public string Stage { get; set; } = string.Empty;

    public double Progress { get; set; }

    public string Message { get; set; } = string.Empty;

    public DateTime QueuedAt { get; } = DateTime.UtcNow;

    public DateTime? FinishedAt { get; set; }

    /// <summary>Gets the preview this job makes, or null for a real dub.</summary>
    public PreviewRequest? Preview { get; init; }

    internal TaskCompletionSource<DubJobState> Completion { get; } =
        new(TaskCreationOptions.RunContinuationsAsynchronously);

    internal CancellationTokenSource Cancel { get; } = new();
}

/// <summary>A short scene rendered with settings that aren't saved yet, so people can hear a slider before committing to it.</summary>
public sealed record PreviewRequest(
    PluginConfiguration Settings,
    double StartSeconds,
    double Seconds,
    string OutputPath,
    string CacheDirectory);

/// <summary>
/// Single-file queue: dubbing is GPU/CPU heavy, so jobs run one at a time. Previews go ahead of waiting episodes.
/// </summary>
public class DubQueue
{
    private readonly ConcurrentQueue<DubJob> _waiting = new();
    private readonly ConcurrentQueue<DubJob> _waitingPreviews = new();
    private readonly SemaphoreSlim _ready = new(0);
    private readonly ConcurrentDictionary<Guid, DubJob> _jobs = new();
    private readonly object _previewLock = new();
    private DubJob? _preview;

    /// <summary>Queue an item. If it's already queued or running, returns the existing job.</summary>
    public DubJob Enqueue(Guid itemId, string name, bool manual)
    {
        if (_jobs.TryGetValue(itemId, out var existing)
            && existing.State is DubJobState.Queued or DubJobState.Running)
        {
            return existing;
        }

        var job = new DubJob(itemId, name, manual);
        _jobs[itemId] = job;
        _waiting.Enqueue(job);
        _ready.Release();
        return job;
    }

    /// <summary>Queue a preview. Only the newest one matters, so an earlier one still waiting or running is cancelled.</summary>
    public DubJob EnqueuePreview(Guid itemId, string name, PreviewRequest request)
    {
        var job = new DubJob(itemId, name, manual: true) { Preview = request };
        lock (_previewLock)
        {
            _preview?.Cancel.Cancel();
            _preview = job;
        }

        _waitingPreviews.Enqueue(job);
        _ready.Release();
        return job;
    }

    /// <summary>Gets the newest preview, if there is one.</summary>
    public DubJob? CurrentPreview
    {
        get
        {
            lock (_previewLock)
            {
                return _preview;
            }
        }
    }

    /// <summary>Gets the episode being dubbed right now, if any (a preview has to wait for it).</summary>
    public DubJob? RunningDub => _jobs.Values.FirstOrDefault(j => j.State == DubJobState.Running);

    public bool CancelJob(Guid itemId)
    {
        if (_jobs.TryGetValue(itemId, out var job) && job.State is DubJobState.Queued or DubJobState.Running)
        {
            job.Cancel.Cancel();
            return true;
        }

        return false;
    }

    /// <summary>Gets the latest job for an item, if there is one.</summary>
    public DubJob? Find(Guid itemId) => _jobs.TryGetValue(itemId, out var job) ? job : null;

    public async Task<DubJob> DequeueAsync(CancellationToken ct)
    {
        await _ready.WaitAsync(ct).ConfigureAwait(false);
        if (_waitingPreviews.TryDequeue(out var preview))
        {
            return preview;
        }

        // Every Release matches one Enqueue, so there is always a job here.
        return _waiting.TryDequeue(out var job) ? job : throw new InvalidOperationException("Dub queue out of step");
    }

    /// <summary>Snapshot for the status page: active jobs first, then the 50 most recent finished.</summary>
    public IReadOnlyList<DubJob> Snapshot()
    {
        var all = _jobs.Values.ToList();
        var active = all.Where(j => j.State is DubJobState.Running or DubJobState.Queued)
            .OrderBy(j => j.State == DubJobState.Running ? 0 : 1).ThenBy(j => j.QueuedAt);
        var finished = all.Where(j => j.FinishedAt.HasValue)
            .OrderByDescending(j => j.FinishedAt).Take(50);
        return active.Concat(finished).ToList();
    }
}
