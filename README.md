# JellyDub: AI English dubs for anime in Jellyfin
Disclaimer: This is for legally acquired media(as a lot of older titles do not have dubs). Use at your own risk. 
JellyDub adds an **English (AI Dub)** audio track to anime episodes and movies. You pick it in
the audio menu like any other dub. Your video files are never modified: the dub is saved as a
sidecar file next to each episode.

```
Show S01E01.mkv
Show S01E01.English AI Dub.en.mka   ← the dub (Jellyfin lists it as an audio track)
Show S01E01.English AI Dub.en.srt   ← optional: the same translation as subtitles
```

## How it works

1. **Extract** the Japanese audio track. If the file has several tracks, JellyDub picks the one tagged `jpn`.
2. **Separate** (on by default): Demucs splits the voices from the music and effects. Clean voices make the voice matching far better.
3. **Transcribe and translate**: faster-whisper (Whisper `large-v3` by default) turns Japanese speech into timed English lines. This runs locally on your server.
4. **Cast**: each line is fingerprinted with a speaker-embedding model and the lines are grouped into characters (`spk0` has the most lines). Each character gets a ~10 second reference clip built from their clearest lines, so they keep one consistent voice for the whole episode.
5. **Act**: each line's loudness is compared with that character's usual level. Shouted lines get more emotion and volume, whispered lines less.
6. **Speak**: a text-to-speech engine reads each line aloud.
   - **Chatterbox** (default with an NVIDIA GPU): clones each character's voice from their reference clip and has an emotion control, so delivery follows the original acting.
   - **Kokoro** (default without a GPU): fast and clean. It can't clone, but each character gets a different stock voice, picked by whether they sound male or female.
   - **XTTS-v2**: an older cloning engine; non-commercial licence.
   - **Piper**: very light; fine on a CPU; one voice.
7. **Time-fit**: each line starts when the character speaks. Lines that run long are sped up, by 1.35× at most, and anything still too long is faded out so it doesn't overlap the next line.
8. **Mix**: the dub is laid over the soundtrack, with a touch of room tone so it sits in the scene rather than on top of it, and saved as Opus in a `.mka` file tagged `eng`. Jellyfin then refreshes the item.
   - With separation on, the Japanese voices are removed.
   - With it off, they're turned down under the English, like a documentary voice-over.

**When it runs** (each trigger can be turned on or off):
- **New items**: a new episode is queued about 2 minutes after it's added.
- **Scheduled task**: *Dashboard → Scheduled Tasks → JellyDub → Dub anime missing an AI dub*, nightly at 03:00.
- **Manual**: *Dashboard → Plugins → JellyDub*. Search for a series, season, episode or movie and click **Dub**. Tick **Redo** to replace an existing dub.

Jobs run one at a time. The settings page shows the queue with live progress, and each job can be cancelled.

**What gets dubbed:** items in the libraries you list (default: a library named `Anime`), plus, if
you enable it, anything with the *Anime* genre. Items that already have an English audio track
(a real dub) are skipped by default.

## What to expect

- **Quality.** Whisper's built-in translation is good, but it isn't a professional script, and TTS voices
  are flatter than real actors. Expect a solid "watchable" dub, not a studio one.
- **Speed (rough).** On a modern NVIDIA GPU (8 GB+), a 24-minute episode takes about 3–8 minutes with
  Whisper large-v3 + Kokoro. On CPU only, use Whisper `medium` or `small`. Even then, expect
  30–90+ minutes per episode. Demucs and Chatterbox add time: roughly 10–20 minutes per episode on a GPU
  for everything. Chatterbox on CPU only is too slow to be practical; use Kokoro there.
- **Models are downloaded at install time.** About 3 GB for Whisper large-v3, ~350 MB for Kokoro and ~3 GB for Chatterbox.
- **Voice matching is good, not perfect.** Characters with very similar voices can be merged, and one
  character who shouts in one scene and whispers in another can be split in two. See *Voices* below.
- Use it on media you own, for personal viewing.

## Install

### Ubuntu bare metal: one command

On a server where Jellyfin was installed from the official Jellyfin apt repository:

```bash
unzip jellyfin-plugin-jellydub-2.1.zip && cd jellyfin-plugin-jellydub
sudo ./install-ubuntu.sh            # add --all for Piper and XTTS too, --with-speaches for Speaches
```

The script:
- installs the system packages
- detects an NVIDIA GPU (with `--install-nvidia-driver` it installs the driver if one is missing)
- creates `/opt/jellydub/venv` (Python 3.12) with PyTorch, faster-whisper, Kokoro and Demucs
- creates a second environment, `/opt/jellydub/venv-voice`, for Chatterbox and speaker detection (it needs different library versions)
- downloads the models into `/var/lib/jellyfin/jellydub-models`
- installs the matching .NET SDK into `/opt/jellydub/dotnet`
- builds the plugin against your exact Jellyfin version and installs it
- writes default settings for your hardware
- tests everything as the `jellyfin` user and restarts Jellyfin

Run `./install-ubuntu.sh --help` for all options. It's safe to re-run for updates. Re-running keeps
your saved settings; add `--apply-recommended` to also switch them to the recommended voice setup
(Chatterbox, voice removal, speaker detection). `--no-chatterbox` and `--no-demucs` skip those parts.

The sections below are the manual steps, and the Docker route.

### 1. Build the plugin

You need the [.NET 10 SDK](https://dotnet.microsoft.com/download) for Jellyfin 12.x.

```bash
cd Jellyfin.Plugin.JellyDub
dotnet publish -c Release -o ../dist
```

Copy `dist/Jellyfin.Plugin.JellyDub.dll` into a new folder in your Jellyfin plugins directory, e.g.
`/config/plugins/JellyDub_2.1.0.0/` (Docker) or `/var/lib/jellyfin/plugins/JellyDub_1.5.0.0/`
(Debian/Ubuntu). Then restart Jellyfin.

> Build against your server's exact version. The default is Jellyfin 12.4 on .NET 10. For other
> versions, pass them on the command line, e.g. `-p:JellyfinVersion=12.2.0 -p:JellyfinTfm=net10.0`.
> For the old 10.x line, use `-p:JellyfinVersion=10.11.11 -p:JellyfinTfm=net9.0`. Plugins built for 10.x
> won't load on 12.x, and plugins built for 12.x won't load on 10.x.

### 2. Install the worker's Python environment

**Docker (recommended).** Build the provided image. It's the official Jellyfin image plus a Python 3.12
venv at `/opt/jellydub/venv`:

```bash
docker build -t jellyfin-jellydub .
```

Then use `jellyfin-jellydub` in place of `jellyfin/jellyfin` in your compose file. For GPU support, add:

```yaml
    deploy:
      resources:
        reservations:
          devices:
            - driver: nvidia
              count: all
              capabilities: [gpu]
```

**Bare metal (Debian/Ubuntu).** Create the venv as the user Jellyfin runs as:

```bash
sudo apt install python3-venv espeak-ng
sudo mkdir -p /opt/jellydub && sudo chown jellyfin: /opt/jellydub
sudo -u jellyfin python3 -m venv /opt/jellydub/venv
sudo -u jellyfin /opt/jellydub/venv/bin/pip install -r worker-requirements.txt
# NVIDIA GPU:
sudo -u jellyfin /opt/jellydub/venv/bin/pip install nvidia-cublas-cu12 "nvidia-cudnn-cu12==9.*"
```

If `pip install kokoro` fails on a very new Python, create the venv with Python 3.12 instead (for example `uv venv --python 3.12 /opt/jellydub/venv`).

Optional extras, installed into the same venv:
- `pip install demucs`: needed for "Remove the Japanese voices".
- `pip install coqui-tts`: needed for XTTS-v2 voice cloning.
- `pip install piper-tts`: Piper. Then download a voice (`.onnx` + `.json`) and put the `.onnx` path in **Voice**.

For Chatterbox and speaker detection, make a separate Python 3.12 venv (it pins PyTorch 2.6 and
Transformers 5.2, which would clash with the main one):

```bash
uv venv --python 3.12 /opt/jellydub/venv-voice
uv pip install --python /opt/jellydub/venv-voice/bin/python chatterbox-tts \
  --extra-index-url https://download.pytorch.org/whl/cu124 --index-strategy unsafe-best-match
```

On RTX 50-series cards add `--override` with a file containing `torch==2.7.1` and `torchaudio==2.7.1`,
and use the `cu128` index. The Docker image doesn't include this environment yet.

### 3. Configure

Go to *Dashboard → Plugins → JellyDub*:
- Set **Anime libraries** to your library names.
- Check that **Python interpreter** is `/opt/jellydub/venv/bin/python`.
- Pick a Whisper model (use `medium` if you have no GPU) and a voice engine.

Then use the search box to dub one episode as a test.

## Better meaning: subtitles and a language model (optional)

Whisper's translation is literal and sometimes wrong. Two settings under *Script: getting the meaning across* improve it:

1. **English script from.** *Subtitles if found, otherwise Whisper* (`auto`) uses an English `.srt`/`.ass` next to the video (e.g. `Show S01E01.en.srt`) or a text track inside it. Signs, songs, karaoke, `[sound descriptions]`, `NAME:` labels and honorifics (unless *Keep honorifics*) are removed, and JellyDub's own `.English AI Dub` subtitle file is ignored. Subtitles also skip Whisper entirely, which saves time. *Subtitles only* fails the job if none are found. Image subtitles (PGS/VobSub) can't be read.
2. **Rewrite lines with a language model.** Each line is rewritten as natural spoken English that keeps the meaning and tone and fits its time slot (about 17 characters per second; lines that come back too long get a second shortening pass). Lines the model fumbles keep their original text; if the model can't be reached the job fails with the reason.

Pick the model server in the settings:
- **Ollama:** `sudo ./install-ubuntu.sh --with-ollama` installs it and downloads `qwen2.5:7b-instruct` (about 5 GB, fits in 8 GB of GPU memory; `--llm-model NAME` for another). The installer sets `OLLAMA_KEEP_ALIVE=30s` so video memory is released before the voices run.
- **Speaches:** it forwards chat requests to Ollama (the installer points it there), so one address serves speech and text.
- **Other OpenAI-compatible server:** any URL, model name and optional key.

The *Test model* button asks the model for one word. Hand-edited `--segments-json` scripts are never rewritten.

## Emphasis and understanding the words (optional)

Three things work together so the dub leans on the right words:

1. **Story context.** With a language model on, it first reads the script (a sample for long episodes) and writes a short brief:
   what's happening, who the characters are, and how names and techniques should be said. The brief goes into every later request,
   so idioms, jokes, pronouns and names come out right, and it feeds the pronunciation notes below.
2. **Direction.** The model then goes through the lines as a director: for each one a *style* (normal, shout, whisper, question,
   sarcastic, sad, happy, angry, tender, urgent) and the one to three *words to stress*. Style changes how much emotion the voice gets
   and how loud the line is; a *question* gets its question mark. Needs *Let the model direct each line* (on by default with a model).
3. **The original actor.** *Copy the original actor's stress and pauses* measures each Japanese line for where it got louder or higher
   and where the actor paused, and maps those positions onto the English words. A word the model chose that the actor also leaned on is
   stressed harder; if the model chose nothing, the strongest peak is used. A pause in the original becomes a comma at the matching spot.
   It's a rough match, because Japanese and English word order differ, so treat it as a nudge.

How stress is applied depends on the voice engine: **Kokoro** reads `[word](+1)` stress marks. **Chatterbox, XTTS, Piper and Speaches** have
no stress control, so they get the style (emotion, loudness), question marks and pause commas only; *Write stressed words in capitals*
(experimental) tries capitals on Chatterbox and XTTS.

**Pronunciation notes** (*Emphasis and pronunciation* in the settings): one `term = how to say it` per line, e.g. `Kamehameha = kah-meh-hah-meh-hah`.
For Kokoro a value between slashes is read as phonemes: `Tanaka = /tɑːnɑːkɑː/`. Your lines beat the model's suggestions.

**Editing by hand.** `--dump-segments lines.json` now includes `style`, `stress` (words) and `pause_after` (word numbers from 0) per
line. Edit them and re-run with `--segments-json`; lines that already have a style or stress words are not re-directed.

## Speaches (optional)

[Speaches](https://github.com/speaches-ai/speaches) is an OpenAI-compatible speech server. With
`--with-speaches` the installer sets it up as the `jellydub-speaches` service on `127.0.0.1:8010`
(`--speaches-port N` to change it), downloads Whisper and Kokoro into it, and switches JellyDub to use
it for both transcription and voices. You can also point JellyDub at an existing server under
**Speaches server** in the plugin settings (there is a *Test connection* button).

- Transcription goes through its translations endpoint, which detects the language itself (you can't pin it to Japanese).
- Speaches voices are stock Kokoro voices, assigned per character; there is no voice cloning. Use Chatterbox if you want cloning.
- It unloads models after 5 minutes idle, so it doesn't hold your GPU memory between episodes.

## Manual dubbing, item pages and the sidebar

- **Settings page:** search for a series, season, movie or episode and press *Dub*; the queue below it shows progress and has *Cancel*.
- **Item page button (off by default since 1.8):** a *Dub* button appears next to Play on item pages for administrators (menu: Dub, Redo, Cancel).
- **Sidebar page (off by default since 1.7):** a *JellyDub* entry with the same search and queue, hidden for non-administrators.

The item button and the sidebar page need two other plugins, installed from the Jellyfin plugin catalogue
or their GitHub repositories: **File Transformation** and **Plugin Pages** (both by IAmParadox27).
Without them, JellyDub still works from its settings page. Restart Jellyfin after installing them.
The API itself is administrator-only, whatever the page shows.

## Plugin repository manifest (optional)

`make-manifest.sh --url https://your.host/jellydub` builds the plugin, zips it and writes
`release/manifest.json` (with the zip's MD5 and download URL). Host both files at that URL, then add
`https://your.host/jellydub/manifest.json` under *Dashboard → Plugins → Repositories*. This only
distributes the DLL; the Python side still comes from `install-ubuntu.sh`.

### Installing from your own GitHub repository

1. Put this folder in a GitHub repo (branch `main`).
2. Release: `git tag v2.1.0.0 && git push origin v1.8.0.0` (the tag must match `AssemblyVersion`). The *Release* workflow builds the plugin, attaches `JellyDub_2.1.0.0.zip` to a GitHub release and commits `manifest.json`.
3. In Jellyfin: *Dashboard → Plugins → Repositories → +*, URL
   `https://raw.githubusercontent.com/AMadTurtle/Jellydub/main/manifest.json`. JellyDub then appears in the catalogue and shows updates.
4. Still run `install-ubuntu.sh` once for the Python side (Whisper, voices, optional Speaches).

The official Jellyfin catalogue isn't an option: it only takes self-contained plugins, and this one needs the Python environment.

## Voices: making the dub sound alive

Recommended setup: **Chatterbox**, **Remove the Japanese voices** on, **Detect speakers** on. Settings
under *Voices and acting*:

- **Expressiveness** (0–1, default 0.6): how much the dub follows the original acting. 0 gives an even
  narrator read. Higher values give bigger shouts and softer whispers. Above ~0.8 can get theatrical.
- **Accent control** (0–1, default 0.3): Chatterbox's CFG weight. Cloning from Japanese audio can carry a
  Japanese accent into the English. Lower values reduce that; 0 removes it most but the delivery gets
  looser. Raise it if speech sounds rushed or slurred.
- **Blend into the scene**: a light room reflection and low-cut on the dub, so it doesn't sound
  "pasted on". Turn off for a dry studio sound.

**Fixing the cast by hand.** Run the worker with `--dump-segments lines.json`. Each line has a
`"speaker"` field. Rename speakers to merge or split characters, then re-run with
`--segments-json lines.json`. Speaker detection is skipped when every line already has a speaker.

**Tuning detection.** `--cast-merge 0.03` merges similar-sounding speakers more eagerly (fewer
characters); `-0.03` splits more. `--max-speakers` caps the cast (default 10).

## Test the worker by hand

The worker is a standalone script, so you can try settings before the plugin uses them. Jellyfin
writes it to `<jellyfin data dir>/jellydub/jellydub.py`:

```bash
/opt/jellydub/venv/bin/python jellydub.py \
  --input "Show S01E01.mkv" \
  --output "Show S01E01.English AI Dub.en.mka" \
  --srt "Show S01E01.English AI Dub.en.srt" \
  --whisper-model large-v3 --tts kokoro --voice af_heart
```

Useful flags:
- `--separate demucs`: remove the original voices.
- `--tts chatterbox`: voice cloning with emotion (needs `/opt/jellydub/venv-voice`, see `--voice-python`).
- `--expressiveness 0.6`, `--cfg-weight 0.3`, `--no-blend`, `--no-cast`: the *Voices* settings above.
- `--dump-segments lines.json`: save the translation.
- `--segments-json lines.json`: re-voice a translation you've hand-edited, skipping Whisper.
- `--keep-work`: keep the intermediate files.

Run with `--help` for the rest.

Kokoro voices to try: `af_heart`, `af_bella`, `am_michael`, `am_adam`, `bf_emma`, `bm_george`.

## Troubleshooting

- **Dub doesn't appear.** Refresh the item's metadata. The sidecar must sit next to the video and start with the video's exact file name.
- **"Could not start Python".** Check the interpreter path. In Docker, make sure you're running the `jellyfin-jellydub` image.
- **Whisper runs on CPU despite a GPU.** The container can't see the GPU, or the CUDA libraries are missing. Check that `nvidia-smi` works inside the container.
- **Everyone has the same voice.** You're on Kokoro without detection, or Piper. Switch to Chatterbox. If you are on Chatterbox, make sure *Remove the Japanese voices* is on; music in the reference clips ruins the cloning.
- **English has a Japanese accent.** Lower **Accent control**.
- **Flat, robotic delivery.** Raise **Expressiveness**, and use Chatterbox; Kokoro and Piper have no emotion control.
- **Lines sound rushed.** Lower **Max speed-up**. Long lines will then be cut short instead.
- **Opening/ending songs are "dubbed" as gibberish.** Turn on **Remove the Japanese voices**, which also helps Whisper ignore singing. You can also delete those lines from a `--dump-segments` file and re-run with `--segments-json`.
- **Installer seems stuck on Kokoro.** Before 1.2 this was ffmpeg waiting on the terminal (fixed). Otherwise it's usually a stalled download from huggingface.co or github.com. The installer now shows each file it downloads, gives up on a dead connection after a minute, and retries without Hugging Face's Xet downloader. To see what's running right now: `ps -eo pid,etime,args --forest | grep -E 'python|uv|pip' | grep -v grep`.
- **Dub has music but no voices** (1.2 and older). The voice engine failed on every line and the
  silent result was saved anyway. Update to 1.3, which reports the actual error instead, then use
  **Redo** on that episode (the broken file otherwise counts as an existing dub).
- **Manual dub search finds nothing / Dub does nothing.** Fixed in 1.5 (search now runs on the server and errors are shown on the page). Hard-refresh the browser (Ctrl+F5) after updating. Errors appear in red under the search box.
- **No Dub button on item pages or no sidebar entry.** Install File Transformation and Plugin Pages, restart Jellyfin, and make sure you're signed in as an administrator.
- **"no usable English subtitles found".** Set the script source to *Subtitles if found, otherwise Whisper*, or add an English `.srt`/`.ass` named like the video. Tracks with fewer than 10 dialogue lines are ignored.
- **"can't reach the language model".** `systemctl status ollama`, then *Test model* in the settings. For Speaches the address is Speaches' own; Ollama must be running behind it.
- **Stress or pauses sound wrong.** Turn off *Copy the original actor's stress and pauses*, or edit `style`/`stress`/`pause_after` in a
  `--dump-segments` file. Stress marks only affect Kokoro. If Kokoro reads `[word](+1)` aloud or garbles a line, tell me; it falls back to plain text when the engine errors.
- **A name is pronounced wrong.** Add `Name = respelling` under *How to say names and terms*.
- **Rewritten lines sound too different.** Try a bigger model, or turn the rewrite off and rely on subtitles alone.
- **Speaches: "can't reach Speaches".** `systemctl status jellydub-speaches` and `journalctl -u jellydub-speaches -n 50`.
- **Detailed logs.** Jellyfin's log at debug level for `Jellyfin.Plugin.JellyDub` shows the worker's full output.

## Versions

Each release goes up by 0.1. The version is set once, in `AssemblyVersion` in the `.csproj`
(the installer reads it from there), and mirrored in `__version__` in `Worker/jellydub.py` and in `build.yaml`.

- **2.1**: emphasis and understanding. A story brief for the language model, per-line direction (style and stressed words), the original
  actor's stress and pauses copied onto the English words, a pronunciation dictionary, and Kokoro stress marks. Ollama now gets an 8192-token context.
- **2.0**: security hardening. The *Test connection* / *Test model* buttons now send API keys in the request body
  instead of the URL (so they don't show up in Jellyfin's or a proxy's access logs), refuse link-local and cloud-metadata
  addresses, don't follow redirects and no longer echo the server's reply body.
- **1.9**: English subtitles as the script (sidecar or embedded, signs/songs/SDH filtered), a language-model rewrite
  for natural, speakable dialogue (Ollama, Speaches or any OpenAI-compatible server), installer option `--with-ollama`.
- **1.8**: fixes series pages going to a black screen. The item-page Dub button asked the server about the whole series on every page change; it no longer makes any request until you open its menu. The button is now off by default (*Add a Dub button to item pages* in the settings).
- **1.7**: the Plugin Pages sidebar page is now off by default (tick *Register a JellyDub page in the sidebar* in the settings to turn it on).
- **1.6**: fixes Speaches failing to start (`cannot enable executable stack`) on current kernels; the installer clears that flag on its ctranslate2 library (`fix-execstack.py`).
- **1.5**: Speaches support (transcription and voices; installer option `--with-speaches`), manual
  dubbing rebuilt (server-side search, visible errors, works on revisits of the settings page), a Dub
  button on item pages, and a JellyDub sidebar page through Plugin Pages (administrators only).
- **1.4**: fixes Chatterbox failing on every line with `'NoneType' object is not callable`. Its
  watermarking library needs `setuptools`, which the voice environment lacked. The installer now adds
  it and checks the watermarker loads; if it still can't, the voice helper carries on without the
  watermark and logs a warning.
- **1.3**: a dub where the voice engine failed is no longer written. Before, every failed line
  became silence, so a broken engine produced a "dub" with only the music. Now the job fails with
  the engine's error, and failed lines, warnings and errors appear in Jellyfin's normal log.
- **1.2**: fixes the installer's test hanging at the extract stage: ffmpeg was waiting on the
  terminal's keyboard. The worker no longer lets any tool it runs read the terminal.
- **1.1**: one consistent cloned voice per character (speaker detection), acting that follows the
  original (emotion and loudness), Chatterbox voice engine, room blend, voice removal on by default;
  installer shows download progress, times out on stalls, and logs where a stuck test was.
- **1.0**: first release: Whisper translation, Kokoro/XTTS/Piper voices, three triggers, Ubuntu installer.

## Layout

```
Jellyfin.Plugin.JellyDub/
  Plugin.cs                       plugin entry, writes the bundled worker to the data folder
  PluginServiceRegistrator.cs     DI registration
  Configuration/                  settings + settings page (search, queue, options)
  Services/DubQueue.cs            one-at-a-time job queue with status
  Services/DubWorkerService.cs    runs jobs, refreshes items afterwards
  Services/WorkerRunner.cs        launches Python, parses progress
  Services/LibraryWatcher.cs      "new item added" trigger
  Services/DubEligibility.cs      which items qualify, sidecar file names
  ScheduledTasks/DubMissingTask.cs  nightly sweep
  Api/JellyDubController.cs       /JellyDub/Items/{id}/Dub, /JellyDub/Status, Search, Items/{id}/Info (admin only)
  Worker/jellydub.py              the dubbing pipeline (embedded in the DLL)
  Web/                            item-page button script, Plugin Pages fragment
  Services/WebIntegration.cs      registers with File Transformation / Plugin Pages
  Worker/voicebox.py              Chatterbox + speaker embeddings, runs in venv-voice
AGENTS.md, CLAUDE.md          guide for AI agents working on the code
Dockerfile, worker-requirements.txt, build.yaml
```
