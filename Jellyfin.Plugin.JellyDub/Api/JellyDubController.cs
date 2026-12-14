using System;
using System.Linq;
using System.Net.Http;
using System.Net.Http.Headers;
using System.Text.Json;
using System.Threading.Tasks;
using Jellyfin.Data.Enums;
using Jellyfin.Plugin.JellyDub.Services;
using MediaBrowser.Controller.Entities;
using MediaBrowser.Controller.Entities.TV;
using MediaBrowser.Controller.Library;
using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Http;
using Microsoft.AspNetCore.Mvc;

namespace Jellyfin.Plugin.JellyDub.Api;

/// <summary>
/// Manual triggers, search and status, used by the settings page, the item-page Dub button and the
/// Plugin Pages sidebar page. Admins only, except the browser script itself.
/// </summary>
[ApiController]
[Route("JellyDub")]
[Authorize(Policy = "RequiresElevation")]
public class JellyDubController : ControllerBase
{
    private readonly ILibraryManager _libraryManager;
    private readonly DubQueue _queue;
    private readonly IHttpClientFactory _httpClientFactory;

    public JellyDubController(ILibraryManager libraryManager, DubQueue queue, IHttpClientFactory httpClientFactory)
    {
        _libraryManager = libraryManager;
        _queue = queue;
        _httpClientFactory = httpClientFactory;
    }

    /// <summary>Dub one episode/movie, or every episode of a series or season.</summary>
    /// <param name="itemId">Episode, movie, season or series id.</param>
    /// <param name="redo">Delete an existing AI dub first and regenerate it.</param>
    [HttpPost("Items/{itemId}/Dub")]
    [ProducesResponseType(StatusCodes.Status200OK)]
    [ProducesResponseType(StatusCodes.Status404NotFound)]
    public ActionResult Dub([FromRoute] Guid itemId, [FromQuery] bool redo = false)
    {
        var item = _libraryManager.GetItemById(itemId);
        if (item is null)
        {
            return NotFound();
        }

        var targets = DubEligibility.IsDubbable(item)
            ? new[] { item }
            : _libraryManager.GetItemList(new MediaBrowser.Controller.Entities.InternalItemsQuery
                {
                    ParentId = item.Id,
                    Recursive = true,
                    IsVirtualItem = false
                })
                .Where(DubEligibility.IsDubbable)
                .OrderBy(i => i.ParentIndexNumber).ThenBy(i => i.IndexNumber)
                .ToArray();

        var queued = 0;
        foreach (var t in targets)
        {
            if (redo)
            {
                TryDelete(DubEligibility.AudioPath(t));
                TryDelete(DubEligibility.SubtitlePath(t));
            }

            if (!DubEligibility.AlreadyDubbed(t))
            {
                _queue.Enqueue(t.Id, t.Name, manual: true);
                queued++;
            }
        }

        return Ok(new { Queued = queued, Found = targets.Length });
    }

    /// <summary>Search the library for things to dub. Done server-side so it doesn't depend on
    /// which item APIs a given Jellyfin version exposes to plugin pages.</summary>
    [HttpGet("Search")]
    public ActionResult Search([FromQuery] string term, [FromQuery] int limit = 20)
    {
        if (string.IsNullOrWhiteSpace(term) || term.Trim().Length < 2)
        {
            return Ok(Array.Empty<object>());
        }

        var items = _libraryManager.GetItemList(new InternalItemsQuery
        {
            SearchTerm = term.Trim(),
            IncludeItemTypes = new[] { BaseItemKind.Series, BaseItemKind.Season, BaseItemKind.Episode, BaseItemKind.Movie },
            Recursive = true,
            IsVirtualItem = false,
            Limit = Math.Clamp(limit, 1, 50)
        });

        return Ok(items
            .OrderBy(i => KindOrder(i.GetBaseItemKind()))
            .Select(Describe));
    }

    /// <summary>What the item-page Dub button needs to know about one item.</summary>
    [HttpGet("Items/{itemId}/Info")]
    public ActionResult Info([FromRoute] Guid itemId)
    {
        var item = _libraryManager.GetItemById(itemId);
        if (item is null)
        {
            return NotFound();
        }

        var kind = item.GetBaseItemKind();
        if (kind is not (BaseItemKind.Series or BaseItemKind.Season or BaseItemKind.Episode or BaseItemKind.Movie))
        {
            return Ok(new { Supported = false });
        }

        var children = DubEligibility.IsDubbable(item)
            ? new[] { item }
            : _libraryManager.GetItemList(new InternalItemsQuery
                {
                    ParentId = item.Id,
                    Recursive = true,
                    IsVirtualItem = false,
                    IncludeItemTypes = new[] { BaseItemKind.Episode, BaseItemKind.Movie }
                })
                .Where(DubEligibility.IsDubbable)
                .ToArray();

        var job = _queue.Find(item.Id);
        var active = children
            .Select(c => _queue.Find(c.Id))
            .Count(j => j is not null && j.State is DubJobState.Queued or DubJobState.Running);

        return Ok(new
        {
            Supported = true,
            Kind = kind.ToString(),
            item.Name,
            Total = children.Length,
            Dubbed = children.Count(DubEligibility.AlreadyDubbed),
            Active = active,
            State = job?.State.ToString(),
            Stage = job?.Stage,
            Progress = job?.Progress,
            Message = job?.Message
        });
    }

    /// <summary>The browser script that adds the item-page Dub button. Loaded by index.html via the
    /// File Transformation plugin, before anyone is signed in, so it can't require auth. It's static
    /// code; everything it does afterwards goes through the admin-only endpoints above.</summary>
    [HttpGet("web.js")]
    [AllowAnonymous]
    public ActionResult WebScript() => Resource("jellydub-web.js", "application/javascript");

    /// <summary>The JellyDub page shown through the Plugin Pages plugin's sidebar entry.</summary>
    [HttpGet("Page")]
    public ActionResult Page() => Resource("jellydub-page.html", "text/html");

    /// <summary>Checks a Speaches server from the settings page: reachable, and are the models downloaded?</summary>
    [HttpGet("Speaches/Test")]
    public async Task<ActionResult> TestSpeaches(
        [FromQuery] string? url,
        [FromQuery] string? key,
        [FromQuery] string? stt,
        [FromQuery] string? tts)
    {
        if (string.IsNullOrWhiteSpace(url) || !Uri.TryCreate(url.Trim().TrimEnd('/') + "/", UriKind.Absolute, out var baseUri)
            || (baseUri.Scheme != Uri.UriSchemeHttp && baseUri.Scheme != Uri.UriSchemeHttps))
        {
            return Ok(new { Ok = false, Message = "Enter the server address, e.g. http://127.0.0.1:8010" });
        }

        using var http = _httpClientFactory.CreateClient();
        http.Timeout = TimeSpan.FromSeconds(10);
        if (!string.IsNullOrWhiteSpace(key))
        {
            http.DefaultRequestHeaders.Authorization = new AuthenticationHeaderValue("Bearer", key.Trim());
        }

        try
        {
            using var health = await http.GetAsync(new Uri(baseUri, "health")).ConfigureAwait(false);
            if (!health.IsSuccessStatusCode)
            {
                return Ok(new { Ok = false, Message = $"Reached the server, but /health answered {(int)health.StatusCode}." });
            }

            using var models = await http.GetAsync(new Uri(baseUri, "v1/models")).ConfigureAwait(false);
            if ((int)models.StatusCode is 401 or 403)
            {
                return Ok(new { Ok = false, Message = "The server wants an API key (or the key is wrong)." });
            }

            using var doc = JsonDocument.Parse(await models.Content.ReadAsStringAsync().ConfigureAwait(false));
            var ids = doc.RootElement.TryGetProperty("data", out var data) && data.ValueKind == JsonValueKind.Array
                ? data.EnumerateArray()
                    .Select(m => m.TryGetProperty("id", out var id) ? id.GetString() : null)
                    .Where(id => id is not null)
                    .ToHashSet(StringComparer.OrdinalIgnoreCase)
                : new System.Collections.Generic.HashSet<string?>();

            var missing = new[] { stt, tts }
                .Where(m => !string.IsNullOrWhiteSpace(m) && !ids.Contains(m!.Trim()))
                .ToList();
            return missing.Count == 0
                ? Ok(new { Ok = true, Message = "Connected. Both models are downloaded and ready." })
                : Ok(new
                {
                    Ok = false,
                    Message = "Connected, but not downloaded yet: " + string.Join(", ", missing)
                        + ". Re-run install-ubuntu.sh --with-speaches, or download them in Speaches."
                });
        }
        catch (Exception ex) when (ex is HttpRequestException or TaskCanceledException or JsonException)
        {
            return Ok(new { Ok = false, Message = "Couldn't reach Speaches: " + ex.Message });
        }
    }

    /// <summary>Checks the language model from the settings page by asking it for one word.</summary>
    [HttpGet("Llm/Test")]
    public async Task<ActionResult> TestLlm(
        [FromQuery] string? url,
        [FromQuery] string? key,
        [FromQuery] string? model)
    {
        if (string.IsNullOrWhiteSpace(url) || !Uri.TryCreate(url.Trim(), UriKind.Absolute, out var uri)
            || (uri.Scheme != Uri.UriSchemeHttp && uri.Scheme != Uri.UriSchemeHttps))
        {
            return Ok(new { Ok = false, Message = "Enter the server address, e.g. http://127.0.0.1:11434" });
        }

        if (string.IsNullOrWhiteSpace(model))
        {
            return Ok(new { Ok = false, Message = "Enter the model name, e.g. qwen2.5:7b-instruct" });
        }

        var baseUrl = url.Trim().TrimEnd('/');
        var endpoint = baseUrl.EndsWith("/chat/completions", StringComparison.Ordinal) ? baseUrl
            : baseUrl.EndsWith("/v1", StringComparison.Ordinal) ? baseUrl + "/chat/completions"
            : baseUrl + "/v1/chat/completions";

        using var http = _httpClientFactory.CreateClient();
        http.Timeout = TimeSpan.FromMinutes(3);   // the first request loads the model
        if (!string.IsNullOrWhiteSpace(key))
        {
            http.DefaultRequestHeaders.Authorization = new AuthenticationHeaderValue("Bearer", key.Trim());
        }

        var body = JsonSerializer.Serialize(new
        {
            model = model.Trim(),
            temperature = 0,
            stream = false,
            messages = new[] { new { role = "user", content = "Reply with the single word OK." } }
        });
        try
        {
            using var content = new StringContent(body, System.Text.Encoding.UTF8, "application/json");
            using var res = await http.PostAsync(new Uri(endpoint), content).ConfigureAwait(false);
            var text = await res.Content.ReadAsStringAsync().ConfigureAwait(false);
            if (!res.IsSuccessStatusCode)
            {
                var hint = (int)res.StatusCode == 404 ? " (is the model downloaded? e.g. ollama pull " + model.Trim() + ")" : string.Empty;
                return Ok(new { Ok = false, Message = $"The server answered {(int)res.StatusCode}{hint}: {(text.Length > 200 ? text[..200] : text)}" });
            }

            using var doc = JsonDocument.Parse(text);
            var reply = doc.RootElement.GetProperty("choices")[0].GetProperty("message").GetProperty("content").GetString();
            return Ok(new { Ok = true, Message = "Connected. The model answered: " + (reply ?? string.Empty).Trim() });
        }
        catch (Exception ex) when (ex is HttpRequestException or TaskCanceledException or JsonException or System.Collections.Generic.KeyNotFoundException or InvalidOperationException)
        {
            return Ok(new { Ok = false, Message = "Couldn't get an answer: " + ex.Message });
        }
    }

    [HttpDelete("Items/{itemId}/Dub")]
    public ActionResult Cancel([FromRoute] Guid itemId) =>
        _queue.CancelJob(itemId) ? Ok() : NotFound();

    [HttpGet("Status")]
    public ActionResult Status() =>
        Ok(_queue.Snapshot().Select(j => new
        {
            j.ItemId,
            j.Name,
            State = j.State.ToString(),
            j.Stage,
            j.Progress,
            j.Message,
            j.Manual,
            j.QueuedAt,
            j.FinishedAt
        }));

    private static int KindOrder(BaseItemKind kind) => kind switch
    {
        BaseItemKind.Series => 0,
        BaseItemKind.Movie => 1,
        BaseItemKind.Season => 2,
        _ => 3
    };

    private object Describe(BaseItem i)
    {
        var job = _queue.Find(i.Id);
        string label = i.Name;
        if (i is Episode ep)
        {
            label = string.Format(
                System.Globalization.CultureInfo.InvariantCulture,
                "{0} S{1:00}E{2:00} - {3}",
                ep.SeriesName,
                ep.ParentIndexNumber ?? 0,
                ep.IndexNumber ?? 0,
                ep.Name);
        }
        else if (i is Season season)
        {
            label = $"{season.SeriesName} - {season.Name}";
        }
        else if (i.ProductionYear is int year)
        {
            label = $"{i.Name} ({year})";
        }

        return new
        {
            Id = i.Id,
            Label = label,
            Kind = i.GetBaseItemKind().ToString(),
            Dubbed = DubEligibility.IsDubbable(i) && DubEligibility.AlreadyDubbed(i),
            State = job?.State.ToString()
        };
    }

    private ActionResult Resource(string fileName, string contentType)
    {
        var asm = GetType().Assembly;
        var name = asm.GetManifestResourceNames()
            .FirstOrDefault(n => n.EndsWith("." + fileName, StringComparison.Ordinal));
        var stream = name is null ? null : asm.GetManifestResourceStream(name);
        if (stream is null)
        {
            return NotFound();
        }

        Response.Headers["Cache-Control"] = "no-cache";
        return File(stream, contentType);
    }

    private static void TryDelete(string path)
    {
        try
        {
            if (System.IO.File.Exists(path))
            {
                System.IO.File.Delete(path);
            }
        }
        catch (System.IO.IOException)
        {
            // in use; the job will skip as already dubbed
        }
    }
}
