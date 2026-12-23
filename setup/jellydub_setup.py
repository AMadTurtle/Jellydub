#!/usr/bin/env python3
"""The thinking part of the JellyDub installer: what's here, what to install, how to set it up.

install-ubuntu.sh calls it three times:
    choose  look at the server and the current settings, apply the command-line options, show the
            setup screen (unless -y or no terminal), and write the answers to a file
    shell   print those answers as shell variables
    apply   write them into the plugin's settings
Only the Python standard library is used."""
import argparse
import curses
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import textwrap
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = "/opt/jellydub"
LOCAL_OLLAMA = "http://127.0.0.1:11434"

with open(os.path.join(HERE, "Jellyfin.Plugin.JellyDub", "Configuration", "tuning.json"), encoding="utf-8") as _f:
    TUNING = json.load(_f)
DIALS = {d["key"]: d for d in TUNING["sliders"]}
SOUND_GROUPS = [g["id"] for g in TUNING["groups"] if g["sound"]]

ENGINES = {
    "chatterbox": ("Chatterbox", "Clones each character's voice, with emotion. Needs an NVIDIA GPU to be practical."),
    "kokoro": ("Kokoro", "Natural stock voices, a different one per character. Fast, and fine without a GPU."),
    "speaches": ("Speaches", "Kokoro voices from a Speaches server, which this installs if you don't have one."),
    "xtts": ("XTTS-v2", "Older voice cloning. Its licence allows non-commercial use only; choosing it accepts that."),
    "piper": ("Piper", "Very light, one voice for everyone."),
}
WHISPER = {"small": "Fast, rougher translation", "medium": "Good balance", "large-v3": "Best translation, slowest"}
DISCLAIMER = "For media you legally own, for private viewing. How you use it is your responsibility, and it comes with no warranty."
DISCLAIMER_URL = "github.com/AMadTurtle/Jellydub/blob/main/DISCLAIMER.md"
LLMS = {"": "Off", "qwen2.5:3b-instruct": "Small (3B)", "qwen2.5:7b-instruct": "Medium (7B)", "qwen2.5:14b-instruct": "Large (14B)"}

# One slider that sets everything below it.
QUALITY = [
    ("Quick", "Fast and rough: small models, one voice, Japanese left faintly underneath.",
     dict(whisper="small", engine="kokoro", separate=False, cast=False, llm="")),
    ("Good", "Stock voices, a different one per character, Japanese voices removed.",
     dict(whisper="medium", engine="kokoro", separate=True, cast=True, llm="")),
    ("Great", "Best translation, and each character's own voice cloned.",
     dict(whisper="large-v3", engine="chatterbox", separate=True, cast=True, llm="")),
    ("Best", "Great, plus a language model that rewrites lines and directs the acting.",
     dict(whisper="large-v3", engine="chatterbox", separate=True, cast=True, llm="qwen2.5:7b-instruct")),
]

# Rough sizes in GB: (with a GPU, without).
SIZES = {"main": (5, 1.5), "voice": (4.5, 1.5), "speaches": (5, 2), "ollama": (3, 1), "dotnet": (0.6, 0.6)}
MODEL_SIZES = {"small": 0.5, "medium": 1.5, "large-v3": 3.1, "large-v2": 3.1, "kokoro": 0.4, "demucs": 0.1, "chatterbox": 3.2,
               "xtts": 1.9, "piper": 0.1, "speaker detection": 0.1, "qwen2.5:3b-instruct": 1.9, "qwen2.5:7b-instruct": 4.7,
               "qwen2.5:14b-instruct": 9.0}


# --------------------------------------------------------------------------- what's here

def out(*cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def detect(data_dir, root=ROOT):
    """The server: GPU, free disk, Jellyfin's libraries, and what an earlier run installed."""
    hw = {"gpu": "", "vram": 0.0, "cuda_arch": "", "driver": "", "root": root, "data": data_dir}
    line = out("nvidia-smi", "--query-gpu=name,memory.total,compute_cap,driver_version", "--format=csv,noheader,nounits").splitlines()
    if line:
        parts = [p.strip() for p in line[0].split(",")]
        if len(parts) == 4 and parts[1].replace(".", "").isdigit():
            hw.update(gpu=parts[0], vram=float(parts[1]) / 1024, cuda_arch=parts[2], driver=parts[3])
    probe = root if os.path.isdir(root) else "/opt" if os.path.isdir("/opt") else "/"
    hw["free"] = shutil.disk_usage(probe).free / 1e9
    try:
        hw["libraries"] = sorted(e.name for e in os.scandir(os.path.join(data_dir, "root", "default")) if e.is_dir())
    except OSError:
        hw["libraries"] = []

    hub = os.path.join(data_dir, "jellydub-models", "huggingface", "hub")
    has = lambda *p: os.path.exists(os.path.join(*p))
    here = set()
    for name, path in (("main", (root, "venv/bin/python")), ("voice", (root, "venv-voice/bin/python")),
                       ("speaches", (root, "speaches/.venv/bin/python")), ("dotnet", (root, "dotnet/dotnet")),
                       ("kokoro", (hub, "models--hexgrad--Kokoro-82M")), ("piper", (root, "voices/en_US-lessac-medium.onnx")),
                       ("chatterbox", (hub, "models--ResembleAI--chatterbox")), ("speaker detection", (hub, "models--ResembleAI--chatterbox")),
                       ("demucs", (data_dir, "jellydub-models/torch/hub/checkpoints")), ("xtts", (data_dir, "jellydub-models/tts"))):
        if has(*path):
            here.add(name)
    here.update(w for w in ("small", "medium", "large-v3", "large-v2") if has(hub, f"models--Systran--faster-whisper-{w}"))
    if shutil.which("ollama"):
        here.add("ollama")
        for m in LLMS:
            name, _, tag = m.partition(":")
            if m and any(has(d, "models/manifests/registry.ollama.ai/library", name, tag)
                         for d in ("/usr/share/ollama/.ollama", "/root/.ollama")):
                here.add(m)
    hw["installed"] = sorted(here)
    return hw


def read_config(path):
    try:
        return {e.tag: (e.text or "") for e in ET.parse(path).getroot()}
    except (OSError, ET.ParseError):
        return {}


def is_local(url):
    return not url.strip() or re.match(r"^https?://(127\.\d+\.\d+\.\d+|localhost|\[::1\])(:|/|$)", url.strip()) is not None


# --------------------------------------------------------------------------- the choices

def recommended_quality(hw):
    return 0 if not hw["gpu"] else 1 if hw["vram"] < 5.5 else 2


def default_dials():
    return {k: d["default"] for k, d in DIALS.items()}


def initial_choices(hw, config, last=None):
    """A fresh install gets what suits the hardware; an existing one starts from its current settings."""
    c = {"whisper": "", "engine": "", "separate": True, "cast": True, "llm": "", "llm_backend": "off", "transcribe": "local",
         "subtitles": True, "script_from": "", "libraries": "", "extras": [], "speaches_port": 8010, "speaches_url": "", "cpu": False,
         "dials": default_dials(), "fresh": not config}
    if not config:
        c.update(QUALITY[recommended_quality(hw)][2])
        anime = [n for n in hw["libraries"] if "anime" in n.lower()]
        c["libraries"] = "\n".join(anime) or "Anime"
        return c
    flag = lambda k, default: config.get(k, str(default)).strip().lower() == "true"
    c["whisper"] = config.get("WhisperModel") or "large-v3"
    c["engine"] = config.get("TtsEngine") or "kokoro"
    c["separate"], c["cast"] = flag("SeparateVocals", False), flag("CastVoices", True)
    c["transcribe"] = config.get("TranscribeWith") or "local"
    c["script_from"] = config.get("ScriptFrom") or "whisper"
    c["subtitles"] = c["script_from"] != "whisper"
    c["libraries"] = config.get("Libraries", "Anime")
    # "cpu" in the settings only counts as a decision if there was a GPU to turn down at the time;
    # otherwise a GPU or driver added later would never be used.
    last = last or {}
    c["cpu"] = config.get("Device") == "cpu" and bool(last.get("hw", {}).get("gpu"))
    c["llm_backend"] = config.get("LlmBackend") or "off"
    if c["llm_backend"] == "ollama" and not is_local(config.get("LlmUrl", "")):
        c["llm_backend"] = "custom"                                  # someone else's server: leave it alone
    c["llm"] = {"off": "", "custom": "custom"}.get(c["llm_backend"], config.get("LlmModel") or "qwen2.5:7b-instruct")
    url = config.get("SpeachesUrl", "")
    if is_local(url):
        port = re.search(r":(\d+)", url.split("//")[-1])
        c["speaches_port"] = int(port.group(1)) if port else 8010
    else:
        c["speaches_url"] = url
    for k, d in DIALS.items():
        try:
            c["dials"][k] = float(config[k])
        except (KeyError, ValueError):
            pass
        if d.get("offSwitch") and not flag(d["offSwitch"], True):
            c["dials"][k] = d["min"]
    return c


def quality_of(c):
    """Which quality step the choices match, or None for a custom mix."""
    for i, (_, _, want) in enumerate(QUALITY):
        if all(c[k] == v for k, v in want.items()):
            return i
    return None


def set_quality(c, i):
    c.update(QUALITY[i][2])
    fix_llm(c)


def fix_llm(c):
    if c["llm"] == "custom":
        c["llm_backend"] = "custom"
    elif not c["llm"]:
        c["llm_backend"] = "off"
    elif c["llm_backend"] not in ("ollama", "speaches"):
        c["llm_backend"] = "ollama"


def sound_dials():
    return [d for d in TUNING["sliders"] if d["group"] in SOUND_GROUPS]


def preset_of(c):
    for i, p in enumerate(TUNING["presets"]):
        if all(abs(c["dials"][d["key"]] - p["values"].get(d["key"], d["default"])) < 1e-6 for d in sound_dials()):
            return i
    return None


def set_preset(c, i):
    for d in sound_dials():
        c["dials"][d["key"]] = TUNING["presets"][i]["values"].get(d["key"], d["default"])


def dial_text(d, v):
    if v == 0 and d.get("zero"):
        return d["zero"]
    if d["unit"] == "%":
        return f"{v * 100:.0f}%"
    text = f"{v:.2f}".rstrip("0").rstrip(".") if d["step"] < 1 else f"{v:g}"
    return {"": text, "x": text + "x"}.get(d["unit"], f"{text} {d['unit']}")


# --------------------------------------------------------------------------- what that means

def plan(c, hw):
    """Which parts to install, how much more disk they take, how long an episode takes, and anything worth a warning."""
    gpu = bool(hw["gpu"]) and not c["cpu"]
    extras = set(c["extras"])
    parts = {
        "main": True,
        "voice": c["engine"] == "chatterbox" or c["cast"] or "chatterbox" in extras,
        "speaches": (c["engine"] == "speaches" or c["transcribe"] == "speaches" or "speaches" in extras
                     or c["llm_backend"] == "speaches") and not c["speaches_url"],
        "ollama": c["llm_backend"] in ("ollama", "speaches") and not (c["llm_backend"] == "speaches" and c["speaches_url"]),
        "dotnet": True,
    }
    models = [c["whisper"], "kokoro"]
    if c["separate"]:
        models.append("demucs")
    if c["engine"] == "chatterbox" or "chatterbox" in extras:
        models.append("chatterbox")
    elif parts["voice"]:
        models.append("speaker detection")
    models += [e for e in ("piper", "xtts") if c["engine"] == e or e in extras]
    if parts["ollama"]:
        models.append(c["llm"])
    names = {"main": "Speech recognition and mixing", "voice": "Voice cloning and speaker detection", "speaches": "Speaches server",
             "ollama": "Ollama", "dotnet": "Build tools"}
    lines, need = [], 0.0
    for key, on in parts.items():
        if on:
            size = 0 if key in hw["installed"] else SIZES[key][0 if gpu else 1]
            lines.append((names[key], size))
            need += size
    for m in models:
        size = 0 if m in hw["installed"] else MODEL_SIZES.get(m, 5)
        lines.append(({"kokoro": "Kokoro voices", "demucs": "Voice remover (Demucs)", "chatterbox": "Chatterbox voices", "xtts": "XTTS voices",
                       "piper": "Piper voice", "speaker detection": "Speaker detection model"}.get(m)
                      or ("Whisper " + m if m == c["whisper"] else "Language model " + m), size))
        need += size

    # Rough minutes for a 24-minute episode. Guesses to compare settings by, not promises.
    if gpu:
        lo, hi = {"small": (1, 2), "medium": (2, 4)}.get(c["whisper"], (3, 6))
        big = hw["vram"] >= 11
        v = {"chatterbox": (10, 20) if big else (15, 30), "xtts": (8, 15)}.get(c["engine"], (1, 2))
        extra = ((1, 2) if c["separate"] else (0, 0), (2, 6) if c["llm"] else (0, 0))
    else:
        lo, hi = {"small": (10, 20), "medium": (30, 60)}.get(c["whisper"], (60, 150))
        v = {"chatterbox": (240, 600), "xtts": (90, 240)}.get(c["engine"], (4, 10))
        extra = ((8, 20) if c["separate"] else (0, 0), (30, 90) if c["llm"] and c["llm"] != "custom" else (0, 0))
    lo, hi = lo + v[0] + sum(e[0] for e in extra), hi + v[1] + sum(e[1] for e in extra)

    warn = []
    if need > hw["free"] - 2:
        warn.append(f"Not enough disk: this needs about {need:.0f} GB and {hw['root']} has {hw['free']:.0f} GB free.")
    if not gpu and c["engine"] in ("chatterbox", "xtts"):
        warn.append(f"{ENGINES[c['engine']][0]} without an NVIDIA GPU takes hours per episode. Kokoro is the practical choice.")
    if gpu and c["engine"] == "chatterbox" and hw["vram"] < 5.5:
        warn.append(f"Chatterbox wants about 6 GB of GPU memory; this card has {hw['vram']:.0f} GB.")
    model_gb = MODEL_SIZES.get(c["llm"], 0) if parts["ollama"] else 0
    if gpu and model_gb * 1.2 + 1 > hw["vram"]:
        warn.append(f"{c['llm']} doesn't fit in {hw['vram']:.0f} GB of GPU memory, so it will run partly on the CPU and be slow.")
    if c["engine"] in ("chatterbox", "xtts") and not c["separate"]:
        warn.append("Cloning works poorly while the Japanese voices still have music under them. Turn on 'Remove the Japanese voices'.")
    return {"parts": parts, "models": models, "lines": lines, "download": need, "minutes": (lo, hi), "warnings": warn, "gpu": gpu,
            "disk_ok": need <= hw["free"] - 2}


def duration_text(lo, hi):
    if hi >= 10:
        lo, hi = max(5, 5 * round(lo / 5)), 5 * round(hi / 5)
    return f"{lo}-{hi} min" if hi < 90 else f"{max(1, round(lo / 60))}-{round(hi / 60)} hours"


# --------------------------------------------------------------------------- command line

def options(argv):
    p = argparse.ArgumentParser(prog="install-ubuntu.sh", allow_abbrev=False, formatter_class=argparse.RawDescriptionHelpFormatter,
                                description="Installs or changes JellyDub on a Jellyfin server.\n"
                                            "With no options it opens a setup screen. Running it again is safe: it keeps your settings\n"
                                            "and only does what's missing.")
    g = p.add_argument_group("choices (each one is also on the setup screen)")
    g.add_argument("--quality", choices=[q[0].lower() for q in QUALITY], help="sets the engine and models in one go")
    g.add_argument("--engine", choices=list(ENGINES), help="voice engine")
    g.add_argument("--whisper-model", metavar="NAME", help="small, medium or large-v3")
    g.add_argument("--llm-model", metavar="NAME", help="language model for Ollama, e.g. qwen2.5:7b-instruct, or 'off'")
    g.add_argument("--with-ollama", action="store_true", help="install Ollama with the default language model")
    g.add_argument("--with-speaches", action="store_true", help="install the Speaches server and transcribe with it")
    g.add_argument("--speaches-port", type=int, metavar="N", help="its port (default 8010, this server only)")
    g.add_argument("--no-demucs", action="store_true", help="leave the Japanese voices under the dub")
    g.add_argument("--libraries", metavar="A,B", help="Jellyfin libraries to dub")
    g.add_argument("--cpu", action="store_true", help="don't use the GPU")
    g.add_argument("--gpu", action="store_true", help="use the GPU again after --cpu")
    g.add_argument("--with-piper", action="store_true", help="also install Piper")
    g.add_argument("--with-xtts", action="store_true", help="also install XTTS-v2 (non-commercial licence)")
    s = p.add_argument_group("sound")
    s.add_argument("--preset", choices=[x["id"] for x in TUNING["presets"]], help="starting point for the sliders")
    s.add_argument("--set", action="append", default=[], metavar="NAME=VALUE", help="one slider, e.g. --set Expressiveness=0.8 (repeatable)")
    s.add_argument("--list-sliders", action="store_true", help="show every slider name, range and default")
    r = p.add_argument_group("running")
    r.add_argument("-y", "--yes", action="store_true", help="no setup screen: keep current settings, plus the options given")
    r.add_argument("--sound-only", action="store_true", help="only change the sound sliders; install nothing")
    r.add_argument("--repair", action="store_true", help="reinstall every part, even if it's already there")
    r.add_argument("--skip-tests", action="store_true")
    r.add_argument("--skip-plugin", action="store_true", help="only install the Python side")
    r.add_argument("--no-restart", action="store_true", help="don't restart Jellyfin at the end")
    r.add_argument("--install-nvidia-driver", action="store_true", help="install the NVIDIA driver if a GPU has none")
    # Options from before 2.2 that old instructions still use.
    for old in ("--with-demucs", "--no-chatterbox", "--apply-recommended", "--all"):
        p.add_argument(old, action="store_true", help=argparse.SUPPRESS)
    a = p.parse_args(argv)
    if a.list_sliders:
        for d in TUNING["sliders"]:
            print(f"{d['key']:<24}{d['min']:g} to {d['max']:g}, default {d['default']:g}   {d['label']}")
        raise SystemExit(0)
    a.dials = {}
    for item in a.set:
        key, eq, val = item.partition("=")
        d = next((d for k, d in DIALS.items() if k.lower() == key.strip().lower()), None)
        if not d or not eq:
            p.error(f"--set {item}: unknown slider. --list-sliders shows them all")
        try:
            v = float(val)
        except ValueError:
            p.error(f"--set {item}: {val!r} isn't a number")
        if not d["min"] <= v <= d["max"]:
            p.error(f"--set {item}: must be between {d['min']:g} and {d['max']:g}")
        a.dials[d["key"]] = v
    if a.whisper_model and re.search("turbo|distil", a.whisper_model):
        p.error(f"{a.whisper_model} can't translate. Use large-v3, medium or small")
    if a.speaches_port is not None and not 1 <= a.speaches_port <= 65535:
        p.error("--speaches-port must be between 1 and 65535")
    return a


def apply_options(c, a, hw):
    c["cpu"] = a.cpu or (c["cpu"] and not a.gpu)
    if a.quality:
        set_quality(c, [q[0].lower() for q in QUALITY].index(a.quality))
    if a.apply_recommended:
        rec = QUALITY[recommended_quality(hw if not c["cpu"] else {**hw, "gpu": ""})][2]
        c.update({k: rec[k] for k in ("engine", "separate", "cast")})
    if a.engine:
        c["engine"] = a.engine
    if a.no_chatterbox and c["engine"] == "chatterbox":
        c["engine"] = "kokoro"
    if a.whisper_model:
        c["whisper"] = a.whisper_model
    if a.with_demucs:
        c["separate"] = True
    if a.no_demucs:
        c["separate"] = False
    if a.with_ollama and c["llm"] in ("", "custom"):
        c["llm"], c["subtitles"] = "qwen2.5:7b-instruct", True
    if a.llm_model:
        c["llm"] = "" if a.llm_model == "off" else a.llm_model
    fix_llm(c)
    if a.with_speaches:
        c["transcribe"], c["speaches_url"] = "speaches", ""
    if a.speaches_port:
        c["speaches_port"] = a.speaches_port
    if a.libraries is not None:
        c["libraries"] = "\n".join(x.strip() for x in a.libraries.split(",") if x.strip())
    for flag, name in ((a.with_piper or a.all, "piper"), (a.with_xtts or a.all, "xtts")):
        if flag and name not in c["extras"]:
            c["extras"].append(name)
    if a.preset:
        set_preset(c, [p["id"] for p in TUNING["presets"]].index(a.preset))
    c["dials"].update(a.dials)


# --------------------------------------------------------------------------- the setup screen

class Row:
    """One line on the screen. kind: head, slider, toggle, text, button, note, info (a note you can move to, so long lists scroll)."""

    def __init__(self, kind, label="", help="", value="", frac=None, move=None, press=None, reset=None, low="", high="", dim=False, warn=False):
        self.__dict__.update(kind=kind, label=label, help=help, value=value, frac=frac, move=move, press=press, reset=reset, low=low,
                             high=high, dim=dim, warn=warn)

    @property
    def active(self):
        return self.kind not in ("head", "note")

    @property
    def height(self):
        return 2 if self.kind in ("slider", "head") else 1


class Screen:
    PAGES = ["Install", "Sound", "Review"]

    def __init__(self, scr, c, hw, sound_only=False):
        self.scr, self.c, self.hw = scr, c, hw
        self.sound_only = sound_only
        self.pages = ["Sound"] if sound_only else self.PAGES
        self.page, self.sel, self.top, self.done = 0, 0, 0, None
        curses.curs_set(0)
        scr.keypad(True)
        self.accent = self.warn = curses.A_BOLD
        if curses.has_colors():
            curses.start_color()
            curses.use_default_colors()
            curses.init_pair(1, curses.COLOR_CYAN, -1)
            curses.init_pair(2, curses.COLOR_YELLOW, -1)
            self.accent, self.warn = curses.color_pair(1) | curses.A_BOLD, curses.color_pair(2) | curses.A_BOLD

    # ---- rows

    def steps(self, label, help, names, index, choose, low="", high="", value=None):
        """A slider over a short list."""
        n = len(names)

        def move(by):
            choose(max(0, min(n - 1, (0 if index is None else index) + by)))
        return Row("slider", label, help, value if value is not None else names[index], None if index is None else index / (n - 1), move,
                   low=low, high=high)

    def toggle(self, key, label, help):
        c = self.c

        def flip(*_):
            c[key] = not c[key]
        return Row("toggle", label, help, "on" if c[key] else "off", move=flip, press=flip)

    def dial(self, d):
        c, v = self.c, self.c["dials"][d["key"]]
        why = ""
        if d.get("engines") and c["engine"] not in d["engines"]:
            why = "Not used with " + ENGINES.get(c["engine"], (c["engine"],))[0] + ". "
        elif d["group"] == "script" and not c["llm"]:
            why = "Not used until you turn on the language model. "

        def move(by):
            n = round((c["dials"][d["key"]] - d["min"]) / d["step"]) + by
            c["dials"][d["key"]] = round(max(d["min"], min(d["max"], d["min"] + n * d["step"])), 4)

        def reset():
            c["dials"][d["key"]] = d["default"]
        return Row("slider", d["label"], why + d["help"], dial_text(d, v), (v - d["min"]) / (d["max"] - d["min"]), move, reset=reset,
                   low=d["low"], high=d["high"], dim=bool(why))

    def rows(self):
        c, page = self.c, self.pages[self.page]
        if page == "Sound":
            i = preset_of(c)
            names = [p["label"] for p in TUNING["presets"]]
            r = [self.steps("Preset", TUNING["presets"][i]["help"] if i is not None else "Your own mix. Move this to start over from a preset.",
                            names, i, lambda n: set_preset(c, n), value=names[i] if i is not None else "Custom")]
            for g in TUNING["groups"]:
                if g["sound"] or g["id"] == "cast":
                    r.append(Row("head", g["title"]))
                    r += [self.dial(d) for d in TUNING["sliders"] if d["group"] == g["id"]]
            r.append(Row("button", "Save these" if self.sound_only else "Next: review", press=self.next))
            return r
        if page == "Review":
            p = plan(c, self.hw)
            r = [Row("note", w, warn=True) for w in p["warnings"]]
            r.append(Row("note", DISCLAIMER))
            r.append(Row("note", DISCLAIMER_URL))
            r.append(Row("button", "Install", press=self.finish if p["disk_ok"] else None,
                         help="Starts now. The first run can take a while; keep this terminal open." if p["disk_ok"]
                         else "Free up disk space or lower the quality first."))
            r.append(Row("head", "What will be there afterwards"))
            r += [Row("info", f"{name}: {'already here' if not gb else f'about {gb:g} GB' if gb >= 0.5 else 'small download'}") for name, gb in p["lines"]]
            r.append(Row("head", "Good to know"))
            r.append(Row("info", "Your video files are never changed. Dubs are saved next to them."))
            r.append(Row("info", "Jellyfin restarts at the end, which stops anything playing."))
            return r

        q = quality_of(c)
        names = [x[0] for x in QUALITY]
        engines = list(ENGINES)
        whisper = list(WHISPER) + ([] if c["whisper"] in WHISPER else [c["whisper"]])
        llms = list(LLMS) + ([] if c["llm"] in LLMS else [c["llm"]])

        def pick(key, values):
            def go(i):
                c[key] = values[i]
                if key == "llm":
                    fix_llm(c)
            return go

        def speaches(*_):
            c["transcribe"] = "local" if c["transcribe"] == "speaches" else "speaches"
        engine_i = engines.index(c["engine"]) if c["engine"] in engines else None

        def gpu(*_):
            c["cpu"] = not c["cpu"]
        return [
            self.steps("Quality", QUALITY[q][1] if q is not None else "Your own mix. Move this to start over from a level.", names, q,
                       lambda i: set_quality(c, i), "Faster", "Better", names[q] if q is not None else "Custom"),
            Row("head", "Fine-tune it"),
            self.steps("Voice engine", ENGINES.get(c["engine"], ("", ""))[1], [e[0] for e in ENGINES.values()], engine_i, pick("engine", engines)),
            self.steps("Translation model (Whisper)", WHISPER.get(c["whisper"], ""), whisper, whisper.index(c["whisper"]), pick("whisper", whisper), "Faster", "Better"),
            self.steps("Language model (Ollama)", "Rewrites lines as natural speech and picks which words to stress. Bigger writes better and runs slower.",
                       [LLMS.get(x, "Your own server" if x == "custom" else x) for x in llms], llms.index(c["llm"]), pick("llm", llms), "Off", "Larger"),
            self.toggle("separate", "Remove the Japanese voices", "Keeps the music and effects. Voice cloning needs this to sound right."),
            self.toggle("cast", "Tell characters apart", "Each character keeps one voice through the episode."),
            self.toggle("subtitles", "Use English subtitles when there are some", "Usually a better script than machine translation, and faster."),
            Row("toggle", "Transcribe with a Speaches server", "For people who want an OpenAI-compatible speech server. Most don't need it.",
                "on" if c["transcribe"] == "speaches" else "off", move=speaches, press=speaches),
            Row("text", "Libraries to dub", "Library names as shown in Jellyfin, separated by commas."
                + (" Found: " + ", ".join(self.hw["libraries"]) + "." if self.hw["libraries"] else ""),
                ", ".join(x for x in re.split(r"[\n,]+", c["libraries"]) if x.strip()) or "(anything tagged Anime)", press=self.edit_libraries),
            *([Row("toggle", "Use the NVIDIA GPU", "Turn off to keep the GPU free. Dubbing gets much slower.", "off" if c["cpu"] else "on",
                   move=gpu, press=gpu)] if self.hw["gpu"] else []),
            Row("button", "Next: sound", press=self.next),
        ]

    # ---- actions

    def next(self):
        if self.page + 1 < len(self.pages):
            self.go(self.page + 1)
        else:
            self.finish()

    def go(self, page):
        self.page, self.sel, self.top = page % len(self.pages), 0, 0

    def finish(self):
        self.done = True

    def edit_libraries(self):
        h, w = self.scr.getmaxyx()
        text = ", ".join(x.strip() for x in re.split(r"[\n,]+", self.c["libraries"]) if x.strip())
        curses.curs_set(1)
        while True:
            for y in range(h - 5, h - 1):
                self.put(y, 0, "", 0, fill=True)
            self.put(h - 5, 1, "Libraries, separated by commas:", self.accent)
            room = w - 4
            self.put(h - 4, 1, "> " + text[-room:], 0)
            self.put(h - 2, 1, "Enter keep   Esc cancel", curses.A_DIM)
            self.scr.move(h - 4, min(w - 1, 3 + len(text[-room:])))
            k = self.scr.get_wch()
            if k in ("\n", "\r", curses.KEY_ENTER):
                self.c["libraries"] = "\n".join(x.strip() for x in text.split(",") if x.strip())
                break
            if k == "\x1b":
                break
            if k in (curses.KEY_BACKSPACE, "\x7f", "\b"):
                text = text[:-1]
            elif isinstance(k, str) and k.isprintable():
                text += k
        curses.curs_set(0)

    # ---- drawing

    def put(self, y, x, text, attr=0, fill=False):
        h, w = self.scr.getmaxyx()
        if 0 <= y < h and x < w:
            if fill:
                self.scr.move(y, 0)
                self.scr.clrtoeol()
            try:
                self.scr.addnstr(y, x, text, w - x - (1 if y == h - 1 else 0), attr)
            except curses.error:
                pass

    def draw(self, rows):
        scr = self.scr
        scr.erase()
        h, w = scr.getmaxyx()
        if h < 14 or w < 38:
            self.put(0, 0, "Make this window a bit bigger")
            self.put(1, 0, "(at least 38 x 14), or press q.")
            scr.refresh()
            return
        x = 1
        self.put(0, x, "JellyDub", self.accent)
        x += 10
        for i, name in enumerate(self.pages):
            t = f" {name} "
            self.put(0, x, t, curses.A_REVERSE | curses.A_BOLD if i == self.page else curses.A_DIM)
            x += len(t) + 1
        gpu = f"{self.hw['gpu']}, {self.hw['vram']:.0f} GB" if self.hw["gpu"] and not self.c["cpu"] else "No NVIDIA GPU, using the CPU"
        self.put(1, 1, gpu, curses.A_DIM)

        foot = 5
        room = h - 3 - foot
        # Keep the selection on screen, with its section title when there is one just above.
        ys, y = [], 0
        for r in rows:
            r.lines = textwrap.wrap(r.label, w - 4) or [""] if r.kind in ("note", "info") else None
            ys.append(y)
            y += len(r.lines) if r.lines else r.height
        total = y
        first = self.sel - 1 if self.sel and rows[self.sel - 1].kind == "head" else self.sel
        if not any(r.active for r in rows[:self.sel]):
            first = 0
        self.top = min(self.top, ys[first])
        self.top = max(self.top, ys[self.sel] + len(rows[self.sel].lines or [0] * rows[self.sel].height) - room)
        self.top = max(0, min(self.top, total - room))
        for i, r in enumerate(rows):
            y = 3 + ys[i] - self.top
            here = lambda dy, *a: 3 <= y + dy < 3 + room and self.put(y + dy, *a)
            on = i == self.sel
            if r.kind == "head":
                here(1, 1, r.label, curses.A_BOLD | curses.A_UNDERLINE)
            elif r.lines:
                for k, t in enumerate(r.lines):
                    here(k, 1, (">" if on and not k else " ") + " " + t, self.warn if r.warn else self.accent if on else 0)
            elif r.kind == "button":
                here(0, 1, ("> " if on else "  ") + f"[ {r.label} ]", curses.A_REVERSE | curses.A_BOLD if on else curses.A_BOLD if r.press else curses.A_DIM)
            else:
                attr = self.accent if on else curses.A_DIM if r.dim else 0
                value = {"on": "[x]", "off": "[ ]"}.get(r.value, r.value) if r.kind == "toggle" else r.value
                value = value[:w // 2]
                here(0, 1, ("> " if on else "  ") + r.label[:w - len(value) - 6], attr)
                here(0, w - len(value) - 1, value, attr | curses.A_BOLD)
                if r.kind == "slider":
                    wide = w >= 74 and (r.low or r.high)
                    lo, hi = (r.low[:18], r.high[:18]) if wide else ("", "")
                    x0 = 3 + (19 if wide else 0)
                    n = w - 2 - x0 - (19 if wide else 0)
                    if wide:
                        here(1, 3 + 18 - len(lo), lo, curses.A_DIM)
                        here(1, x0 + n + 1, hi, curses.A_DIM)
                    here(1, x0, "─" * n, curses.A_DIM)
                    if r.frac is not None:
                        pos = round(r.frac * (n - 1))
                        here(1, x0, "━" * pos, attr)
                        here(1, x0 + pos, "●", attr | curses.A_BOLD)
        if self.top + room < total:
            self.put(3 + room - 1, w - 2, "↓", self.accent)
        if self.top > 0:
            self.put(3, w - 2, "↑", self.accent)

        y = h - foot
        self.put(y, 0, "─" * w, curses.A_DIM)
        for k, t in enumerate(textwrap.wrap(rows[self.sel].help, w - 2)[:2]):
            self.put(y + 1 + k, 1, t)
        if not self.sound_only:
            p = plan(self.c, self.hw)
            dl = f"Needs about {p['download']:.0f} GB of disk" if p["download"] >= 0.5 else "Everything it needs is here"
            text = f"{dl}. A 24 min episode: roughly {duration_text(*p['minutes'])}."
            if len(text) > w - 2:
                text = f"~{p['download']:.0f} GB disk, ~{duration_text(*p['minutes'])} an episode"
            self.put(y + 3, 1, ("! " if p["warnings"] else "") + text, self.warn if p["warnings"] else curses.A_BOLD)
        keys = "↑↓ move  ←→ change  Tab page  r reset  q quit" if w >= 48 else "↑↓ ←→  Tab page  q quit"
        self.put(h - 1, 1, keys, curses.A_DIM)
        scr.refresh()

    # ---- the loop

    def run(self):
        while self.done is None:
            rows = self.rows()
            live = [i for i, r in enumerate(rows) if r.active]
            if self.sel not in live:
                self.sel = next((i for i in live if i >= self.sel), live[-1])
            self.draw(rows)
            try:
                k = self.scr.get_wch()
            except KeyboardInterrupt:
                return False
            except curses.error:
                continue
            row, at = rows[self.sel], live.index(self.sel)
            if k in (curses.KEY_UP, "k"):
                self.sel = live[max(0, at - 1)]
            elif k in (curses.KEY_DOWN, "j"):
                self.sel = live[min(len(live) - 1, at + 1)]
            elif k == curses.KEY_NPAGE:
                self.sel = live[min(len(live) - 1, at + 4)]
            elif k == curses.KEY_PPAGE:
                self.sel = live[max(0, at - 4)]
            elif k in (curses.KEY_LEFT, curses.KEY_RIGHT, "h", "l", "-", "+", "="):
                if row.move:
                    row.move(-1 if k in (curses.KEY_LEFT, "h", "-") else 1)
            elif k in ("\n", "\r", " ", curses.KEY_ENTER):
                if row.press:
                    row.press()
                elif row.kind == "slider" and k != " ":
                    self.sel = live[min(len(live) - 1, at + 1)]
            elif k == "\t":
                self.go(self.page + 1)
            elif k == curses.KEY_BTAB:
                self.go(self.page - 1)
            elif k == "r" and row.reset:
                row.reset()
            elif k in ("q", "Q", "\x1b"):
                return False
        return True


def ask(c, hw, sound_only):
    os.environ.setdefault("ESCDELAY", "25")
    return curses.wrapper(lambda scr: Screen(scr, c, hw, sound_only).run())


# --------------------------------------------------------------------------- results

def shell_vars(c, hw):
    p = plan(c, hw)
    v = {
        "USE_GPU": int(p["gpu"]), "GPU_CC": hw["cuda_arch"], "WHISPER_MODEL": c["whisper"], "ENGINE": c["engine"],
        "WITH_DEMUCS": int(c["separate"]), "WITH_VOICE_ENV": int(p["parts"]["voice"]), "WITH_CHATTERBOX": int("chatterbox" in p["models"]),
        "WITH_PIPER": int("piper" in p["models"]), "WITH_XTTS": int("xtts" in p["models"]), "WITH_SPEACHES": int(p["parts"]["speaches"]),
        "SPEACHES_PORT": c["speaches_port"], "WITH_OLLAMA": int(p["parts"]["ollama"]), "LLM_MODEL": c["llm"] if p["parts"]["ollama"] else "",
        "DOWNLOAD_GB": round(p["download"]), "DISK_OK": int(p["disk_ok"]),
    }
    v.update(c["run"])
    return "\n".join(f"{k}={shlex.quote(str(x))}" for k, x in v.items())


def fmt(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    return f"{v:.4f}".rstrip("0").rstrip(".") if isinstance(v, float) else str(v)


def settings(c, hw, old):
    """The plugin settings these choices stand for. Anything not listed is left as it is."""
    dials = {}
    for k, v in c["dials"].items():
        d = DIALS[k]
        dials[k] = float(v)
        if d.get("offSwitch"):
            dials[d["offSwitch"]] = v > d["min"]
    if c["run"].get("SOUND_ONLY"):
        return dials
    p = plan(c, hw)
    root = hw["root"]
    s = {"PythonPath": f"{root}/venv/bin/python", "VoicePythonPath": f"{root}/venv-voice/bin/python", "WhisperModel": c["whisper"],
         "Device": "cuda" if p["gpu"] else "cpu", "TtsEngine": c["engine"], "SeparateVocals": c["separate"], "CastVoices": c["cast"],
         "TranscribeWith": c["transcribe"], "Libraries": c["libraries"], "LlmBackend": c["llm_backend"]}
    if old.get("Device") == "auto" and not c["cpu"]:
        s["Device"] = "auto"
    # "Subtitles only" is a choice made in Jellyfin; the on/off here doesn't undo it.
    s["ScriptFrom"] = (c["script_from"] if c["script_from"] in ("auto", "subtitles") else "auto") if c["subtitles"] else "whisper"
    if c["llm_backend"] in ("ollama", "speaches"):
        s["LlmModel"] = c["llm"]
    if p["parts"]["speaches"]:
        s.update(SpeachesUrl=f"http://127.0.0.1:{c['speaches_port']}", SpeachesSttModel=f"Systran/faster-whisper-{c['whisper']}",
                 SpeachesTtsModel=old.get("SpeachesTtsModel") or "speaches-ai/Kokoro-82M-v1.0-ONNX")
    voice = old.get("Voice", "")
    if c["engine"] == "piper" and not voice.endswith(".onnx"):
        s["Voice"] = f"{root}/voices/en_US-lessac-medium.onnx"
    elif c["engine"] in ("kokoro", "speaches") and (not voice or voice.endswith(".onnx")):
        s["Voice"] = "af_heart"
    s.update(dials)
    return s


def write_settings(path, values):
    """Changes only these settings in the plugin's XML file, creating it if needed. Returns what changed."""
    ET.register_namespace("xsi", "http://www.w3.org/2001/XMLSchema-instance")
    ET.register_namespace("xsd", "http://www.w3.org/2001/XMLSchema")
    root = ET.parse(path).getroot() if os.path.exists(path) else ET.Element("PluginConfiguration")
    changed = []
    for key, val in values.items():
        text, e = fmt(val), root.find(key)
        if e is None:
            e = ET.SubElement(root, key)
        elif (e.text or "") == text or (isinstance(val, float) and same_number(e.text, val)):
            continue
        e.text = text
        changed.append(key)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if changed:
        tmp = path + ".new"
        ET.ElementTree(root).write(tmp, encoding="utf-8", xml_declaration=True)
        if os.path.exists(path):
            shutil.copymode(path, tmp)                              # it can hold API keys
        os.replace(tmp, path)
    return changed


def same_number(text, val):
    try:
        return abs(float(text) - val) < 1e-9
    except (TypeError, ValueError):
        return False


# --------------------------------------------------------------------------- main

def main(argv):
    cmd, rest = argv[0], argv[1:]
    if cmd == "choose":                             # choose ANSWERS DATA_DIR CONFIG [options...]
        answers, data_dir, config = rest[:3]
        a = options(rest[3:])
        hw = detect(data_dir)
        old = read_config(config)
        try:
            with open(os.path.join(ROOT, "setup.json"), encoding="utf-8") as f:
                last = json.load(f)
        except (OSError, ValueError):
            last = None
        c = initial_choices(hw, old, last)
        apply_options(c, a, hw)
        c["run"] = {"SOUND_ONLY": int(a.sound_only), "REPAIR": int(a.repair), "SKIP_TESTS": int(a.skip_tests),
                    "SKIP_PLUGIN": int(a.skip_plugin), "NO_RESTART": int(a.no_restart)}
        if a.sound_only and not old:
            sys.exit("JellyDub isn't set up yet. Run the installer without --sound-only first.")
        if not a.yes and sys.stdin.isatty() and sys.stdout.isatty():
            if not ask(c, hw, a.sound_only):
                print("Nothing was changed.")
                return 3
        elif not a.sound_only:
            p = plan(c, hw)
            for w in p["warnings"]:
                print("  ! " + w)
        with open(answers, "w", encoding="utf-8") as f:
            json.dump({"choices": c, "hw": hw}, f, indent=1)
        return 0
    with open(rest[0], encoding="utf-8") as f:
        saved = json.load(f)
    if cmd == "shell":                              # shell ANSWERS
        print(shell_vars(saved["choices"], saved["hw"]))
    elif cmd == "apply":                            # apply ANSWERS CONFIG
        changed = write_settings(rest[1], settings(saved["choices"], saved["hw"], read_config(rest[1])))
        print("Settings changed: " + (", ".join(changed) if changed else "none"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
