using System;
using System.Threading;
using System.Threading.Tasks;
using MediaBrowser.Controller.Library;
using Microsoft.Extensions.Hosting;
using Microsoft.Extensions.Logging;

namespace Jellyfin.Plugin.JellyDub.Services;

/// <summary>
/// Queues newly added anime episodes/movies after a short delay
/// (so the file has finished copying and Jellyfin has probed its streams).
/// </summary>
public class LibraryWatcher : IHostedService
{
    private readonly ILibraryManager _libraryManager;
    private readonly DubQueue _queue;
    private readonly DubEligibility _eligibility;
    private readonly ILogger<LibraryWatcher> _logger;
    private readonly CancellationTokenSource _stopping = new();

    public LibraryWatcher(ILibraryManager libraryManager, DubQueue queue, DubEligibility eligibility, ILogger<LibraryWatcher> logger)
    {
        _libraryManager = libraryManager;
        _queue = queue;
        _eligibility = eligibility;
        _logger = logger;
    }

    public Task StartAsync(CancellationToken cancellationToken)
    {
        _libraryManager.ItemAdded += OnItemAdded;
        return Task.CompletedTask;
    }

    public Task StopAsync(CancellationToken cancellationToken)
    {
        _libraryManager.ItemAdded -= OnItemAdded;
        _stopping.Cancel();
        return Task.CompletedTask;
    }

    private void OnItemAdded(object? sender, ItemChangeEventArgs e)
    {
        var config = Plugin.Instance?.Configuration;
        if (config is null || !config.DubOnItemAdded || !DubEligibility.IsDubbable(e.Item))
        {
            return;
        }

        var itemId = e.Item.Id;
        _ = Task.Run(async () =>
        {
            try
            {
                await Task.Delay(TimeSpan.FromSeconds(Math.Max(0, config.ItemAddedDelaySeconds)), _stopping.Token).ConfigureAwait(false);
                var item = _libraryManager.GetItemById(itemId);
                if (item is null)
                {
                    return;
                }

                if (_eligibility.ShouldAutoDub(item, out var reason))
                {
                    _logger.LogInformation("JellyDub: queued new item {Name}", item.Name);
                    _queue.Enqueue(item.Id, item.Name, manual: false);
                }
                else
                {
                    _logger.LogDebug("JellyDub: not dubbing {Name}: {Reason}", item.Name, reason);
                }
            }
            catch (OperationCanceledException)
            {
                // server shutting down
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "JellyDub: error handling new item {Id}", itemId);
            }
        });
    }
}
