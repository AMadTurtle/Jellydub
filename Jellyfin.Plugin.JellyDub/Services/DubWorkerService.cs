using System;
using System.Threading;
using System.Threading.Tasks;
using MediaBrowser.Controller.Library;
using MediaBrowser.Controller.Providers;
using MediaBrowser.Model.IO;
using Microsoft.Extensions.Hosting;
using Microsoft.Extensions.Logging;

namespace Jellyfin.Plugin.JellyDub.Services;

/// <summary>
/// Background loop that takes jobs off the queue, runs the worker, then refreshes the item
/// so Jellyfin lists the new audio track.
/// </summary>
public class DubWorkerService : BackgroundService
{
    private readonly DubQueue _queue;
    private readonly WorkerRunner _runner;
    private readonly DubEligibility _eligibility;
    private readonly ILibraryManager _libraryManager;
    private readonly IProviderManager _providerManager;
    private readonly IFileSystem _fileSystem;
    private readonly ILogger<DubWorkerService> _logger;

    public DubWorkerService(
        DubQueue queue,
        WorkerRunner runner,
        DubEligibility eligibility,
        ILibraryManager libraryManager,
        IProviderManager providerManager,
        IFileSystem fileSystem,
        ILogger<DubWorkerService> logger)
    {
        _queue = queue;
        _runner = runner;
        _eligibility = eligibility;
        _libraryManager = libraryManager;
        _providerManager = providerManager;
        _fileSystem = fileSystem;
        _logger = logger;
    }

    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        while (!stoppingToken.IsCancellationRequested)
        {
            DubJob job;
            try
            {
                job = await _queue.DequeueAsync(stoppingToken).ConfigureAwait(false);
            }
            catch (OperationCanceledException)
            {
                break;
            }

            if (job.Cancel.IsCancellationRequested)
            {
                Finish(job, DubJobState.Cancelled, "Cancelled");
                continue;
            }

            try
            {
                await ProcessAsync(job, stoppingToken).ConfigureAwait(false);
            }
            catch (OperationCanceledException)
            {
                Finish(job, DubJobState.Cancelled, "Cancelled");
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "JellyDub: job for {Name} crashed", job.Name);
                Finish(job, DubJobState.Failed, ex.Message);
            }
        }
    }

    private async Task ProcessAsync(DubJob job, CancellationToken stoppingToken)
    {
        var item = _libraryManager.GetItemById(job.ItemId);
        if (item is null || !DubEligibility.IsDubbable(item))
        {
            Finish(job, DubJobState.Skipped, "Item not found or not a local video file");
            return;
        }

        if (job.Preview is not null)
        {
            job.State = DubJobState.Running;
            using var both = CancellationTokenSource.CreateLinkedTokenSource(stoppingToken, job.Cancel.Token);
            var (made, why) = await _runner.RunAsync(item, job, both.Token).ConfigureAwait(false);
            job.Progress = made ? 100 : job.Progress;
            Finish(job, made ? DubJobState.Done : DubJobState.Failed, made ? "Ready" : why);
            return;
        }

        // Re-check at run time: things may have changed since it was queued.
        if (DubEligibility.AlreadyDubbed(item))
        {
            Finish(job, DubJobState.Skipped, "Already dubbed (delete the sidecar to redo)");
            return;
        }

        if (!job.Manual && !_eligibility.ShouldAutoDub(item, out var reason))
        {
            Finish(job, DubJobState.Skipped, reason);
            return;
        }

        job.State = DubJobState.Running;
        using var linked = CancellationTokenSource.CreateLinkedTokenSource(stoppingToken, job.Cancel.Token);
        var (ok, error) = await _runner.RunAsync(item, job, linked.Token).ConfigureAwait(false);

        if (!ok)
        {
            Finish(job, DubJobState.Failed, error);
            return;
        }

        _providerManager.QueueRefresh(
            item.Id,
            new MetadataRefreshOptions(new DirectoryService(_fileSystem))
            {
                MetadataRefreshMode = MetadataRefreshMode.Default,
                ImageRefreshMode = MetadataRefreshMode.None,
                ReplaceAllMetadata = false,
                ReplaceAllImages = false
            },
            RefreshPriority.High);

        job.Progress = 100;
        Finish(job, DubJobState.Done, "Dub track added");
        _logger.LogInformation("JellyDub: finished {Name}", item.Name);
    }

    private static void Finish(DubJob job, DubJobState state, string message)
    {
        job.State = state;
        job.Message = message;
        job.FinishedAt = DateTime.UtcNow;
        job.Completion.TrySetResult(state);
    }
}
