using Jellyfin.Plugin.JellyDub.Services;
using MediaBrowser.Controller;
using MediaBrowser.Controller.Plugins;
using Microsoft.Extensions.DependencyInjection;

namespace Jellyfin.Plugin.JellyDub;

/// <summary>
/// Registers JellyDub's services with Jellyfin's DI container.
/// Scheduled tasks and API controllers are discovered automatically.
/// </summary>
public class PluginServiceRegistrator : IPluginServiceRegistrator
{
    public void RegisterServices(IServiceCollection serviceCollection, IServerApplicationHost applicationHost)
    {
        serviceCollection.AddSingleton<DubQueue>();
        serviceCollection.AddSingleton<DubEligibility>();
        serviceCollection.AddSingleton<WorkerRunner>();
        serviceCollection.AddHostedService<DubWorkerService>();
        serviceCollection.AddHostedService<LibraryWatcher>();
        serviceCollection.AddHostedService<WebIntegration>();
    }
}
