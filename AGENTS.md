# AGENTS.md: guide for AI agents working on JellyDub

JellyDub is a Jellyfin plugin (C#, net10.0, Jellyfin 12.4) that makes an English AI dub audio track for
anime. A Python worker does the heavy lifting; the plugin queues jobs, launches the worker and serves UI.
Read `README.md` for user-facing behaviour. This file is for changing the code.

## Layout
| Path | Role |
|---|---|
| `Jellyfin.Plugin.JellyDub/Plugin.cs`, `PluginServiceRegistrator.cs` | Entry, DI. Plugin writes the embedded worker to `<data>/jellydub/` |
| `Configuration/tuning.json` | **Every slider and preset**: key, range, default, worker option. The settings page and the setup screen both draw from it |
| `Configuration/PluginConfiguration.cs` + `configPage.html` | Settings. A slider needs a property, a `tuning.json` entry, a `Num(...)` line in `WorkerRunner` and a worker option. Anything else needs a property, an input id and an entry in the page's field lists |
| `Services/` | `DubQueue` (one job at a time), `DubWorkerService`, `WorkerRunner` (launches Python, parses `JELLYDUB_STAGE/PROGRESS` lines), `LibraryWatcher`, `DubEligibility`, `WebIntegration` |
| `Api/JellyDubController.cs` | `/JellyDub/*` endpoints, admin-only (policy `RequiresElevation`) except `web.js` |
| `Web/jellydub-web.js`, `jellydub-page.html` | Browser script and Plugin Pages fragment (embedded resources) |
| `Worker/jellydub.py` | Pipeline: extract, Demucs, transcribe/translate, cast, emotion, TTS, time-fit, mix |
| `Worker/voicebox.py` | Chatterbox + speaker embeddings; runs in a **separate venv** (`/opt/jellydub/venv-voice`) |
| `install.sh`, `jellydub` | One-line download-and-run; the command users get afterwards |
| `setup/jellydub_setup.py` | All installer decisions: options, setup screen (curses), what to install, writing settings. Standard library only |
| `install-ubuntu.sh` | Does the installing. Each part is a function run by `step` through `setup/show.py`, skipped when its stamp in `/opt/jellydub/.installed` matches |
| `tests/` | See *Verify* |
| `make-manifest.sh`, `.github/workflows/release.yml` | Jellyfin plugin-repository manifest and tag-triggered release |
| `fix-execstack.py` | Clears exec-stack flag on ctranslate2 libs (Speaches fails to start on new kernels otherwise) |

## Rules of the project
- **Versioning:** every release goes up by **0.1**. Version lives in `AssemblyVersion`/`FileVersion` in the
  `.csproj`; mirror it in `build.yaml`, `__version__` in `Worker/jellydub.py`, `make-manifest.sh`
  changelog and README Versions section. Release tag = `v<AssemblyVersion>` (e.g. `v2.5.0.0`).
- Don't build dual-GPU or low-priority-process support unless the owner asks (they said "not yet").
- Never write a silent or NaN dub; fail the job loudly (worker checks this).
- **Secrets never go in URLs or argv:** keys travel in request bodies (browser to plugin) and environment variables (plugin to worker). Endpoints that fetch an admin-typed URL must refuse link-local/metadata addresses and not follow redirects.
- **Licence:** GPL v3 (`LICENSE`), because the built plugin links Jellyfin's GPL-3.0-only packages. Only bring in code whose licence is compatible with it.
- **Disclaimer:** `DISCLAIMER.md` is the full text; the README, setup screen, installer and settings page carry one or two sentences and link to it. Word it
  as responsibility, not as conditions of use: the built plugin links Jellyfin's GPL-3.0-only libraries, and the GPL doesn't allow added restrictions.
- Admin-only: the API returns 403 for non-admins; client-side hiding is cosmetic.
- Keep `/etc`, models and venvs out of the repo. Worker runs as the `jellyfin` user.

## Verify before claiming done
- `python3 -m unittest discover -s tests`: consistency across files, the worker (real ffmpeg, stand-in voice and language model), the settings page in
  Chrome, and the setup screen in tmux. Tests skip themselves when a tool is missing, so read the output.
- `sudo JELLYDUB_SANDBOX=1 python3 -m unittest discover -s tests -p test_installer.py`: rehearses the installer with stand-ins for downloads. **It wipes
  `/opt/jellydub` and `/var/lib/jellyfin`: throwaway machines only.**
- No dotnet locally? Push a branch: the *Build* workflow compiles the plugin, runs all of the above, and loads it into a real Jellyfin 12.4
  (`tests/test_jellyfin.py`: API, permissions, previews, a dub, the settings page) with `tests/fake_worker.sh` as the voice engine.
- Still needs a real server: actual Whisper, Kokoro, Chatterbox, Speaches and Ollama, a GPU, and how it sounds.

## Gotchas learned the hard way
- **Never pipe into `sudo`, and never run `sudo` in the background.** Ubuntu 26.04 has sudo-rs: with a piped stdin it leaves the command without a
  keyboard, and suspends it (state `T`) the moment it touches the terminal, so `curl ... | sudo bash` froze before the setup screen (2.2, 2.3).
  `install.sh` calls `sudo ... < /dev/tty` itself; steps use `setpriv` to become the jellyfin user. `InATerminal` in `tests/test_installer.py` types the
  README's command into a real terminal; CI runs it on 26.04. Stand-ins for `sudo` hid this, so don't add one.
- **The installer has to show what it's doing.** The owner found a quiet one off-putting. Steps run under `setup/show.py`, which gives them a terminal of their
  own (so tools draw their progress bars) but not the real one. Announce each part with `detail`, and don't add `-q`.
- **Installer:** all variables are set before the steps, because each step runs as its own script and can't pass any back. `[[ x ]] && y` inside
  `$(...)` in an assignment kills the script under `set -e` when x is false. Guard every variable in an `rm -rf` with `${VAR:?}`.
- **Re-running the installer must not change saved settings.** `initial_choices` reads them back, `settings` writes only what the choices cover, and
  servers at non-local addresses are left alone.
- **Previews** (`DubJob.Preview`) use settings from the request, except the program paths, which always come from the saved settings. `Cache` in the worker
  keeps audio, script and direction per scene; anything that changes the script must be part of `script_key`.
- `BlendVoices` and `MatchEmphasis` are the old on/off versions of two sliders (`offSwitch` in `tuning.json`): false reads as 0.
- **ffmpeg under a tty/`timeout` stops on SIGTTIN.** Always `-nostdin` and `stdin=DEVNULL` for child processes (`no_tty()` in the worker, `</dev/null` in the installer).
- **`timeout` can't run shell functions.** Put the work in a script file.
- **Chatterbox** pins torch 2.6, needs its own venv and `setuptools<81` (resemble-perth watermarker is `None` otherwise: `'NoneType' object is not callable` on every line). `ensure_watermarker()` falls back with a warning.
- **A failed TTS line must not become silence:** the worker fails the job if >25% of lines fail (or 5+ early).
- **Jellyfin web keeps up to 3 page containers**, so `document.querySelector('#JellyDubConfigPage')` can return a stale copy. Bind per page element, scope selectors, always `.catch`.
- **Item-page button must not call the server on page load.** `Items/{id}/Info` walks every episode of a series; calling it on each DOM mutation hung series pages (black screen, v1.6). The menu fetches on click.
- **Plugin Pages `isEnabled` can't see the user**, so admin-only sidebar is: script removes the link for non-admins and the API 403s. Off by default (`RegisterPluginPage`), as is `ShowItemPageButton`.
- **File Transformation / Plugin Pages integration is by reflection** (`WebIntegration`): their parameter type is their own Newtonsoft `JObject`, built via its `Parse(string)`. Both plugins are optional; absence is not an error.
- **Speaches** (pinned commit in the installer): `/v1/audio/translations` has no language field; TTS has no cloning. It uses port **8010** (8000 is taken on the owner's server). ctranslate2 4.5 needs `fix-execstack.py` on Linux 6.x/new glibc. Service: `jellydub-speaches`.
- **API key for Speaches goes in env `JELLYDUB_SPEACHES_API_KEY`, never argv.**
- HF downloads can stall: installer sets `HF_HUB_DOWNLOAD_TIMEOUT`, retries with `HF_HUB_DISABLE_XET=1`, runs workers offline (`HF_HUB_OFFLINE=1`).
- NVIDIA 590 drivers drop Maxwell/Pascal/Volta (580 is last); PyTorch dropped Volta from cu128 from 2.11.

- **Script pipeline (1.9):** `find_subtitle_segments` (sidecar beats embedded; skips `AI Dub` files, signs/songs/SDH, needs >=10 lines)
  then `adapt_script` (batches of 20, JSON array replies, strips `<think>` and code fences, per-line fallback, shorten pass for
  lines over ~17 chars/s, raises if the server is unreachable). `--segments-json` input is never rewritten. LLM key via env
  `JELLYDUB_LLM_API_KEY`. Speaches only *forwards* `/v1/chat/completions` to `CHAT_COMPLETION_BASE_URL` (Ollama); it has no LLM of its own.
- **Delivery pipeline (2.1):** `build_brief` (one call; summary, characters, names with pronunciations) feeds `adapt_script` and
  `direct_script` (style + stress words per line, after casting; skips lines that already have style/stress). `analyze_delivery` measures
  loudness/pitch peaks and pauses per original line; `plan_line` merges model stress with audio peaks (word picked by relative character
  position, so approximate); `render_spoken` writes the engine text: `markup` = Kokoro `[word](+n)` (**unverified against real Kokoro**;
  KokoroTTS retries plain on error), `caps`, or `none`. `Pronouncer` applies `term = say` (user lines beat the model's). Engines expose an
  `emphasis` attribute. Segment JSON fields `style`, `stress`, `pause_after` (None = auto) are hand-editable. Ollama needs `OLLAMA_CONTEXT_LENGTH`
  (default 4096 silently truncates prompts).
- Test the script stages with a fake OpenAI-style HTTP server and a video with a text subtitle track (`ffmpeg -c:s ass`).

## Environment facts (owner's server)
Bare-metal Jellyfin 12.4 on Ubuntu 26.04, Quadro RTX 4000 8 GB (sm_75). Expect 20-40 min per episode with
Chatterbox. Another app already uses port 8000.

## Releasing
1. Bump versions (all places above) by 0.1, update README Versions, run the checks.
2. Commit to `main`, then `git tag v<version> && git push origin v<version>`.
3. The Release workflow builds, attaches `JellyDub_<version>.zip`, and commits `manifest.json`.
   Repo must be public for Jellyfin to fetch it. Catalogue URL:
   `https://raw.githubusercontent.com/AMadTurtle/Jellydub/main/manifest.json`.
4. Users still run `install-ubuntu.sh` for the Python side.
