using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Linq;
using System.Threading;
using System.Threading.Channels;
using System.Threading.Tasks;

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

    internal TaskCompletionSource<DubJobState> Completion { get; } =
        new(TaskCreationOptions.RunContinuationsAsynchronously);

    internal CancellationTokenSource Cancel { get; } = new();
}

/// <summary>
/// Single-file queue: dubbing is GPU/CPU heavy, so jobs run one at a time.
/// </summary>
public class DubQueue
{
    private readonly Channel<DubJob> _channel = Channel.CreateUnbounded<DubJob>();
    private readonly ConcurrentDictionary<Guid, DubJob> _jobs = new();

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
        _channel.Writer.TryWrite(job);
        return job;
    }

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

    public ValueTask<DubJob> DequeueAsync(CancellationToken ct) => _channel.Reader.ReadAsync(ct);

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
