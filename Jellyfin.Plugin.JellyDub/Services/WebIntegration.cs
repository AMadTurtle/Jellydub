using System;
using System.Linq;
using System.Reflection;
using System.Runtime.Loader;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using Microsoft.Extensions.Hosting;
using Microsoft.Extensions.Logging;

namespace Jellyfin.Plugin.JellyDub.Services;

/// <summary>
/// Optional hooks into two third-party plugins, used only when they're installed:
/// <list type="bullet">
/// <item>File Transformation: adds JellyDub's browser script to index.html, which draws the
/// admin-only Dub button on item pages.</item>
/// <item>Plugin Pages: adds a "JellyDub" entry to the sidebar.</item>
/// </list>
/// Both are reached by reflection, as their authors recommend: plugins load in separate
/// assembly contexts, so their types can't be referenced directly.
/// </summary>
public sealed class WebIntegration : IHostedService
{
    private const string PageId = "jellydub";
    private static readonly Guid IndexTransformId = Guid.Parse("5d3c8b8e-6a51-4c1e-9f3e-2b7c1d4a9e01");

    private readonly IHostApplicationLifetime _lifetime;
    private readonly ILogger<WebIntegration> _logger;

    public WebIntegration(IHostApplicationLifetime lifetime, ILogger<WebIntegration> logger)
    {
        _lifetime = lifetime;
        _logger = logger;
    }

    public Task StartAsync(CancellationToken cancellationToken)
    {
        // Register once Jellyfin (and every other plugin) has finished starting.
        _lifetime.ApplicationStarted.Register(() => _ = Task.Run(RegisterAsync));
        return Task.CompletedTask;
    }

    public Task StopAsync(CancellationToken cancellationToken) => Task.CompletedTask;

    private async Task RegisterAsync()
    {
        var config = Plugin.Instance!.Configuration;
        bool scriptDone = !config.ShowItemPageButton, pageDone = !config.RegisterPluginPage;

        // A few tries: the other plugins can finish their own startup a moment after ours.
        for (var attempt = 1; attempt <= 3 && !(scriptDone && pageDone); attempt++)
        {
            if (!scriptDone)
            {
                scriptDone = TryInvoke(
                    "Jellyfin.Plugin.FileTransformation",
                    "Jellyfin.Plugin.FileTransformation.PluginInterface",
                    "RegisterTransformation",
                    new
                    {
                        id = IndexTransformId,
                        fileNamePattern = "index.html",
                        callbackAssembly = typeof(WebPatches).Assembly.FullName,
                        callbackClass = typeof(WebPatches).FullName,
                        callbackMethod = nameof(WebPatches.IndexHtml)
                    },
                    "File Transformation",
                    "the item-page Dub button");
            }

            if (!pageDone)
            {
                pageDone = TryInvoke(
                    "Jellyfin.Plugin.PluginPages",
                    "Jellyfin.Plugin.PluginPages.PluginInterface",
                    "RegisterPage",
                    new
                    {
                        id = PageId,
                        url = "/JellyDub/Page",
                        displayText = "JellyDub",
                        icon = "record_voice_over"
                    },
                    "Plugin Pages",
                    "the JellyDub sidebar page");
            }

            if (!(scriptDone && pageDone))
            {
                await Task.Delay(TimeSpan.FromSeconds(15)).ConfigureAwait(false);
            }
        }
    }

    /// <summary>Calls PluginInterface.Method(JObject) in another plugin. False if it isn't installed or fails.</summary>
    private bool TryInvoke(string assemblyName, string typeName, string methodName, object payload, string pluginName, string feature)
    {
        try
        {
            var assembly = AssemblyLoadContext.All
                .SelectMany(c => c.Assemblies)
                .FirstOrDefault(a => a.GetName().Name == assemblyName);
            if (assembly is null)
            {
                _logger.LogInformation("JellyDub: {Plugin} plugin not installed; skipping {Feature}", pluginName, feature);
                return false;
            }

            var method = assembly.GetType(typeName)?.GetMethod(methodName, BindingFlags.Public | BindingFlags.Static)
                ?? throw new MissingMethodException(typeName, methodName);

            // The parameter is that plugin's own Newtonsoft JObject; build one with its JObject.Parse.
            var payloadType = method.GetParameters()[0].ParameterType;
            var parse = payloadType.GetMethod("Parse", BindingFlags.Public | BindingFlags.Static, new[] { typeof(string) })
                ?? throw new MissingMethodException(payloadType.FullName, "Parse");
            var json = JsonSerializer.Serialize(payload);
            method.Invoke(null, new[] { parse.Invoke(null, new object[] { json }) });

            _logger.LogInformation("JellyDub: registered {Feature} with {Plugin}", feature, pluginName);
            return true;
        }
        catch (Exception ex)
        {
            _logger.LogWarning(ex, "JellyDub: couldn't register {Feature} with {Plugin}", feature, pluginName);
            return false;
        }
    }
}

/// <summary>Callbacks the File Transformation plugin invokes by reflection.</summary>
public static class WebPatches
{
    /// <summary>Adds JellyDub's script to jellyfin-web's index.html.</summary>
    /// <param name="payload">The file as File Transformation passes it: { "contents": "..." }.</param>
    /// <returns>The patched file.</returns>
    public static string IndexHtml(PatchPayload payload)
    {
        var html = payload.Contents ?? string.Empty;
        if (html.Contains("JellyDub/web.js", StringComparison.Ordinal))
        {
            return html;
        }

        var version = typeof(WebPatches).Assembly.GetName().Version?.ToString() ?? "1";
        // index.html is served from <base>/web/, so ../JellyDub/ works with or without a base URL.
        var tag = $"<script plugin=\"JellyDub\" src=\"../JellyDub/web.js?v={version}\" defer></script>";
        var at = html.LastIndexOf("</body>", StringComparison.OrdinalIgnoreCase);
        return at < 0 ? html + tag : html.Insert(at, tag);
    }
}

/// <summary>The JSON File Transformation passes to a callback.</summary>
public class PatchPayload
{
    public string? Contents { get; set; }
}
