# JellyDub: AI English dubs for anime in Jellyfin

> **Disclaimer:** JellyDub is for legally acquired media only (a lot of older titles never got a dub), for your own private viewing. You are
> responsible for how you use it, and you use it at your own risk. It comes with no warranty. Please read the [full disclaimer](DISCLAIMER.md).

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
- Use it on media you own, for personal viewing. See the [disclaimer](DISCLAIMER.md).

## Install

On an Ubuntu server with Jellyfin from its official repository (not Docker):

```bash
curl -fsSL https://raw.githubusercontent.com/AMadTurtle/Jellydub/main/install.sh | bash
```

It asks for your password when it needs it, so leave out `sudo`. Then a setup screen opens. Move with the arrow keys:

- **Install:** one *Quality* slider (Quick, Good, Great, Best) sets everything, and the rows below fine-tune it: voice engine, Whisper
  model, language model, and so on. It starts at what suits your hardware, and shows the disk space and a rough time per episode as you change things.
- **Sound:** the same presets and sliders as the settings page in Jellyfin.
- **Review:** what will be installed, and any warnings. Nothing happens until you press *Install*.

After that it lists what's already there and what it's going to do, and shows each step's output and downloads as they happen.

From a download or a clone, `sudo ./install-ubuntu.sh` does the same.

| Afterwards | |
|---|---|
| `sudo jellydub setup` | the setup screen again; only what you change gets installed |
| `sudo jellydub sound` | just the sliders |
| `sudo jellydub update` | newest version, keeping your settings |
| `jellydub status`, `jellydub log` | what's running, and the last install's log |
| `sudo jellydub uninstall` | removes everything except your dubs, settings and Ollama |

If an install stops or fails, run the same command again: finished parts are skipped.

**Without the screen.** Every choice is also an option, e.g. `sudo ./install-ubuntu.sh -y --quality best --preset action --set DubVolume=2`.
`--help` lists the options and `--list-sliders` the sliders. With `-y`, anything you don't mention keeps its current value.

| Quality | Whisper | Voices | Also |
|---|---|---|---|
| Quick | small | Kokoro, one voice | Japanese stays faintly underneath |
| Good | medium | Kokoro, one per character | Japanese voices removed |
| Great | large-v3 | Chatterbox, cloned per character | Japanese voices removed |
| Best | large-v3 | Chatterbox, cloned per character | plus a language model that rewrites and directs the lines |

**Where things go:** programs in `/opt/jellydub`, models in `/var/lib/jellyfin/jellydub-models`, the install log in `/var/log/jellydub-install.log`.
The plugin is compiled on your server against your exact Jellyfin version.

### Docker

Build the provided image (the official Jellyfin image plus a Python environment) and use `jellyfin-jellydub` in place of `jellyfin/jellyfin`:

```bash
docker build -t jellyfin-jellydub .
```

For a GPU, add to the service in your compose file:

```yaml
    deploy:
      resources:
        reservations:
          devices:
            - driver: nvidia
              count: all
              capabilities: [gpu]
```

Then build the plugin with the [.NET 10 SDK](https://dotnet.microsoft.com/download) and restart Jellyfin:

```bash
dotnet publish Jellyfin.Plugin.JellyDub -c Release -o dist
# copy dist/Jellyfin.Plugin.JellyDub.dll into /config/plugins/JellyDub/
```

Build against your server's version, e.g. `-p:JellyfinVersion=12.2.0 -p:JellyfinTfm=net10.0`, or `-p:JellyfinVersion=10.11.11 -p:JellyfinTfm=net9.0`
for the 10.x line. The image doesn't include Chatterbox or speaker detection yet.

## Dialling in the sound

*Dashboard → Plugins → JellyDub* starts with presets (Balanced, Action, Calm, Clear dialogue, Close to the original) and sliders for the mix,
acting, timing and rewriting. The box next to each slider takes exact values.

**Hear it on a real scene:** pick an episode, choose a spot and 10 to 60 seconds, and press *Hear it*. JellyDub dubs just that scene with the
sliders as they are on the page, without saving anything or touching the episode. The last three takes stay on the page to compare. The first try
of a scene takes longest; after that, only what your sliders changed is redone. A preview goes ahead of waiting episodes, but waits for one that is
being dubbed. Voices are picked from the scene alone, so a full episode can cast characters differently.

| Slider | What it's for |
|---|---|
| Dub voices, Music and effects | their levels in the mix |
| Dip the music under speech | lowers the soundtrack only while someone talks |
| Room sound on the voices | 0 is a dry studio; more puts voices in the scene |
| Expressiveness | how hard the dub follows the original acting. Above 80% can get theatrical |
| Follow the actor's stress and pauses | leans on English words where the Japanese actor did |
| Voice variation | Chatterbox: lower it if lines come out odd |
| Hold on to the original voice's rhythm | Chatterbox: lower removes the Japanese accent cloning carries over; raise it if speech sounds slurred |
| Speaking pace, Most a long line may be sped up | how fast lines are, and how much they're squeezed to fit |
| Voice timing | shifts every line, for subtitles that run early or late |
| How freely lines are rewritten, Line length | need a language model |
| Telling characters apart, Most characters, Voice sample | under *Voices and speed* |

Sliders the current engine doesn't use are dimmed and say why. Names, ranges, defaults and presets live in one file,
`Configuration/tuning.json`, which both the settings page and the setup screen draw from.

## Better meaning: subtitles and a language model (optional)

Whisper's translation is literal and sometimes wrong. Two settings under *Script and names* improve it:

1. **English script from.** *Subtitles if found, otherwise Whisper* (`auto`) uses an English `.srt`/`.ass` next to the video (e.g. `Show S01E01.en.srt`) or a text track inside it. Signs, songs, karaoke, `[sound descriptions]`, `NAME:` labels and honorifics (unless *Keep honorifics*) are removed, and JellyDub's own `.English AI Dub` subtitle file is ignored. Subtitles also skip Whisper entirely, which saves time. *Subtitles only* fails the job if none are found. Image subtitles (PGS/VobSub) can't be read.
2. **Rewrite lines with a language model.** Each line is rewritten as natural spoken English that keeps the meaning and tone and fits its time slot (about 17 characters per second; lines that come back too long get a second shortening pass). Lines the model fumbles keep their original text; if the model can't be reached the job fails with the reason.

Pick the model server in the settings:
- **Ollama:** `sudo jellydub setup` installs it: move *Language model* off *Off*. The medium model, `qwen2.5:7b-instruct`, is about 5 GB and fits in 8 GB of GPU memory. `--llm-model NAME` takes any other. The installer sets `OLLAMA_KEEP_ALIVE=30s` so video memory is released before the voices run.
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
   and how loud the line is; a *question* gets its question mark. Needs *Direct each line* (on by default with a model).
3. **The original actor.** *Follow the actor's stress and pauses* measures each Japanese line for where it got louder or higher
   and where the actor paused, and maps those positions onto the English words. A word the model chose that the actor also leaned on is
   stressed harder; if the model chose nothing, the strongest peak is used. A pause in the original becomes a comma at the matching spot.
   It's a rough match, because Japanese and English word order differ, so treat it as a nudge.

How stress is applied depends on the voice engine: **Kokoro** reads `[word](+1)` stress marks. **Chatterbox, XTTS, Piper and Speaches** have
no stress control, so they get the style (emotion, loudness), question marks and pause commas only; *Write stressed words in capitals*
(experimental) tries capitals on Chatterbox and XTTS.

**Pronunciation notes** (*Script and names* in the settings): one `term = how to say it` per line, e.g. `Kamehameha = kah-meh-hah-meh-hah`.
For Kokoro a value between slashes is read as phonemes: `Tanaka = /tɑːnɑːkɑː/`. Your lines beat the model's suggestions.

**Editing by hand.** `--dump-segments lines.json` now includes `style`, `stress` (words) and `pause_after` (word numbers from 0) per
line. Edit them and re-run with `--segments-json`; lines that already have a style or stress words are not re-directed.

## Speaches (optional)

[Speaches](https://github.com/speaches-ai/speaches) is an OpenAI-compatible speech server. Most people don't need it. Turn on *Transcribe
with a Speaches server* in `sudo jellydub setup` (or use `--with-speaches`) and the installer sets it up as the `jellydub-speaches` service on
`127.0.0.1:8010` (`--speaches-port N` to change it). It only does the transcribing; for its voices too, pick *Speaches* as the voice engine. To use
a server you already have, enter it under **Speaches server** in the plugin settings (there is a *Test connection* button).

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
2. Release: `git tag v2.5.0.0 && git push origin v2.5.0.0`, or publish a release with that new tag on GitHub (the tag must match `AssemblyVersion`). The *Release* workflow builds the plugin, attaches `JellyDub_2.5.0.0.zip` to a GitHub release and commits `manifest.json`.
3. In Jellyfin: *Dashboard → Plugins → Repositories → +*, URL
   `https://raw.githubusercontent.com/AMadTurtle/Jellydub/main/manifest.json`. JellyDub then appears in the catalogue and shows updates.
4. Still run `install-ubuntu.sh` once for the Python side (Whisper, voices, optional Speaches).

The official Jellyfin catalogue isn't an option: it only takes self-contained plugins, and this one needs the Python environment.

## Fixing the cast by hand

Run the worker with `--dump-segments lines.json`. Each line has a
`"speaker"` field. Rename speakers to merge or split characters, then re-run with
`--segments-json lines.json`. Speaker detection is skipped when every line already has a speaker.

Often the *Telling characters apart* slider is enough.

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
- Every slider is an option too, e.g. `--expressiveness 0.6 --dub-gain-db 2` (`tuning.json` has the names).
- `--clip-start 180 --clip-seconds 30 --cache-dir /tmp/jd`: just one scene, quickly.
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
- **English has a Japanese accent.** Lower **Hold on to the original voice's rhythm**.
- **Flat, robotic delivery.** Raise **Expressiveness**, and use Chatterbox; Kokoro and Piper have no emotion control.
- **Lines sound rushed.** Lower **Line length** if a language model rewrites the lines, or **Most a long line may be sped up**; long lines are then cut short instead.
- **Opening/ending songs are "dubbed" as gibberish.** Turn on **Remove the Japanese voices**, which also helps Whisper ignore singing. You can also delete those lines from a `--dump-segments` file and re-run with `--segments-json`.
- **The one-line install stops at "Downloading JellyDub..."** (2.2 and 2.3, on Ubuntu 26.04). Press Ctrl-C and use the command above, without `sudo`.
- **The install failed.** It says which part and why; the whole log is in `/var/log/jellydub-install.log`. Run it again to carry on, or add `--repair` to redo every part.
- **"Hear it" says it's waiting.** An episode is being dubbed; the preview goes next.
- **Dub has music but no voices** (1.2 and older). The voice engine failed on every line and the
  silent result was saved anyway. Update to 1.3, which reports the actual error instead, then use
  **Redo** on that episode (the broken file otherwise counts as an existing dub).
- **Manual dub search finds nothing / Dub does nothing.** Fixed in 1.5 (search now runs on the server and errors are shown on the page). Hard-refresh the browser (Ctrl+F5) after updating. Errors appear in red under the search box.
- **No Dub button on item pages or no sidebar entry.** Install File Transformation and Plugin Pages, restart Jellyfin, and make sure you're signed in as an administrator.
- **"no usable English subtitles found".** Set the script source to *Subtitles if found, otherwise Whisper*, or add an English `.srt`/`.ass` named like the video. Tracks with fewer than 10 dialogue lines are ignored.
- **"can't reach the language model".** `systemctl status ollama`, then *Test model* in the settings. For Speaches the address is Speaches' own; Ollama must be running behind it.
- **Stress or pauses sound wrong.** Turn down *Follow the actor's stress and pauses*, or edit `style`/`stress`/`pause_after` in a
  `--dump-segments` file. Stress marks only affect Kokoro. If Kokoro reads `[word](+1)` aloud or garbles a line, please open an issue; it falls back to plain text when the engine errors.
- **A name is pronounced wrong.** Add `Name = respelling` under *How to say names and terms*.
- **Rewritten lines sound too different.** Try a bigger model, or turn the rewrite off and rely on subtitles alone.
- **Speaches: "can't reach Speaches".** `systemctl status jellydub-speaches` and `journalctl -u jellydub-speaches -n 50`.
- **Detailed logs.** Jellyfin's log at debug level for `Jellyfin.Plugin.JellyDub` shows the worker's full output.

## Versions

Each release goes up by 0.1. The version is set once, in `AssemblyVersion` in the `.csproj`
(the installer reads it from there), and mirrored in `__version__` in `Worker/jellydub.py` and in `build.yaml`.

- **2.5**: JellyDub now has a [licence](LICENSE): GNU GPL v3. Also fixes Ctrl-C sometimes leaving a download running in the background, and a release
  not reaching the catalogue when `main` changed at the same moment.
- **2.4**: fixes the installer. The one-line install froze on Ubuntu 26.04 before its setup screen appeared; the command is now without `sudo`. The installer
  also shows what it's doing again: what it found, what it's skipping, and the live output and download progress of every step.
- **2.3**: a [disclaimer](DISCLAIMER.md), also shown on the setup screen, during installs and on the settings page.
- **2.2**: rebuilt installer and sliders.
  - One-line install with a setup screen, a single *Quality* slider, and rough disk and time figures. Re-runs keep your settings and only do what's missing;
    interrupted installs carry on. New `jellydub` command.
  - 20 sliders and five presets, on the settings page and in the terminal, with *Hear it* to try them on a real scene before saving.
  - **Changed:** `--with-speaches` now only moves transcription to Speaches. It used to switch the voice engine too, which silently turned off voice
    cloning even with `--apply-recommended`. Pick Speaches as the voice engine if you want its voices.
  - Fixed: with the Japanese voices left in, the last second of the dub was sometimes cut off (seen with ffmpeg 6.1).
  - Tests for the worker, settings page, setup screen and installer, run on GitHub with every change.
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
install.sh                        one-line install: downloads this and starts the installer
install-ubuntu.sh                 does the installing, step by step
setup/jellydub_setup.py           setup screen, options, what to install, writes the settings
setup/show.py                     runs a step: shows its output live, logs it, stops it cleanly
jellydub                          the "jellydub" command
Jellyfin.Plugin.JellyDub/
  Plugin.cs                       plugin entry, writes the bundled worker to the data folder
  Configuration/tuning.json       the sliders and presets
  Configuration/                  settings + settings page
  Services/DubQueue.cs            one-at-a-time job queue; previews go first
  Services/DubWorkerService.cs    runs jobs, refreshes items afterwards
  Services/WorkerRunner.cs        launches Python, parses progress
  Services/LibraryWatcher.cs      "new item added" trigger
  Services/DubEligibility.cs      which items qualify, sidecar file names
  Services/WebIntegration.cs      registers with File Transformation / Plugin Pages
  ScheduledTasks/DubMissingTask.cs  nightly sweep
  Api/JellyDubController.cs       /JellyDub/... (admin only): dub, search, status, preview, tests
  Web/                            item-page button script, Plugin Pages fragment
  Worker/jellydub.py              the dubbing pipeline (embedded in the DLL)
  Worker/voicebox.py              Chatterbox + speaker embeddings, runs in venv-voice
tests/                            python3 -m unittest discover -s tests
DISCLAIMER.md                     whose responsibility is what
LICENSE                           GNU GPL v3
AGENTS.md, CLAUDE.md              guide for AI agents working on the code
Dockerfile, worker-requirements.txt, build.yaml
```

## License

Copyright (C) 2026 AMadTurtle and contributors.

JellyDub is free software under the [GNU General Public License, version 3](LICENSE). You may use, study, change and share it. If you pass on JellyDub
or something built from it, you have to do so under the same licence and include the source. It comes with no warranty.

That covers JellyDub's own code. The programs and AI models the installer downloads have their own licences; XTTS-v2, for example, is for
non-commercial use only. See also the [disclaimer](DISCLAIMER.md).
