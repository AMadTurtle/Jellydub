#!/usr/bin/env python3
"""
JellyDub worker: makes an AI English dub track for a video file.

Pipeline
  1. ffmpeg     pull the original (preferably Japanese) audio track
  2. Whisper    faster-whisper with task="translate": Japanese speech -> timed English lines
  3. (optional) Demucs splits vocals from music/effects, so the dub replaces voices cleanly
  4. Cast       group lines by who is speaking (speaker embeddings + clustering), build a clean
                ~10 s reference of each character, give each character one consistent voice
  5. Emotion    measure how hard each original line was delivered and carry that across:
                Chatterbox "exaggeration", punctuation, and loudness that follows the actor
  6. TTS        Chatterbox (clones + emotion) / Kokoro / Piper / XTTS-v2
  7. Time-fit   speed up lines that run long so they stay in sync with the picture
  8. Mix        dub over the background (or over the ducked original), write a sidecar .mka

The output sidecar is picked up by Jellyfin as an external audio track. The video file is
never modified.

Progress is reported on stdout as lines the Jellyfin plugin parses:
  JELLYDUB_STAGE <name>
  JELLYDUB_PROGRESS <0-100>
"""
from __future__ import annotations

__version__ = "2.2"   # keep in step with AssemblyVersion in the .csproj

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import wave
from dataclasses import dataclass, asdict, field
from typing import List, Optional

import numpy as np

SR = 48000  # mixing sample rate

# The plugin passes Jellyfin's own ffmpeg (jellyfin-ffmpeg is usually not on PATH).
FFMPEG = os.environ.get("JELLYDUB_FFMPEG") or "ffmpeg"
FFPROBE = os.environ.get("JELLYDUB_FFPROBE") or "ffprobe"

# Progress budget per stage (sums to 100)
STAGE_WEIGHTS = {"extract": 3, "separate": 15, "subtitles": 2, "transcribe": 27, "rewrite": 10, "cast": 5, "direct": 6, "tts": 40, "mix": 10}

DEFAULT_VOICE_PYTHON = "/opt/jellydub/venv-voice/bin/python"


# --------------------------------------------------------------------------- utilities

def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


class Progress:
    def __init__(self, enabled_stages):
        self.stages = [s for s in STAGE_WEIGHTS if s in enabled_stages]
        total = sum(STAGE_WEIGHTS[s] for s in self.stages)
        self.scale = 100.0 / total
        self.done = 0.0
        self.current = None
        self.last_print = -1

    def stage(self, name):
        if self.current:
            self.done += STAGE_WEIGHTS[self.current]
        self.current = name
        print(f"JELLYDUB_STAGE {name}", flush=True)
        self.update(0.0)

    def update(self, frac):
        frac = min(max(frac, 0.0), 1.0)
        pct = int((self.done + STAGE_WEIGHTS[self.current] * frac) * self.scale)
        if pct != self.last_print:
            self.last_print = pct
            print(f"JELLYDUB_PROGRESS {pct}", flush=True)

    def finish(self):
        print("JELLYDUB_PROGRESS 100", flush=True)


def no_tty(cmd, kw):
    """Never let a child read the terminal. ffmpeg watches stdin for a 'q' keypress; run in the
    background (under `timeout`, a job control shell, sudo's pty) that read gets it stopped by
    SIGTTIN and it waits forever."""
    cmd = list(cmd)
    if cmd and os.path.basename(str(cmd[0])).startswith("ffmpeg") and "-nostdin" not in cmd:
        cmd.insert(1, "-nostdin")
    if "input" not in kw and "stdin" not in kw:
        kw["stdin"] = subprocess.DEVNULL
    return cmd, kw


def run(cmd, **kw):
    cmd, kw = no_tty(cmd, kw)
    log("+ " + " ".join(str(c) for c in cmd))
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kw)
    if res.returncode != 0:
        err = res.stderr.decode(errors="replace") if isinstance(res.stderr, bytes) else res.stderr
        raise RuntimeError(f"command failed ({res.returncode}): {cmd[0]}\n{err[-3000:]}")
    return res


def ffprobe_json(path):
    res = run([FFPROBE, "-v", "error", "-print_format", "json",
               "-show_streams", "-show_format", path])
    return json.loads(res.stdout)


def media_duration(path) -> float:
    info = ffprobe_json(path)
    return float(info["format"]["duration"])


def pick_audio_stream(path, preferred_langs):
    """Return the audio-relative index (for -map 0:a:N) of the best source track."""
    info = ffprobe_json(path)
    audio = [s for s in info["streams"] if s.get("codec_type") == "audio"]
    if not audio:
        raise RuntimeError("no audio stream in input")
    for lang in preferred_langs:
        for i, s in enumerate(audio):
            if (s.get("tags", {}).get("language") or "").lower() == lang:
                return i, lang
    return 0, (audio[0].get("tags", {}).get("language") or "und")


def decode_mono(path, speed=1.0) -> np.ndarray:
    """Decode any audio file to float32 mono at SR, optionally time-stretched."""
    af = []
    s = speed
    while s > 2.0:          # chain atempo for safety on any ffmpeg build
        af.append("atempo=2.0")
        s /= 2.0
    if abs(s - 1.0) > 1e-3:
        af.append(f"atempo={s:.5f}")
    cmd = [FFMPEG, "-v", "error", "-i", path]
    if af:
        cmd += ["-af", ",".join(af)]
    cmd += ["-ac", "1", "-ar", str(SR), "-f", "f32le", "-"]
    cmd, kw = no_tty(cmd, {})
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kw)
    if res.returncode != 0:
        raise RuntimeError(res.stderr.decode(errors="replace"))
    return np.frombuffer(res.stdout, dtype=np.float32).copy()


def read_wav_mono(path) -> np.ndarray:
    """Read a 16-bit PCM WAV (as written by our own ffmpeg calls) to float32 mono.
    Used to hand Whisper raw samples so faster-whisper never decodes files itself via PyAV,
    whose open() arguments change between releases."""
    with wave.open(path, "rb") as w:
        if w.getsampwidth() != 2:
            raise RuntimeError(f"{path}: expected 16-bit PCM")
        ch = w.getnchannels()
        pcm = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
    if ch > 1:
        pcm = pcm.reshape(-1, ch).mean(axis=1)
    return pcm


def write_wav(path, samples: np.ndarray, sr=SR):
    pcm = (np.clip(samples, -1.0, 1.0) * 32767.0).astype("<i2")
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm.tobytes())


# --------------------------------------------------------------------------- data

@dataclass
class Segment:
    start: float
    end: float
    text: str
    speaker: str = ""   # filled by casting; can be hand-edited in a --dump-segments file
    style: str = ""     # how it's acted: normal, shout, whisper, question, ... (model's call; hand-editable)
    stress: List[str] = field(default_factory=list)          # words to lean on
    pause_after: Optional[List[int]] = None                  # word numbers (from 0) to pause after; None = decide automatically


def load_segments(path):
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    return [Segment(float(d["start"]), float(d["end"]), str(d["text"]).strip(),
                    str(d.get("speaker") or ""), str(d.get("style") or ""),
                    [str(w) for w in (d.get("stress") or [])],
                    [int(b) for b in d["pause_after"]] if d.get("pause_after") is not None else None) for d in data]


def clean_segments(segs):
    out = []
    for s in segs:
        t = " ".join(s.text.split())
        # Whisper hallucination / filler on music and silence
        if not t or all(c in ".…♪♫-~!? " for c in t):
            continue
        if t.lower().strip(" .!") in {"thank you for watching", "thanks for watching",
                                       "please subscribe", "subtitles by the amara.org community"}:
            continue
        if s.end <= s.start:
            continue
        out.append(Segment(s.start, s.end, t, s.speaker, s.style, list(s.stress), s.pause_after))
    out.sort(key=lambda s: s.start)
    return out


def srt_time(t):
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02}:{m:02}:{s:02},{ms:03}"


def write_srt(path, segs):
    with open(path, "w", encoding="utf-8") as f:
        for i, s in enumerate(segs, 1):
            f.write(f"{i}\n{srt_time(s.start)} --> {srt_time(s.end)}\n{s.text}\n\n")


# --------------------------------------------------------------------------- ASR

def preload_cuda_libs():
    """Load the pip-installed CUDA libraries (nvidia-cublas-cu12, nvidia-cudnn-cu12) so
    ctranslate2 finds them without LD_LIBRARY_PATH being set on the Jellyfin service."""
    import ctypes
    import glob
    import site
    roots = site.getsitepackages() + [site.getusersitepackages()]
    # Two passes: some cuDNN sub-libraries need others loaded first.
    for pattern in 2 * ("nvidia/cublas/lib/libcublasLt.so*", "nvidia/cublas/lib/libcublas.so*",
                    "nvidia/cudnn/lib/libcudnn*.so*"):
        for root in roots:
            for lib in sorted(glob.glob(os.path.join(root, pattern))):
                try:
                    ctypes.CDLL(lib, mode=ctypes.RTLD_GLOBAL)
                except OSError:
                    pass


def transcribe(asr_wav, args, progress, duration):
    if args.device != "cpu":
        preload_cuda_libs()
    from faster_whisper import WhisperModel

    device = args.device
    if device == "auto":
        try:
            import ctranslate2
            device = "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
        except Exception:
            device = "cpu"
    compute = args.compute_type
    if compute == "auto":
        compute = "float16" if device == "cuda" else "int8"
    log(f"Whisper model={args.whisper_model} device={device} compute={compute}")

    model = WhisperModel(args.whisper_model, device=device, compute_type=compute,
                         download_root=args.model_dir or None)
    audio = read_wav_mono(asr_wav)   # 16 kHz mono float32, decoded by ffmpeg, not PyAV
    segments, info = model.transcribe(
        audio,
        language=args.source_lang or None,
        task="translate",                 # speech in any language -> English text
        beam_size=5,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 400},
        condition_on_previous_text=False,  # reduces runaway repetition on anime OPs/EDs
    )
    out = []
    for seg in segments:
        out.append(Segment(seg.start, seg.end, seg.text))
        progress.update(seg.end / max(duration, 1.0))
    log(f"Detected language: {info.language} ({info.language_probability:.2f}); {len(out)} lines")
    return out


# --------------------------------------------------------------------------- Speaches

class Speaches:
    """Minimal client for a Speaches server (OpenAI-compatible audio API). Standard library only."""

    def __init__(self, args):
        if not args.speaches_url:
            raise RuntimeError("Speaches is selected but no server address is set (JellyDub settings → Speaches server)")
        self.base = args.speaches_url.rstrip("/")
        self.key = args.speaches_api_key or os.environ.get("JELLYDUB_SPEACHES_API_KEY", "")

    def _request(self, path, body, content_type, timeout):
        import urllib.error
        import urllib.request
        req = urllib.request.Request(self.base + path, data=body, method="POST")
        req.add_header("Content-Type", content_type)
        if self.key:
            req.add_header("Authorization", f"Bearer {self.key}")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as res:
                return res.read()
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")[:500]
            raise RuntimeError(f"Speaches {path} answered {e.code}: {detail}") from None
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            raise RuntimeError(f"can't reach Speaches at {self.base}: {getattr(e, 'reason', e)}") from None

    def post_json(self, path, obj, timeout=300):
        return self._request(path, json.dumps(obj).encode(), "application/json", timeout)

    def post_file(self, path, fields, file_path, timeout):
        boundary = "jellydub" + os.urandom(8).hex()
        parts = []
        for k, v in fields.items():
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
        with open(file_path, "rb") as f:
            data = f.read()
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="audio.wav"\r\n'
                     f'Content-Type: audio/wav\r\n\r\n'.encode() + data + b"\r\n")
        parts.append(f"--{boundary}--\r\n".encode())
        return self._request(path, b"".join(parts), f"multipart/form-data; boundary={boundary}", timeout)


def transcribe_speaches(asr_wav, args, progress, duration):
    """Whisper translation on a Speaches server. Speaches' /v1/audio/translations detects the
    language itself (the OpenAI API has no language field there)."""
    client = Speaches(args)
    log(f"Transcribing with Speaches ({args.speaches_stt_model}) at {client.base}")
    progress.update(0.05)
    raw = client.post_file("/v1/audio/translations",
                           {"model": args.speaches_stt_model, "response_format": "verbose_json", "temperature": "0"},
                           asr_wav, timeout=max(900, duration * 3))
    try:
        res = json.loads(raw)
    except ValueError:
        raise RuntimeError(f"Speaches returned something that isn't JSON: {raw[:200]!r}") from None
    out = [Segment(float(x["start"]), float(x["end"]), x.get("text", ""))
           for x in res.get("segments") or [] if x.get("text", "").strip()]
    if not out and res.get("text", "").strip():
        out = [Segment(0.0, duration, res["text"])]
    progress.update(1.0)
    log(f"Detected language: {res.get('language', '?')}; {len(out)} lines")
    return out


# --------------------------------------------------------------------------- subtitles as the script

_SIGN_STYLE = re.compile(r"sign|song|lyric|karaoke|\bop\b|\bed\b|opening|ending|credit|title|insert|note|romaji|kanji", re.I)
_TAGS = re.compile(r"\{[^}]*\}|<[^>]+>")


def _clean_cue_text(t: str, keep_honorifics: bool) -> str:
    t = t.replace("\\N", " ").replace("\\n", " ").replace("\\h", " ").replace("\n", " ")
    t = _TAGS.sub("", t)
    t = re.sub(r"\[[^\]]*\]|\([^)]*\)|（[^）]*）", " ", t)          # [door slams] (sighs): sound descriptions
    t = re.sub(r"^\s*[A-Z][A-Za-z .'-]{0,24}:\s+", "", t)           # "NARUTO: " speaker labels
    if not keep_honorifics:
        t = re.sub(r"(?<=\w)-(san|kun|chan|sama|senpai|sensei|dono|han|tan)\b", "", t, flags=re.I)
    t = " ".join(t.split())
    if not re.search(r"[A-Za-z0-9]", t) or "♪" in t or "♫" in t:
        return ""
    return t


def _ts(s: str) -> float:
    s = s.strip().replace(",", ".")
    parts = s.split(":")
    sec = 0.0
    for p in parts:
        sec = sec * 60 + float(p)
    return sec


def parse_srt_vtt(text: str):
    cues = []
    for block in re.split(r"\r?\n\r?\n+", text.replace("\ufeff", "")):
        lines = [l for l in block.splitlines() if l.strip()]
        for i, l in enumerate(lines):
            m = re.match(r"\s*([\d:.,]+)\s*-->\s*([\d:.,]+)", l)
            if m:
                try:
                    cues.append((_ts(m.group(1)), _ts(m.group(2)), " ".join(lines[i + 1:]), ""))
                except ValueError:
                    pass
                break
    return cues


def parse_ass(text: str):
    cues, fmt = [], None
    for line in text.replace("\ufeff", "").splitlines():
        if line.startswith("Format:") and fmt is None and "Text" in line and "Start" in line:
            fmt = [c.strip() for c in line[7:].split(",")]
        elif line.startswith("Dialogue:") and fmt:
            parts = line[9:].lstrip().split(",", len(fmt) - 1)
            if len(parts) < len(fmt):
                continue
            d = dict(zip(fmt, parts))
            raw = d.get("Text", "")
            style = (d.get("Style", "") + " " + d.get("Name", "")).strip()
            if _SIGN_STYLE.search(style) or re.search(r"\\(pos|move|org|clip|fad)\b|\\pos\(|\\move\(", raw) or "\\p1" in raw:
                continue                      # on-screen signs, karaoke, drawings
            try:
                cues.append((_ts(d["Start"]), _ts(d["End"]), raw, style))
            except (KeyError, ValueError):
                pass
    return cues


def cues_to_segments(cues, keep_honorifics=False):
    segs, seen = [], set()
    for st, en, raw, _style in sorted(cues, key=lambda c: c[0]):
        t = _clean_cue_text(raw, keep_honorifics)
        if not t or en - st < 0.3 or (round(st, 2), t) in seen:
            continue
        seen.add((round(st, 2), t))
        segs.append(Segment(st, en, t))
    return segs


def find_subtitle_segments(video, work, keep_honorifics=False, prefer=""):
    """Best English dialogue subtitles for this video: an explicit file, a sidecar next to it, or an
    embedded text track. Returns [] if there are none."""
    candidates = []                       # (score, label, cues)

    def consider(label, text, is_ass, bonus=0):
        cues = parse_ass(text) if is_ass else parse_srt_vtt(text)
        segs = cues_to_segments(cues, keep_honorifics)
        if len(segs) >= 10:
            candidates.append((len(segs) + bonus, label, segs))

    def read(p):
        with open(p, encoding="utf-8-sig", errors="replace") as f:
            return f.read()

    if prefer and os.path.isfile(prefer):
        consider(prefer, read(prefer), prefer.lower().endswith((".ass", ".ssa")), 10 ** 6)
    stem = os.path.splitext(os.path.basename(video))[0]
    folder = os.path.dirname(os.path.abspath(video))
    for name in sorted(os.listdir(folder)):
        low = name.lower()
        if not name.startswith(stem) or not low.endswith((".srt", ".ass", ".ssa", ".vtt")):
            continue
        tag = low[len(stem):]
        if "ai dub" in tag or "jellydub" in tag:            # our own output
            continue
        if re.search(r"\.(ja|jp|jpn|ko|kor|zh|chi|es|fr|de|pt|ru|it)\b", tag) and not re.search(r"\.(en|eng)\b|english", tag):
            continue
        consider(name, read(os.path.join(folder, name)), low.endswith((".ass", ".ssa")), 1000)

    try:
        info = ffprobe_json(video)
    except Exception:
        info = {"streams": []}
    subs = [s for s in info["streams"] if s.get("codec_type") == "subtitle"]
    for i, s in enumerate(subs):
        lang = (s.get("tags", {}).get("language") or "").lower()
        title = (s.get("tags", {}).get("title") or "").lower()
        codec = s.get("codec_name", "")
        if codec not in ("ass", "ssa", "subrip", "srt", "webvtt", "mov_text", "text"):
            continue                                        # image subtitles (PGS, VobSub) need OCR
        if lang not in ("eng", "en", "") or re.search(r"sign|song|commentary", title):
            continue
        is_ass = codec in ("ass", "ssa")
        out = os.path.join(work, f"sub{i}.{'ass' if is_ass else 'srt'}")
        try:
            run([FFMPEG, "-v", "error", "-y", "-i", video, "-map", f"0:s:{i}", "-c:s", "ass" if is_ass else "srt", out])
            consider(f"embedded track {i} ({title or lang or '?'})", read(out), is_ass,
                     0 if "sdh" in title or "hearing" in title or s.get("disposition", {}).get("hearing_impaired") else 500)
        except Exception as e:                              # a damaged track shouldn't stop the dub
            log(f"WARNING: couldn't read subtitle track {i}: {e}")
    if not candidates:
        return []
    candidates.sort(key=lambda c: c[0], reverse=True)
    log(f"Using subtitles: {candidates[0][1]} ({len(candidates[0][2])} lines)")
    return candidates[0][2]


# --------------------------------------------------------------------------- LLM adaptation

class Llm:
    """OpenAI-compatible chat client (Ollama, Speaches in front of Ollama, or any other). Standard library only."""

    def __init__(self, args):
        base = (args.llm_url or "").rstrip("/")
        if not base:
            raise RuntimeError("The script rewrite is on but no language-model address is set (JellyDub settings → Script)")
        if base.endswith("/chat/completions"):
            self.url = base
        elif base.endswith("/v1"):
            self.url = base + "/chat/completions"
        else:
            self.url = base + "/v1/chat/completions"
        self.model = args.llm_model
        self.key = args.llm_api_key or os.environ.get("JELLYDUB_LLM_API_KEY", "")
        if not self.model:
            raise RuntimeError("The script rewrite is on but no language model name is set (JellyDub settings → Script)")

    def chat(self, system, user, timeout=600, temperature=0.3):
        import urllib.error
        import urllib.request
        body = json.dumps({"model": self.model, "temperature": temperature, "stream": False,
                           "messages": [{"role": "system", "content": system},
                                        {"role": "user", "content": user}]}).encode()
        req = urllib.request.Request(self.url, data=body, method="POST")
        req.add_header("Content-Type", "application/json")
        if self.key:
            req.add_header("Authorization", f"Bearer {self.key}")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as res:
                data = json.loads(res.read())
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"language model at {self.url} answered {e.code}: {e.read().decode(errors='replace')[:400]}") from None
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            raise RuntimeError(f"can't reach the language model at {self.url}: {getattr(e, 'reason', e)}") from None
        try:
            return data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError):
            raise RuntimeError(f"unexpected answer from the language model: {str(data)[:300]}") from None


ADAPT_SYSTEM = (
    "You adapt subtitle lines into English dub dialogue for anime. Each line will be spoken aloud by a voice actor "
    "inside the time shown.\n"
    "Rules:\n"
    "- Keep the meaning, tone, personality and any humour; make it sound like natural spoken English, not a literal subtitle.\n"
    "- Stay within each line's character budget (\"max\"); shorter is fine. Never add information that isn't there.\n"
    "- Fix awkward literal phrasing, but keep names, places and attacks/technique names as they are.\n"
    "- {honorifics}\n"
    "- No stage directions, no sound effects, no quotation marks around the whole line, no speaker names.\n"
    "- Keep exactly one output line per input line, with the same id.\n"
    "Reply with ONLY a JSON array like [{{\"id\": 1, \"text\": \"...\"}}, ...]."
)


def _parse_llm_lines(reply: str):
    reply = re.sub(r"<think>.*?</think>", "", reply, flags=re.S).strip()
    reply = re.sub(r"^```(?:json)?\s*|\s*```$", "", reply.strip())
    m = re.search(r"\[.*\]", reply, flags=re.S)
    if not m:
        raise ValueError("no JSON array in the reply")
    out = {}
    for d in json.loads(m.group(0)):
        out[int(d["id"])] = " ".join(str(d["text"]).split())
    return out


def adapt_script(segs, args, progress, brief=None):
    """Rewrite each line for speech with a language model: natural English that keeps the meaning and fits the time."""
    llm = Llm(args)
    log(f"Adapting {len(segs)} lines with {llm.model} at {llm.url}")
    system = ADAPT_SYSTEM.format(honorifics=("Keep Japanese honorifics (-san, -kun, -sama) as written."
                                              if args.keep_honorifics else
                                              "Drop Japanese honorifics (-san, -kun, -chan, -sama) and use natural English address."))
    if brief:
        system += "\n\n" + brief_text(brief)
    free = max(0.0, min(1.0, args.rewrite_freedom))
    if free <= 0.15:
        system += "\n- Stay as close to the subtitle's wording as natural speech allows; only fix what sounds wrong aloud."
    elif free >= 0.6:
        system += "\n- Adapt freely: rework idioms, jokes and sentence order so the line lands for an English audience, but never change what happens."
    temp = round(0.1 + 0.67 * free, 2)              # 0.3 at the default freedom
    budget = lambda s: max(12, int((s.end - s.start) * args.chars_per_second))
    batch, ctx = 20, 3
    changed = failed = 0
    bad_batches = batches = 0
    for b0 in range(0, len(segs), batch):
        chunk = segs[b0:b0 + batch]
        batches += 1
        before = [s.text for s in segs[max(0, b0 - ctx):b0]]
        user = ""
        if before:
            user += "Context (already adapted, do not output): " + " / ".join(before) + "\n\n"
        user += "Lines:\n" + json.dumps([{"id": i + 1, "max": budget(s), "text": s.text} for i, s in enumerate(chunk)],
                                          ensure_ascii=False)
        result = {}
        for attempt in (1, 2):
            try:
                result = _parse_llm_lines(llm.chat(system, user, temperature=temp))
                break
            except RuntimeError:
                raise                                         # can't reach it / HTTP error: stop, say so
            except Exception as e:
                log(f"WARNING: the language model's answer for lines {b0 + 1}-{b0 + len(chunk)} wasn't usable "
                    f"(attempt {attempt}): {e}")
        if not result:
            bad_batches += 1
        # one more pass for lines that came back too long
        long_ids = [i for i, s in enumerate(chunk, 1) if len(result.get(i, "")) > budget(s) * 1.15]
        if long_ids and result:
            u2 = "These lines are too long for their time. Shorten each, keeping the meaning:\n" + json.dumps(
                [{"id": i, "max": budget(chunk[i - 1]), "text": result[i]} for i in long_ids], ensure_ascii=False)
            try:
                result.update({k: v for k, v in _parse_llm_lines(llm.chat(system, u2, temperature=temp)).items() if k in long_ids and v})
            except RuntimeError:
                raise
            except Exception:
                pass
        for i, s in enumerate(chunk, 1):
            new = result.get(i, "").strip()
            if new and re.search(r"[A-Za-z0-9]", new):
                if new != s.text:
                    changed += 1
                s.text = new
            else:
                failed += 1
        progress.update(min(1.0, (b0 + len(chunk)) / len(segs)))
    if bad_batches == batches:
        raise RuntimeError("the language model never returned a usable rewrite (check the model name and that it can follow JSON instructions)")
    log(f"Adapted script: {changed} lines rewritten, {failed} kept as they were")
    return segs


# --------------------------------------------------------------------------- separation

def separate(orig_wav, work, args):
    """Demucs two-stem split. Returns (background_path, vocals_path)."""
    out_dir = os.path.join(work, "demucs")
    cmd = [sys.executable, "-m", "demucs", "--two-stems=vocals", "-n", args.demucs_model,
           "-o", out_dir]
    if args.device in ("cpu", "cuda"):
        cmd += ["-d", args.device]
    cmd.append(orig_wav)
    run(cmd)
    stem = os.path.splitext(os.path.basename(orig_wav))[0]
    base = os.path.join(out_dir, args.demucs_model, stem)
    return os.path.join(base, "no_vocals.wav"), os.path.join(base, "vocals.wav")


# --------------------------------------------------------------------------- voice helper

class VoiceBox:
    """Runs voicebox.py inside the separate voice venv (Chatterbox) and talks JSON lines to it.
    Used for Chatterbox speech and for speaker embeddings (casting) with any engine."""

    def __init__(self, python, device):
        script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "voicebox.py")
        if not os.path.exists(script):
            raise RuntimeError(f"voicebox.py not found next to {__file__}")
        env = dict(os.environ, JELLYDUB_VOICE_DEVICE=device)
        log(f"Starting voice helper: {python}")
        self.proc = subprocess.Popen([python, script], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=None, text=True,
                                     bufsize=1, env=env)
        ready = self._read()
        log(f"Voice helper ready on {ready.get('device')}")

    def _read(self):
        line = self.proc.stdout.readline()
        if not line:
            raise RuntimeError("voice helper stopped (see the lines above for why)")
        return json.loads(line)

    def call(self, **req):
        self.proc.stdin.write(json.dumps(req) + "\n")
        self.proc.stdin.flush()
        res = self._read()
        if "error" in res:
            raise RuntimeError(res["error"])
        return res

    def close(self):
        try:
            self.call(cmd="quit")
            self.proc.wait(timeout=20)
        except Exception:
            self.proc.kill()


def find_voice_python(args):
    path = args.voice_python or DEFAULT_VOICE_PYTHON
    return path if os.path.exists(path) else None


# --------------------------------------------------------------------------- analysis helpers

def frame_db(x: np.ndarray, sr=SR, frame=0.02):
    n = max(1, int(sr * frame))
    k = len(x) // n
    if k == 0:
        return np.array([-90.0])
    fr = x[: k * n].reshape(k, n)
    return 20 * np.log10(np.sqrt((fr ** 2).mean(axis=1)) + 1e-7)


def speech_level_db(x: np.ndarray) -> float:
    """How loudly a line was delivered: 75th-percentile frame level (ignores pauses)."""
    db = frame_db(x)
    return float(np.percentile(db, 75)) if len(db) else -90.0


def median_f0(x: np.ndarray, sr=SR) -> float:
    """Rough median pitch (Hz) by autocorrelation; 0 if nothing voiced."""
    if len(x) < sr // 4:
        return 0.0
    y = x[:: sr // 16000] if sr >= 16000 else x
    fs = 16000 if sr >= 16000 else sr
    n = int(0.04 * fs)
    lo, hi = int(fs / 450), int(fs / 70)
    f0s = []
    for i in range(0, len(y) - n, n):
        fr = y[i:i + n] - y[i:i + n].mean()
        if np.sqrt((fr ** 2).mean()) < 0.01:
            continue
        ac = np.correlate(fr, fr, "full")[n - 1:]
        if ac[0] <= 0:
            continue
        lag = lo + int(np.argmax(ac[lo:hi]))
        if ac[lag] / ac[0] > 0.45:
            f0s.append(fs / lag)
    return float(np.median(f0s)) if len(f0s) >= 5 else 0.0


# --------------------------------------------------------------------------- casting

def _kmeans(U, k, seed=0, restarts=8, iters=60):
    rng = np.random.default_rng(seed)
    best, best_cost = None, np.inf
    for _ in range(restarts):
        c = [U[rng.integers(len(U))]]
        for _ in range(1, k):  # k-means++ seeding
            d = np.min(((U[:, None, :] - np.array(c)[None]) ** 2).sum(-1), axis=1)
            c.append(U[rng.choice(len(U), p=d / d.sum()) if d.sum() > 0 else rng.integers(len(U))])
        c = np.array(c)
        for _ in range(iters):
            lab = np.argmin(((U[:, None, :] - c[None]) ** 2).sum(-1), axis=1)
            new = np.array([U[lab == j].mean(0) if (lab == j).any() else c[j] for j in range(k)])
            if np.allclose(new, c):
                break
            c = new
        cost = ((U - c[lab]) ** 2).sum()
        if cost < best_cost:
            best, best_cost = lab, cost
    return best


def cluster_embeddings(X: np.ndarray, merge_margin: float, max_clusters: int, keep_frac: float = 0.05):
    """Speaker clustering without a fixed similarity cut-off: spectral clustering on the pruned
    cosine-affinity graph, with the speaker count picked by the eigengap. Two clusters are then
    merged when lines across them are about as alike as lines within them (within merge_margin),
    i.e. it was one character split in two. Self-calibrating: works whether the encoder's
    similarities run high or low. Returns labels."""
    n = len(X)
    if n < 3:
        return np.zeros(n, dtype=int)
    A = np.clip(X @ X.T, 0.0, None)
    np.fill_diagonal(A, 0.0)
    keep = max(5, int(keep_frac * n))                 # each line keeps its closest neighbours
    thresh = -np.sort(-A, axis=1)[:, keep - 1:keep]
    A = np.where(A >= thresh, A, 0.0)
    A = (A + A.T) / 2
    d = A.sum(1)
    d[d == 0] = 1e-9
    Dm = 1.0 / np.sqrt(d)
    L = np.eye(n) - Dm[:, None] * A * Dm[None, :]
    vals, vecs = np.linalg.eigh(L)
    kmax = max(1, min(max_clusters, n - 1))
    gaps = np.diff(vals[: kmax + 1])
    k = int(np.argmax(gaps)) + 1
    if k == 1:
        return np.zeros(n, dtype=int)
    U = vecs[:, :k]
    U = U / (np.linalg.norm(U, axis=1, keepdims=True) + 1e-9)
    lab = _kmeans(U, k)
    # Merge clusters that are really the same voice.
    S = X @ X.T
    while True:
        ids = sorted(set(lab.tolist()))
        if len(ids) < 2:
            break
        masks = {i: lab == i for i in ids}

        def within(i):
            m = masks[i]
            c = int(m.sum())
            return (S[np.ix_(m, m)].sum() - c) / max(1, c * (c - 1)) if c > 1 else 1.0

        w = {i: within(i) for i in ids}
        best, pair = -np.inf, None
        for x in range(len(ids)):
            for y in range(x + 1, len(ids)):
                a, b = ids[x], ids[y]
                between = S[np.ix_(masks[a], masks[b])].mean()
                score = between - (min(w[a], w[b]) - merge_margin)
                if score > best:
                    best, pair = score, (a, b)
        if best < 0:
            break
        lab[lab == pair[1]] = pair[0]
    _, lab = np.unique(lab, return_inverse=True)
    return lab


def write_line_clips(segs, voice_src, work):
    """Each line's original voice as its own small wav (for embeddings and XTTS emotion)."""
    cast_dir = os.path.join(work, "cast")
    os.makedirs(cast_dir, exist_ok=True)
    total = len(voice_src) / SR
    clips, durs = [], []
    for i, s in enumerate(segs):
        a, b = max(0.0, s.start - 0.05), min(total, s.end + 0.05)
        clip = voice_src[int(a * SR):int(b * SR)]
        durs.append(max(0.0, b - a))
        if len(clip) < SR // 4 or np.max(np.abs(clip)) < 0.01:
            clips.append(None)
            continue
        path = os.path.join(cast_dir, f"line{i:05}.wav")
        write_wav(path, clip / max(1e-4, float(np.max(np.abs(clip)))) * 0.9)
        clips.append(path)
    return clips, durs


def cast_speakers(segs, voice_src, clips, durs, work, args, progress, vbox):
    """Assign seg.speaker ("spk0" = most lines) and return {speaker: reference wav path}.
    Uses the voice helper's speaker encoder, unless every line already has a speaker label."""
    cast_dir = os.path.join(work, "cast")
    total = len(voice_src) / SR
    have_labels = all(s.speaker for s in segs)   # hand-labelled segments file
    if not have_labels:
        todo = [i for i, c in enumerate(clips) if c is not None]
        embeds = {}
        for k in range(0, len(todo), 32):
            batch = todo[k:k + 32]
            res = vbox.call(cmd="embed", wavs=[clips[i] for i in batch])["embeds"]
            for i, e in zip(batch, res):
                if e is not None:
                    embeds[i] = np.asarray(e, dtype=np.float32)
            progress.update(0.8 * (k + len(batch)) / max(1, len(todo)))

        # Cluster the lines long enough to be reliable, then attach the short ones.
        core = [i for i in embeds if durs[i] >= 1.0] or list(embeds)
        labels = {}
        if core:
            X = np.stack([embeds[i] for i in core])
            lab = cluster_embeddings(X, args.cast_merge, args.max_speakers)
            cents = []
            for k in range(lab.max() + 1):
                c = X[lab == k].mean(axis=0)
                cents.append(c / (np.linalg.norm(c) + 1e-9))
            cents = np.stack(cents)
            # Fold tiny clusters (< 3 s of speech) into their nearest big one.
            size = {k: sum(durs[core[j]] for j in np.flatnonzero(lab == k)) for k in range(len(cents))}
            big = [k for k in size if size[k] >= 3.0] or list(size)
            for j, i in enumerate(core):
                k = lab[j]
                if k not in big:
                    k = big[int(np.argmax(cents[big] @ cents[k]))]
                labels[i] = k
            for i, e in embeds.items():
                if i not in labels:
                    labels[i] = big[int(np.argmax(cents[big] @ e))]
        # Lines with no usable audio take the previous line's speaker.
        prev = next(iter(labels.values()), 0)
        for i in range(len(segs)):
            if i in labels:
                prev = labels[i]
            else:
                labels[i] = prev
        # Name speakers by amount of dialogue: spk0 = main character.
        counts = {}
        for i, k in labels.items():
            counts[k] = counts.get(k, 0) + durs[i]
        order = sorted(counts, key=lambda k: -counts[k])
        name = {k: f"spk{n}" for n, k in enumerate(order)}
        for i, s in enumerate(segs):
            s.speaker = name[labels[i]]

    # A clean ~10 s reference per character from their clearest lines.
    refs = {}
    for spk in sorted({s.speaker for s in segs}, key=lambda x: (len(x), x)):
        idx = [i for i, s in enumerate(segs) if s.speaker == spk and clips[i] is not None]
        idx.sort(key=lambda i: -min(durs[i], 6.0))
        parts, got = [], 0.0
        gap = np.zeros(int(0.2 * SR), dtype=np.float32)
        for i in idx:
            if got >= args.ref_seconds:
                break
            s = segs[i]
            clip = voice_src[int(max(0, s.start) * SR):int(min(total, s.end) * SR)]
            if len(clip) < SR // 2:
                continue
            parts += [clip / max(1e-4, float(np.max(np.abs(clip)))) * 0.9, gap]
            got += len(clip) / SR
        if parts:
            path = os.path.join(cast_dir, f"ref_{spk}.wav")
            write_wav(path, np.concatenate(parts)[: int((args.ref_seconds + 2) * SR)])
            refs[spk] = path
    summary = ", ".join(f"{k}: {sum(1 for s in segs if s.speaker == k)} lines"
                        for k in sorted(refs, key=lambda x: int(x[3:]) if x[3:].isdigit() else 99))
    log(f"Cast {len(refs)} speakers ({summary})")
    progress.update(1.0)
    return refs


# --------------------------------------------------------------------------- emotion

def apply_emotion(segs, voice_src, args):
    """Per-line delivery strength from the original audio. Sets seg-indexed lists:
    level_db (for loudness following) and exaggeration (for Chatterbox), and punctuates
    shouted lines so every engine reads them with more energy."""
    total = len(voice_src) / SR
    levels = []
    for s in segs:
        clip = voice_src[int(max(0, s.start) * SR):int(min(total, s.end) * SR)]
        levels.append(speech_level_db(clip) if len(clip) else -90.0)
    levels = np.array(levels)
    valid = levels > -60
    glob_med = float(np.median(levels[valid])) if valid.any() else -20.0
    by_spk = {}
    for s, lv, ok in zip(segs, levels, valid):
        if ok:
            by_spk.setdefault(s.speaker, []).append(lv)
    spk_med = {k: float(np.median(v)) for k, v in by_spk.items()}

    E = max(0.0, min(1.0, args.expressiveness))
    base, spread = 0.30 + 0.45 * E, 0.30 * E
    exag, rel_db = [], []
    for s, lv, ok in zip(segs, levels, valid):
        med = spk_med.get(s.speaker, glob_med)
        z = max(-2.0, min(2.5, (lv - med) / 6.0)) if ok else 0.0
        exag.append(round(max(0.25, min(1.0, base + spread * z)), 3))
        rel_db.append(float(lv - glob_med) if ok else 0.0)
        if E > 0 and z >= 1.2 and s.text and s.text[-1] not in "!?" and s.style not in ("whisper", "sad", "tender", "question"):
            s.text = s.text.rstrip(".…") + "!"
    return exag, rel_db


# --------------------------------------------------------------------------- understanding: story brief, direction

def _json_from_reply(reply: str, opener: str):
    reply = re.sub(r"<think>.*?</think>", "", reply, flags=re.S).strip()
    reply = re.sub(r"^```(?:json)?\s*|\s*```$", "", reply.strip())
    closer = "]" if opener == "[" else "}"
    m = re.search(re.escape(opener) + r".*" + re.escape(closer), reply, flags=re.S)
    if not m:
        raise ValueError("no JSON in the reply")
    return json.loads(m.group(0))


def sample_script(segs, max_words=2200):
    """The script as plain text; if it is long, evenly spaced runs of lines so the whole episode is represented."""
    lines = [s.text for s in segs]
    if sum(len(t.split()) for t in lines) <= max_words:
        return "\n".join(lines)
    run, keep, words = 8, [], 0
    starts = list(range(0, len(lines), run))
    step = max(1, math.ceil(len(starts) * sum(len(t.split()) for t in lines) / max_words / len(starts)))
    for k in range(0, len(starts), step):
        chunk = lines[starts[k]:starts[k] + run]
        keep.append(" / ".join(chunk))
    return "\n".join(keep)


BRIEF_SYSTEM = (
    "You are preparing to adapt an anime episode's subtitles into an English dub. Read the script and reply with ONLY "
    "a JSON object: {\"summary\": \"two or three sentences: the setting and what is happening\", "
    "\"characters\": [{\"name\": \"...\", \"notes\": \"who they are, how they talk, who they address\"}], "
    "\"terms\": [{\"term\": \"a name, technique or place exactly as written\", \"say\": \"how to pronounce it in plain English letters, "
    "e.g. kah-meh-hah-meh-hah\"}]}. At most 8 characters and 15 terms. Only list terms an English speaker would "
    "probably mispronounce. The script may be a sample of the episode."
)


def build_brief(segs, args):
    """One call that gives the model the story so far: summary, characters, names and how to say them."""
    llm = Llm(args)
    log(f"Reading the script for context with {llm.model}")
    try:
        data = _json_from_reply(llm.chat(BRIEF_SYSTEM, "Script:\n" + sample_script(segs)), "{")
    except RuntimeError:
        raise
    except Exception as e:
        log(f"WARNING: couldn't read the model's summary of the episode ({e}); continuing without it")
        return None
    brief = {"summary": str(data.get("summary", ""))[:600], "characters": [], "terms": []}
    for c in (data.get("characters") or [])[:8]:
        if isinstance(c, dict) and c.get("name"):
            brief["characters"].append((str(c["name"])[:40], str(c.get("notes", ""))[:160]))
    for t in (data.get("terms") or [])[:15]:
        if isinstance(t, dict) and t.get("term") and t.get("say"):
            brief["terms"].append((str(t["term"])[:40], str(t["say"])[:60]))
    log(f"  episode brief: {len(brief['characters'])} characters, {len(brief['terms'])} names/terms")
    return brief


def brief_text(brief):
    if not brief:
        return ""
    out = ["Background for this episode:"]
    if brief["summary"]:
        out.append("Story: " + brief["summary"])
    if brief["characters"]:
        out.append("Characters: " + "; ".join(f"{n} ({d})" if d else n for n, d in brief["characters"]))
    if brief["terms"]:
        out.append("Names and terms (keep spelled as written): " + ", ".join(t for t, _ in brief["terms"]))
    return "\n".join(out)


STYLES = {  # style: (exaggeration change, extra gain in dB)
    "normal": (0.0, 0.0), "shout": (0.25, 3.0), "angry": (0.20, 2.0), "urgent": (0.15, 1.0), "happy": (0.10, 0.0),
    "sarcastic": (0.05, 0.0), "question": (0.0, 0.0), "sad": (-0.10, -2.0), "tender": (-0.10, -2.0),
    "whisper": (-0.15, -5.0),
}

DIRECT_SYSTEM = (
    "You are the director of an English anime dub. For each line, decide how the voice actor should deliver it so the "
    "listener gets the meaning, not just the words.\n"
    "For every line give:\n"
    "- \"style\": one of normal, shout, whisper, question, sarcastic, sad, happy, angry, tender, urgent.\n"
    "- \"stress\": one to three words the actor should lean on: the new, contrasting or emotionally loaded words, "
    "not 'the', 'and' or plain names. Copy each word exactly as written in the line. Use [] for a plain line.\n"
    "Think about who is speaking to whom and what just happened.\n"
    "Reply with ONLY a JSON array like [{\"id\": 1, \"style\": \"normal\", \"stress\": [\"never\"]}, ...], one entry per line."
)


def _plain(w: str) -> str:
    return re.sub(r"\W", "", w).lower()


def direct_script(segs, args, progress, brief):
    """Ask the language model how each line should be acted: style and the words to stress. Lines that already
    have a style or stress words (hand-edited) are left alone."""
    llm = Llm(args)
    system = DIRECT_SYSTEM + ("\n\n" + brief_text(brief) if brief else "")
    todo = [i for i, s in enumerate(segs) if not s.style and not s.stress]
    if not todo:
        log("Direction: every line already has a style; skipping")
        return
    log(f"Directing {len(todo)} lines with {llm.model}")
    batch, bad, batches, set_ = 25, 0, 0, 0
    for b0 in range(0, len(todo), batch):
        ids = todo[b0:b0 + batch]
        batches += 1
        first = ids[0]
        ctx = [f"{s.speaker or '?'}: {s.text}" for s in segs[max(0, first - 4):first]]
        user = ("Just before: " + " / ".join(ctx) + "\n\n" if ctx else "")
        user += "Lines:\n" + json.dumps([{"id": k + 1, "speaker": segs[i].speaker or "?", "text": segs[i].text}
                                         for k, i in enumerate(ids)], ensure_ascii=False)
        result = None
        for attempt in (1, 2):
            try:
                result = {int(d["id"]): d for d in _json_from_reply(llm.chat(system, user), "[") if isinstance(d, dict)}
                break
            except RuntimeError:
                raise
            except Exception as e:
                log(f"WARNING: the director's answer for lines {ids[0] + 1}-{ids[-1] + 1} wasn't usable (attempt {attempt}): {e}")
        if not result:
            bad += 1
        else:
            for k, i in enumerate(ids):
                d = result.get(k + 1)
                if not d:
                    continue
                style = str(d.get("style", "normal")).lower().strip()
                segs[i].style = style if style in STYLES else "normal"
                have = {_plain(w): w for w in segs[i].text.split()}
                stress = []
                for w in d.get("stress") or []:
                    key = _plain(str(w))
                    if key and key in have and key not in {_plain(x) for x in stress} and key not in STOPWORDS:
                        stress.append(re.sub(r"^\W+|\W+$", "", have[key]))
                segs[i].stress = stress[:3]
                set_ += 1
        progress.update(min(1.0, (b0 + len(ids)) / len(todo)))
    if bad == batches:
        raise RuntimeError("the language model never returned usable direction (check the model name and that it can follow JSON instructions)")
    log(f"Direction: {set_} lines directed, {sum(1 for s in segs if s.stress)} with stressed words")


# --------------------------------------------------------------------------- original delivery: stress and pauses

STOPWORDS = set("a an the and or but if so of to in on at for with from by as is are was were be been am i you he she it we "
                "they me him her us them my your his its our their this that these those do does did have has had not no "
                "yes oh uh um well just".split())


def f0_track(x, sr=SR, hop=0.04):
    """Pitch (Hz) per 40 ms hop; 0 where unvoiced. FFT autocorrelation, fast enough for a whole episode."""
    n = int(hop * sr)
    k = len(x) // n
    if k == 0:
        return np.zeros(0)
    fr = x[: k * n].reshape(k, n).astype(np.float64)
    fr = fr - fr.mean(axis=1, keepdims=True)
    rms = np.sqrt((fr ** 2).mean(axis=1))
    spec = np.fft.rfft(fr, 2 * n, axis=1)
    ac = np.fft.irfft(spec * np.conj(spec), axis=1)[:, :n]
    lo, hi = int(sr / 450), min(int(sr / 70), n - 1)
    win = ac[:, lo:hi]
    lag = lo + win.argmax(axis=1)
    ratio = win.max(axis=1) / np.maximum(ac[:, 0], 1e-9)
    voiced = (rms > 0.01) & (ac[:, 0] > 0) & (ratio > 0.45)
    return np.where(voiced, sr / np.maximum(lag, 1), 0.0)


def analyze_delivery(clip, hop=0.04, amount=0.5):
    """Where in a line the actor leaned on something (louder and higher) and where they paused.
    Positions run 0..1 across the spoken part of the clip. A higher amount picks up subtler stress."""
    need = max(0.5, 3.0 * (1.0 - amount))
    out = {"peaks": [], "pauses": []}
    n = int(hop * SR)
    k = len(clip) // n
    if k < 10:
        return out
    fr = clip[: k * n].reshape(k, n)
    db = 20 * np.log10(np.sqrt((fr ** 2).mean(axis=1)) + 1e-7)
    top = db.max()
    if top < -50:
        return out
    ref = float(np.median(db[db > top - 30]))
    active = db > ref - 18
    idx = np.flatnonzero(active)
    if len(idx) < 8:
        return out
    first, last = int(idx[0]), int(idx[-1])
    span = max(1, last - first)
    f0 = f0_track(clip, hop=hop)[:k]
    voiced = f0 > 0
    st = np.zeros(k)
    if voiced.sum() >= 5:
        med = float(np.median(f0[voiced]))
        st[voiced] = 12 * np.log2(f0[voiced] / med)
    sm = np.convolve(db, np.ones(3) / 3, mode="same")
    # about +4 dB or +2.5 semitones = one point each; jumps over 8 semitones are usually pitch-tracking slips
    score = (sm - ref) / 4.0 + np.clip(st, 0, 8) / 2.5
    peaks = []
    for j in np.argsort(-score):
        if score[j] < need:
            break
        if first < j < last and all(abs(j - p) * hop >= 0.3 for p, _ in peaks):
            peaks.append((int(j), float(score[j])))
            if len(peaks) == 3:
                break
    out["peaks"] = [((j - first) / span, s) for j, s in sorted(peaks)]
    run = 0
    for j in range(first, last + 2):
        if j <= last and not active[j]:
            run += 1
        else:
            if run * hop >= 0.25:
                out["pauses"].append(((j - run / 2 - first) / span, run * hop))
            run = 0
    return out


def _word_weights(words):
    return [max(1, len(re.sub(r"\W", "", w))) for w in words]


def word_at(words, rel):
    w = _word_weights(words)
    target, acc = rel * sum(w), 0
    for i, l in enumerate(w):
        acc += l
        if acc >= target:
            return i
    return len(words) - 1


def boundary_at(words, rel):
    """Index b such that a pause after word b best matches position rel."""
    w = _word_weights(words)
    total, acc, best, bd = sum(w), 0, 0, 9.0
    for b in range(len(words) - 1):
        acc += w[b]
        if abs(acc / total - rel) < bd:
            best, bd = b, abs(acc / total - rel)
    return best


def nearest_content(words, i):
    for off in (0, 1, -1, 2, -2):
        j = i + off
        if 0 <= j < len(words) and _plain(words[j]) and _plain(words[j]) not in STOPWORDS:
            return j
    return None


def plan_line(seg, d, args):
    """Combine what the model said to stress (meaning) with where the actor leaned (delivery) and paused.
    Returns {"stress": {word_index: strength}, "pauses": {word_index}} and records both on the segment."""
    words = seg.text.split()
    plan = {"stress": {}, "pauses": set()}
    if not words:
        return plan
    audio = args.match_emphasis and d is not None
    peak_words = [word_at(words, r) for r, _ in d["peaks"]] if audio else []
    confirmed = lambda i: any(abs(i - p) <= 1 for p in peak_words)

    idxs = []
    for sw in seg.stress:
        for i, w in enumerate(words):
            if _plain(w) == _plain(sw) and i not in idxs:
                idxs.append(i)
                break
    if idxs:
        for i in idxs[:3]:
            plan["stress"][i] = 2 if confirmed(i) else 1          # heard in the original too: lean harder
    elif audio and d["peaks"]:
        r, s = max(d["peaks"], key=lambda t: t[1])
        i = nearest_content(words, word_at(words, r))
        if i is not None and s >= max(1.0, 4.0 * (1.0 - args.emphasis_amount)):
            plan["stress"][i] = 1

    if seg.pause_after is not None:
        plan["pauses"] = {b for b in seg.pause_after if 0 <= b < len(words) - 1}
    elif audio:
        for rel, _dur in sorted(d["pauses"], key=lambda t: -t[1])[:2]:
            b = boundary_at(words, rel)
            if not re.search(r"[,.;:!?…]$", words[b]):
                plan["pauses"].add(b)
    seg.stress = [re.sub(r"^\W+|\W+$", "", words[i]) for i in sorted(plan["stress"])]
    seg.pause_after = sorted(plan["pauses"])
    return plan


# --------------------------------------------------------------------------- understanding: how to say things

class Pronouncer:
    """'term = how to say it' entries. A respelling replaces the word in the text; /ipa/ goes to engines that take
    phoneme markup (Kokoro). Entries typed by the user win over the ones the model suggested."""

    def __init__(self, text="", suggested=()):
        self.map = {}
        for term, say in suggested:
            self.map[term.lower()] = (term, say.strip())
        for line in (text or "").splitlines():
            line = line.split("#", 1)[0].strip()
            m = re.match(r"^(.+?)\s*(?:=|->)\s*(.+)$", line)
            if m:
                self.map[m.group(1).strip().lower()] = (m.group(1).strip(), m.group(2).strip())
        self.rx = None
        if self.map:
            keys = sorted(self.map, key=len, reverse=True)
            self.rx = re.compile(r"(?<!\w)(" + "|".join(re.escape(k) for k in keys) + r")(?!\w)", re.I)

    def __len__(self):
        return len(self.map)

    def apply(self, text, markup_ok):
        if not self.rx:
            return text

        def sub(m):
            say = self.map[m.group(1).lower()][1]
            if len(say) > 2 and say[0] == "/" and say[-1] == "/":
                return f"[{m.group(1)}]({say})" if markup_ok else m.group(1)
            return say
        return self.rx.sub(sub, text)


def render_spoken(seg, plan, mode, pron):
    """The text handed to the voice engine. mode: 'markup' (Kokoro [word](+1)), 'caps' (stressed words in capitals)
    or 'none' (punctuation only)."""
    text = seg.text
    if mode == "markup":
        text = re.sub(r"[\[\]]", "", text)
    if seg.style == "question" and not text.rstrip().endswith("?"):
        text = re.sub(r"[.!…]+$", "", text.rstrip()) + "?"
    words = text.split()
    out = []
    for i, w in enumerate(words):
        lead = re.match(r"^\W*", w).group(0)
        trail = re.search(r"\W*$", w).group(0) if len(lead) < len(w) else ""
        core = w[len(lead):len(w) - len(trail)] if len(lead) < len(w) else ""
        if i in plan["pauses"] and trail == "":
            trail = ","
        if i in plan["stress"] and core and mode != "none":
            out.append(f"{lead}\u0001{plan['stress'][i]}\u0003{core}\u0002{trail}")
        else:
            out.append(lead + core + trail if core or lead else w)
    text = pron.apply(" ".join(out), mode == "markup")

    def fin(m):
        n, inner = m.group(1), m.group(2)
        if mode == "markup":
            return inner if "](" in inner else f"[{inner}](+{n})"
        return inner.upper()
    return re.sub(r"\u0001(\d)\u0003(.*?)\u0002", fin, text)


# --------------------------------------------------------------------------- TTS backends

KOKORO_FEMALE = ["af_heart", "af_bella", "af_nicole", "af_aoede", "af_kore", "af_sarah", "af_nova", "af_sky"]
KOKORO_MALE = ["am_michael", "am_fenrir", "am_puck", "am_adam", "am_echo", "am_eric", "am_liam", "am_onyx"]


class FakeTTS:
    """Test backend: a tone whose length tracks the text length (~15 chars/sec)."""
    emphasis = "markup"

    def __init__(self, args, refs, vbox):
        self.freqs = {}
        if os.environ.get("JELLYDUB_FAKE_PLAIN"):
            self.emphasis = "none"

    def synth(self, text, out_path, seg, ctx):
        with open(out_path + ".txt", "w", encoding="utf-8") as f:
            f.write(text)
        f = self.freqs.setdefault(seg.speaker, 330 + 110 * len(self.freqs))
        dur = max(0.4, len(text) / 15.0)
        run([FFMPEG, "-v", "error", "-y", "-f", "lavfi",
             "-i", f"sine=frequency={f}:duration={dur:.3f}", "-ar", "24000", out_path])


def pick_stock_voices(refs, lead):
    """Kokoro-style voice names per character, picked by pitch; the main character gets `lead`
    when it fits. Used by Kokoro and by Speaches (which serves the same Kokoro voices)."""
    voices, used = {}, set()
    lead_female = len(lead) > 1 and lead[1] == "f"
    for spk, ref in refs.items():
        f0 = median_f0(decode_mono(ref))
        female = f0 >= 165 if f0 else lead_female
        pool = KOKORO_FEMALE if female else KOKORO_MALE
        if spk == "spk0" and lead_female == female:
            choice = lead
        else:
            choice = next((v for v in pool if v not in used and v != lead), pool[len(used) % len(pool)])
        used.add(choice)
        voices[spk] = choice
        log(f"  {spk}: {choice} (pitch ~{f0:.0f} Hz)")
    return voices


class KokoroTTS:
    """Stock voices. With casting, each character gets their own voice, picked by pitch."""
    emphasis = "markup"          # [word](+1) stress marks

    def __init__(self, args, refs, vbox):
        from kokoro import KPipeline
        self.pipe = KPipeline(lang_code="a", repo_id="hexgrad/Kokoro-82M")
        self.default = args.voice or "af_heart"
        self.voices = pick_stock_voices(refs, self.default)

    def _speak(self, text, voice):
        parts = []
        for _, _, audio in self.pipe(text, voice=voice, speed=1.0):
            if audio is None:
                continue
            a = audio.detach().cpu().numpy() if hasattr(audio, "detach") else np.asarray(audio)
            parts.append(a.astype(np.float32))
        return parts

    def synth(self, text, out_path, seg, ctx):
        voice = self.voices.get(seg.speaker, self.default)
        try:
            parts = self._speak(text, voice)
        except Exception:
            plain = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)      # markup it didn't like: say it plainly
            if plain == text:
                raise
            parts = self._speak(plain, voice)
        samples = np.concatenate(parts) if parts else np.zeros(2400, np.float32)
        write_wav(out_path, samples, sr=24000)


class PiperTTS:
    emphasis = "none"

    def __init__(self, args, refs, vbox):
        if not args.voice:
            raise RuntimeError("--voice must point to a Piper .onnx voice model")
        self.model = args.voice
        # Prefer the piper next to this Python (the venv's bin/ isn't on Jellyfin's PATH).
        local = os.path.join(os.path.dirname(sys.executable), "piper")
        self.exe = local if os.path.exists(local) else (shutil.which("piper") or "piper")

    def synth(self, text, out_path, seg, ctx):
        # -m / -f work in both the old piper binary and the newer piper-tts package.
        run([self.exe, "-m", self.model, "-f", out_path], input=text.encode("utf-8"))


class XttsTTS:
    """Coqui XTTS-v2. Timbre from the character's reference, emotion from the line itself."""
    emphasis = "none"

    def __init__(self, args, refs, vbox):
        import torch
        from TTS.api import TTS
        dev = args.device
        if dev == "auto":
            dev = "cuda" if torch.cuda.is_available() else "cpu"
        self.tts = TTS("tts_models/multilingual/multi-dataset/xtts_v2").to(dev)
        self.emphasis = "caps" if args.emphasis_caps else "none"
        self.fallback_speaker = args.voice or "Ana Florence"
        self.clone = not args.no_voice_clone
        self.refs = refs

    def synth(self, text, out_path, seg, ctx):
        if self.clone:
            wavs = [w for w in (self.refs.get(seg.speaker), ctx.get("line_clip")) if w]
            if wavs:
                try:
                    self.tts.tts_to_file(text=text, speaker_wav=wavs, language="en",
                                         file_path=out_path)
                    return
                except Exception as e:  # bad/too-quiet reference clip
                    log(f"voice clone failed, using stock voice: {e}")
        self.tts.tts_to_file(text=text, speaker=self.fallback_speaker, language="en",
                             file_path=out_path)


class ChatterboxTTS:
    """Chatterbox (via the voice helper): clones each character, emotion per line."""
    emphasis = "none"

    def __init__(self, args, refs, vbox):
        self.emphasis = "caps" if args.emphasis_caps else "none"
        if vbox is None:
            raise RuntimeError("Chatterbox needs the voice environment (/opt/jellydub/venv-voice). "
                               "Re-run install-ubuntu.sh.")
        self.vbox, self.args = vbox, args
        self.ready = set()
        self.refs = refs if not args.no_voice_clone else {}

    def synth(self, text, out_path, seg, ctx):
        voice = "default"
        if seg.speaker in self.refs:
            if seg.speaker not in self.ready:
                self.vbox.call(cmd="voice", id=seg.speaker, ref=self.refs[seg.speaker])
                self.ready.add(seg.speaker)
            voice = seg.speaker
        self.vbox.call(cmd="synth", voice=voice, text=text, out=out_path,
                       exaggeration=ctx.get("exaggeration", 0.5),
                       cfg_weight=self.args.cfg_weight, temperature=self.args.variation)


class SpeachesTTS:
    """Speech from a Speaches server (Kokoro voices by default), a different voice per character."""
    emphasis = "none"       # its phonemizer doesn't read stress marks

    def __init__(self, args, refs, vbox):
        self.client = Speaches(args)
        self.model = args.speaches_tts_model
        self.default = args.voice if args.voice and not args.voice.endswith(".onnx") else "af_heart"
        self.voices = pick_stock_voices(refs, self.default)
        log(f"Voices from Speaches ({self.model}) at {self.client.base}")

    def synth(self, text, out_path, seg, ctx):
        audio = self.client.post_json("/v1/audio/speech", {
            "model": self.model,
            "input": text,
            "voice": self.voices.get(seg.speaker, self.default),
            "response_format": "wav",
            "speed": 1.0,
        }, timeout=120)
        if len(audio) < 100:
            raise RuntimeError("Speaches returned no audio")
        with open(out_path, "wb") as f:
            f.write(audio)


TTS_BACKENDS = {"chatterbox": ChatterboxTTS, "kokoro": KokoroTTS, "piper": PiperTTS,
                "xtts": XttsTTS, "speaches": SpeachesTTS, "fake": FakeTTS}


# --------------------------------------------------------------------------- dub assembly

def build_dub_track(segs, tts, total_sec, work, args, progress, emotion, line_clips, plans, pron):
    exag, rel_db = emotion
    track = np.zeros(int(math.ceil(total_sec * SR)) + SR, dtype=np.float32)
    clip_dir = os.path.join(work, "tts")
    os.makedirs(clip_dir, exist_ok=True)
    stretched = truncated = 0
    failed, first_error = 0, None
    target_rms_db = -20.0

    for i, seg in enumerate(segs):
        raw = os.path.join(clip_dir, f"{i:05}.wav")
        fx_exag, fx_gain = STYLES.get(seg.style, (0.0, 0.0))
        ctx = {"exaggeration": round(max(0.2, min(1.0, exag[i] + fx_exag * args.expressiveness)), 3),
               "line_clip": line_clips[i] if line_clips else None}
        try:
            spoken = render_spoken(seg, plans[i], getattr(tts, "emphasis", "none"), pron)
            tts.synth(spoken, raw, seg, ctx)
            audio = decode_mono(raw, speed=args.pace)
        except Exception as e:
            log(f"TTS failed for line {i} ({seg.text!r}): {e}")
            failed += 1
            first_error = first_error or str(e)
            # One odd line is fine; a broken voice engine must not produce a silent "dub".
            if failed >= 5 and failed > 0.25 * (i + 1):
                raise RuntimeError(f"the voice engine failed on {failed} of the first {i + 1} lines. "
                                   f"First error: {first_error}")
            progress.update((i + 1) / len(segs))
            continue

        # Trim TTS leading/trailing silence so timing is tight.
        nz = np.flatnonzero(np.abs(audio) > 0.01)
        if len(nz):
            audio = audio[max(0, nz[0] - 480): nz[-1] + 480]

        # Room available: until the next line starts (but never past the end of the file).
        next_start = segs[i + 1].start if i + 1 < len(segs) else total_sec
        room = max(0.3, min(next_start, total_sec) - seg.start - 0.05)
        dur = len(audio) / SR
        if dur > room:
            speed = min(dur / room, args.max_speedup)
            audio = decode_mono(raw, speed=speed * args.pace)
            nz = np.flatnonzero(np.abs(audio) > 0.01)
            if len(nz):
                audio = audio[max(0, nz[0] - 480): nz[-1] + 480]
            stretched += 1
            max_len = int(room * SR)
            if len(audio) > max_len:
                fade = min(int(0.08 * SR), max_len)
                audio = audio[:max_len].copy()
                audio[-fade:] *= np.linspace(1.0, 0.0, fade, dtype=np.float32)
                truncated += 1

        # Loudness that follows the actor: even level first, then shouts louder, whispers softer.
        if len(audio):
            cur = speech_level_db(audio)
            gain_db = target_rms_db - cur
            if args.expressiveness > 0:
                gain_db += max(-9.0, min(6.0, 0.7 * rel_db[i])) + fx_gain * args.expressiveness
            audio = audio * (10 ** (gain_db / 20))
            peak = float(np.max(np.abs(audio)))
            if peak > 0.98:
                audio *= 0.98 / peak

        start = int(max(0.0, seg.start + args.offset_ms / 1000.0) * SR)
        end = max(start, min(len(track), start + len(audio)))
        track[start:end] += audio[: end - start]
        progress.update((i + 1) / len(segs))

    log(f"Dub lines: {len(segs)}, sped up: {stretched}, cut short: {truncated}, failed: {failed}")
    if segs and failed > 0.25 * len(segs):
        raise RuntimeError(f"the voice engine failed on {failed} of {len(segs)} lines. "
                           f"First error: {first_error}")
    track = track[: int(total_sec * SR)]
    if segs and not np.isfinite(track).all():
        raise RuntimeError("the dub track contains invalid samples (NaN); not writing it")
    voiced = np.abs(track) > 0.01
    if segs and voiced.mean() < 0.002:
        raise RuntimeError("the dub track came out silent; not writing it. "
                           "Check the voice engine (see 'TTS failed' lines above).")
    return track


def final_mix(background, dub_wav, out_path, args, separated):
    """Mix the dub over the background and encode the sidecar."""
    bg_gain = args.bg_gain_db if args.bg_gain_db is not None else (0.0 if separated else -4.0)
    bg_gain += args.bg_trim_db
    room = 0.0 if args.no_blend else max(0.0, min(1.0, args.room))
    duck = max(0.0, min(1.0, args.duck))
    # TTS is bone-dry studio audio; a touch of low-cut and short room reflections helps it sit
    # in the scene instead of sounding pasted on top.
    blend = f"highpass=f=80,aecho=1.0:1.0:17|29:{0.18 * room:.3f}|{0.10 * room:.3f}," if room > 0.01 else ""
    # ffmpeg (seen with 6.1) sometimes drops up to a second at the end when sidechaincompress runs out of input,
    # so give it silence to chew on and cut the result to the right length.
    pad = "apad=pad_dur=3,"
    if separated and duck > 0.01:
        # Clean soundtrack, but the listener wants it to dip while someone talks.
        fc = (f"[1:a]{blend}aformat=channel_layouts=stereo,volume={args.dub_gain_db}dB,{pad}asplit=2[d][sc];"
              f"[0:a]{pad}aformat=channel_layouts=stereo,volume={bg_gain}dB[bg0];"
              f"[bg0][sc]sidechaincompress=threshold=0.03:ratio={1 + 7 * duck:.2f}:attack=40:release=500:"
              f"makeup=1[bg];"
              f"[bg][d]amix=inputs=2:normalize=0:duration=first,alimiter=limit=0.95[out]")
    elif separated:
        fc = (f"[0:a]aformat=channel_layouts=stereo,volume={bg_gain}dB[bg];"
              f"[1:a]{blend}aformat=channel_layouts=stereo,volume={args.dub_gain_db}dB[d];"
              f"[bg][d]amix=inputs=2:normalize=0:duration=first,alimiter=limit=0.95[out]")
    else:
        # No separation: the original voices are still there, so duck them whenever the dub speaks.
        fc = (f"[1:a]{blend}aformat=channel_layouts=stereo,volume={args.dub_gain_db}dB,{pad}asplit=2[d][sc];"
              f"[0:a]{pad}aformat=channel_layouts=stereo,volume={bg_gain}dB[bg0];"
              f"[bg0][sc]sidechaincompress=threshold=0.015:ratio={12 + 8 * duck:.2f}:attack=15:release=350:"
              f"makeup=1[bg];"
              f"[bg][d]amix=inputs=2:normalize=0:duration=first,alimiter=limit=0.95[out]")

    ext = os.path.splitext(out_path)[1].lower()
    codec = ["-c:a", "libopus", "-b:a", args.bitrate] if ext in (".mka", ".opus", ".ogg") \
        else ["-c:a", "aac", "-b:a", args.bitrate]
    tmp_out = out_path + ".partial" + ext
    run([FFMPEG, "-v", "error", "-y", "-i", background, "-i", dub_wav,
         "-filter_complex", fc, "-map", "[out]", "-t", f"{media_duration(background):.3f}", *codec,
         "-metadata:s:a:0", "language=eng",
         "-metadata:s:a:0", f"title={args.track_title}",
         tmp_out])
    os.replace(tmp_out, out_path)  # atomic: Jellyfin never sees a half-written file


# --------------------------------------------------------------------------- preview cache

class Cache:
    """Results of the slow steps (audio extraction, voice removal, script, direction) for previews, so moving a
    slider only redoes the voices and the mix. Off unless --cache-dir is given."""
    KEEP = 3                                       # scenes

    def __init__(self, args, stream):
        self.dir = None
        if not args.cache_dir:
            return
        st = os.stat(args.input)
        self.scene = self._key(os.path.abspath(args.input), st.st_size, st.st_mtime_ns, stream, args.clip_start,
                               args.clip_seconds, args.separate, args.demucs_model)
        self.dir = os.path.join(args.cache_dir, self.scene)
        os.makedirs(self.dir, exist_ok=True)
        os.utime(self.dir)
        others = sorted((e for e in os.scandir(args.cache_dir) if e.is_dir()), key=lambda e: -e.stat().st_mtime)
        for e in others[self.KEEP:]:
            shutil.rmtree(e.path, ignore_errors=True)

    @staticmethod
    def _key(*parts):
        return hashlib.sha1(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:16]

    def script_key(self, a):
        return self._key(a.asr, a.whisper_model, a.speaches_url, a.speaches_stt_model, a.source_lang, a.script_from, a.subs,
                         a.keep_honorifics, a.llm_rewrite, a.llm_direct, a.llm_url, a.llm_model, a.chars_per_second,
                         a.rewrite_freedom)

    def audio(self, name):
        """Path of a cached wav, or None."""
        path = self.dir and os.path.join(self.dir, name)
        return path if path and os.path.isfile(path) else None

    def keep_audio(self, name, src):
        if not self.dir:
            return src
        dst = os.path.join(self.dir, name)
        shutil.copyfile(src, dst + ".tmp")
        os.replace(dst + ".tmp", dst)
        return dst

    def load(self, name):
        path = self.audio(name + ".json")
        if not path:
            return None
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    def save(self, name, data):
        if self.dir:
            path = os.path.join(self.dir, name + ".json")
            with open(path + ".tmp", "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            os.replace(path + ".tmp", path)


def crop_segments(segs, start, seconds):
    """Lines that fall inside a preview clip, re-timed to it."""
    out = []
    for s in segs:
        a, b = max(0.0, s.start - start), min(seconds, s.end - start)
        if b - a >= 0.3 and s.start >= start - 0.5:
            s.start, s.end = a, b
            out.append(s)
    return out


# --------------------------------------------------------------------------- main

def _dump_on_stop():
    """If we're stopped (timeout, cancel), print where every thread was, then exit as normal."""
    import faulthandler, signal
    faulthandler.enable()
    for sig in (signal.SIGTERM, signal.SIGUSR1):
        faulthandler.register(sig, all_threads=True, chain=(sig == signal.SIGTERM))


def main(argv=None):
    _dump_on_stop()
    p = argparse.ArgumentParser(description="Generate an AI English dub track for a video.")
    p.add_argument("--version", action="version", version=f"JellyDub worker {__version__}")
    p.add_argument("--input", required=True, help="video file")
    p.add_argument("--output", required=True, help="output sidecar audio (.mka recommended)")
    p.add_argument("--srt", help="also write the English translation as an .srt here")
    p.add_argument("--segments-json", help="skip Whisper and use these timed lines")
    p.add_argument("--dump-segments", help="write the timed English lines as JSON here")
    p.add_argument("--source-lang", default="ja", help="spoken language (ISO 639-1), '' = detect")
    p.add_argument("--whisper-model", default="large-v3",
                   help="large-v3 / medium / small ... (turbo models cannot translate)")
    p.add_argument("--model-dir", default="", help="where Whisper models are cached")
    p.add_argument("--device", default="auto", choices=["auto", "cuda", "cpu"])
    p.add_argument("--compute-type", default="auto")
    p.add_argument("--tts", default="kokoro", choices=sorted(TTS_BACKENDS))
    p.add_argument("--asr", default="local", choices=["local", "speaches"],
                   help="transcribe + translate with local Whisper or on a Speaches server")
    p.add_argument("--speaches-url", default="", help="Speaches server, e.g. http://127.0.0.1:8010")
    p.add_argument("--speaches-stt-model", default="Systran/faster-whisper-large-v3")
    p.add_argument("--speaches-tts-model", default="speaches-ai/Kokoro-82M-v1.0-ONNX")
    p.add_argument("--speaches-api-key", default="",
                   help="better: set JELLYDUB_SPEACHES_API_KEY (command lines are visible to other users)")
    p.add_argument("--script-from", default="whisper", choices=["whisper", "subtitles", "auto"],
                   help="where the English lines come from: Whisper's translation, existing English subtitles, "
                        "or subtitles when found and Whisper otherwise")
    p.add_argument("--subs", default="", help="use this subtitle file as the script (implies --script-from subtitles)")
    p.add_argument("--keep-honorifics", action="store_true", help="keep -san/-kun/-sama in the script")
    p.add_argument("--llm-rewrite", action="store_true",
                   help="have a language model rewrite the lines as natural, speakable dialogue")
    p.add_argument("--llm-direct", action="store_true",
                   help="have the language model direct each line: how to act it and which words to stress")
    p.add_argument("--no-emphasis", dest="match_emphasis", action="store_false",
                   help="don't copy the original actor's stress and pauses onto the English words")
    p.add_argument("--emphasis-caps", action="store_true",
                   help="write stressed words in capitals for Chatterbox/XTTS (experimental)")
    p.add_argument("--pronounce", default="", help="file of 'term = how to say it' lines (also env JELLYDUB_PRONUNCIATIONS)")
    p.add_argument("--llm-url", default="", help="OpenAI-compatible server: Ollama (http://127.0.0.1:11434) "
                                                 "or Speaches (which forwards to Ollama)")
    p.add_argument("--llm-model", default="", help="model name on that server, e.g. qwen2.5:7b-instruct")
    p.add_argument("--llm-api-key", default="", help="API key if the server needs one (or env JELLYDUB_LLM_API_KEY)")
    p.add_argument("--voice", default="",
                   help="kokoro: lead character's voice id / piper: .onnx path / xtts: stock speaker")
    p.add_argument("--no-voice-clone", action="store_true",
                   help="chatterbox/xtts: use a stock voice instead of cloning")
    p.add_argument("--voice-python", default="",
                   help=f"Python of the voice environment (default {DEFAULT_VOICE_PYTHON})")
    p.add_argument("--no-cast", action="store_true",
                   help="don't detect speakers (everyone shares one voice / per-line clones)")
    p.add_argument("--cast-merge", type=float, default=0.0,
                   help="how readily similar-sounding groups merge into one character: raise it "
                        "if one character is split into several voices, lower it (even below 0) "
                        "if two characters end up sharing a voice")
    p.add_argument("--max-speakers", type=int, default=10)
    p.add_argument("--ref-seconds", type=float, default=10.0,
                   help="seconds of each character's dialogue used as their voice reference")
    p.add_argument("--expressiveness", type=float, default=0.6,
                   help="0 = flat and even, 1 = follow the original acting as hard as possible")
    p.add_argument("--cfg-weight", type=float, default=0.3,
                   help="chatterbox: lower = less Japanese accent carried over, slower pacing")
    p.add_argument("--emphasis-amount", type=float, default=0.5,
                   help="how readily to lean on words where the original actor did (0..1)")
    p.add_argument("--variation", type=float, default=0.8, help="chatterbox: how much delivery varies (0.4 steady .. 1.2)")
    p.add_argument("--pace", type=float, default=1.0, help="base speaking speed for every line")
    p.add_argument("--offset-ms", type=float, default=0.0, help="shift every dubbed line; negative = earlier")
    p.add_argument("--chars-per-second", type=float, default=17.0, help="how long rewritten lines may be")
    p.add_argument("--rewrite-freedom", type=float, default=0.3, help="0 = word for word .. 1 = loose adaptation")
    p.add_argument("--no-blend", action="store_true", help="don't add room tone to the dub voices")
    p.add_argument("--room", type=float, default=0.5, help="room tone on the voices, 0 = dry .. 1")
    p.add_argument("--duck", type=float, default=0.0, help="lower the soundtrack while someone speaks, 0..1")
    p.add_argument("--bg-trim-db", type=float, default=0.0, help="turn the soundtrack up or down from its normal level")
    p.add_argument("--separate", default="none", choices=["none", "demucs"])
    p.add_argument("--demucs-model", default="htdemucs")
    p.add_argument("--max-speedup", type=float, default=1.35)
    p.add_argument("--bg-gain-db", type=float, default=None)
    p.add_argument("--dub-gain-db", type=float, default=0.0)
    p.add_argument("--bitrate", default="160k")
    p.add_argument("--track-title", default="English (AI Dub)")
    p.add_argument("--work-dir", default="", help="scratch directory (default: system temp)")
    p.add_argument("--keep-work", action="store_true")
    p.add_argument("--clip-start", type=float, default=0.0, help="preview: start here (seconds)")
    p.add_argument("--clip-seconds", type=float, default=0.0, help="preview: dub only this many seconds")
    p.add_argument("--cache-dir", default="", help="preview: keep the slow steps here, so the next preview of the "
                                                   "same scene only redoes what the settings changed")
    args = p.parse_args(argv)
    log(f"JellyDub worker {__version__}")
    if (args.asr == "speaches" or args.tts == "speaches") and not args.speaches_url:
        p.error("Speaches is selected but --speaches-url is empty (JellyDub settings → Speaches server)")

    if not os.path.isfile(args.input):
        log(f"input not found: {args.input}")
        return 2

    for name, lo, hi in (("pace", 0.5, 2.0), ("max_speedup", 1.0, 3.0), ("variation", 0.05, 2.0), ("chars_per_second", 5, 40),
                         ("ref_seconds", 2, 30), ("max_speakers", 1, 50), ("emphasis_amount", 0, 1), ("offset_ms", -5000, 5000)):
        setattr(args, name, max(lo, min(hi, getattr(args, name))))
    args.match_emphasis = args.match_emphasis and args.emphasis_amount > 0.01
    if args.subs:
        args.script_from = "subtitles"
    if (args.llm_rewrite or args.llm_direct) and not (args.llm_url and args.llm_model):
        p.error("--llm-rewrite/--llm-direct need --llm-url and --llm-model (JellyDub settings → Script)")

    stages = {"extract", "cast", "tts", "mix"}
    if not args.segments_json:
        stages.add("subtitles" if args.script_from != "whisper" else "transcribe")
        if args.script_from == "auto":
            stages.add("transcribe")          # in case no subtitles turn up; unused stages are skipped in the weights
    if args.llm_rewrite and not args.segments_json:
        stages.add("rewrite")
    if args.llm_direct:
        stages.add("direct")
    if args.separate == "demucs":
        stages.add("separate")
    progress = Progress(stages)

    if args.work_dir:
        os.makedirs(args.work_dir, exist_ok=True)
    work = tempfile.mkdtemp(prefix="jellydub-", dir=args.work_dir or None)
    vbox = None
    try:
        # 1. extract ------------------------------------------------------------
        progress.stage("extract")
        src_langs = {"ja": ["jpn", "ja"], "ko": ["kor", "ko"], "zh": ["chi", "zho", "zh"]}
        idx, lang = pick_audio_stream(args.input, src_langs.get(args.source_lang, [args.source_lang]))
        log(f"Using audio stream a:{idx} (language={lang})")
        cache = Cache(args, idx)
        clip = args.clip_seconds > 0
        orig_wav = cache.audio("orig.wav")
        if not orig_wav:
            orig_wav = os.path.join(work, "orig.wav")
            seek = ["-ss", f"{max(0.0, args.clip_start):.3f}", "-t", f"{args.clip_seconds:.3f}"] if clip else []
            run([FFMPEG, "-v", "error", "-y", *seek, "-i", args.input, "-map", f"0:a:{idx}",
                 "-ac", "2", "-ar", str(SR), "-c:a", "pcm_s16le", orig_wav])
            orig_wav = cache.keep_audio("orig.wav", orig_wav)
        duration = media_duration(orig_wav)

        background = orig_wav
        separated = False
        vocals_path = None
        if args.separate == "demucs":
            progress.stage("separate")
            background, vocals_path = cache.audio("background.wav"), cache.audio("vocals.wav")
            if not (background and vocals_path):
                background, vocals_path = separate(orig_wav, work, args)
                background = cache.keep_audio("background.wav", background)
                vocals_path = cache.keep_audio("vocals.wav", vocals_path)
            separated = True
        elif args.tts in ("chatterbox", "xtts") and not args.no_voice_clone:
            log("WARNING: cloning voices from audio that still has music and effects in it. "
                "Turn on 'Remove the Japanese voices' (Demucs) for much better voice matching.")
        # The voices we analyse and clone: isolated vocals if we have them, else the full mix.
        voice_src = decode_mono(vocals_path or orig_wav)

        # 2. transcribe + translate --------------------------------------------
        segs, brief = None, None
        script_key = cache.script_key(args) if cache.dir and not args.segments_json else ""
        cached = cache.load("script-" + script_key) if script_key else None
        if args.segments_json:
            segs = load_segments(args.segments_json)
        elif cached:
            log("Reusing the script from the last preview of this scene")
            segs, brief = [Segment(**d) for d in cached["segs"]], cached["brief"]
        elif args.script_from != "whisper":
            progress.stage("subtitles")
            segs = find_subtitle_segments(args.input, work, args.keep_honorifics, args.subs)
            if clip and segs:
                segs = crop_segments(segs, args.clip_start, args.clip_seconds)
                if not segs:
                    raise RuntimeError("nobody speaks in this part of the episode; pick another spot")
            if not segs:
                if args.script_from == "subtitles":
                    raise RuntimeError("no usable English subtitles found (looked for a sidecar file and text tracks "
                                       "inside the video). Use 'Whisper' as the script source or add an .srt/.ass file.")
                log("No English subtitles found; using Whisper's translation instead")
                segs = None
        if segs is None:
            progress.stage("transcribe")
            asr_wav = os.path.join(work, "asr.wav")
            # Whisper on separated vocals is far more accurate under music.
            src_for_asr = vocals_path if separated else orig_wav
            run([FFMPEG, "-v", "error", "-y", "-i", src_for_asr, "-ac", "1", "-ar", "16000",
                 "-c:a", "pcm_s16le", asr_wav])
            if args.asr == "speaches":
                segs = transcribe_speaches(asr_wav, args, progress, duration)
            else:
                segs = transcribe(asr_wav, args, progress, duration)
        segs = clean_segments(segs)
        if not cached:
            if (args.llm_rewrite or args.llm_direct) and segs:
                brief = build_brief(segs, args)
            if args.llm_rewrite and not args.segments_json and segs:
                progress.stage("rewrite")
                segs = adapt_script(segs, args, progress, brief)
            if script_key and segs:
                cache.save("script-" + script_key, {"segs": [asdict(s) for s in segs], "brief": brief})
        if args.srt:
            os.makedirs(os.path.dirname(os.path.abspath(args.srt)), exist_ok=True)
            write_srt(args.srt, segs)
        if not segs:
            raise RuntimeError("nobody speaks in this part of the episode; pick another spot" if clip
                               else "no speech found; nothing to dub")

        # 3. cast: who says what ------------------------------------------------
        progress.stage("cast")
        voice_py = find_voice_python(args)
        wants_helper = args.tts == "chatterbox" or not args.no_cast
        if wants_helper and voice_py:
            try:
                vbox = VoiceBox(voice_py, args.device)
            except Exception as e:
                if args.tts == "chatterbox":
                    raise
                log(f"Voice helper unavailable ({e}); continuing without speaker detection")
        elif args.tts == "chatterbox":
            raise RuntimeError("Chatterbox needs the voice environment at "
                               f"{args.voice_python or DEFAULT_VOICE_PYTHON}. Re-run install-ubuntu.sh.")
        clips, durs = write_line_clips(segs, voice_src, work)
        refs = {}
        if args.no_cast:
            log("Speaker detection off")
        elif vbox is None and not all(s.speaker for s in segs):
            log("Speaker detection skipped: voice environment not installed")
        else:
            refs = cast_speakers(segs, voice_src, clips, durs, work, args, progress, vbox)
        if args.llm_direct:
            progress.stage("direct")
            dkey = "direct-" + cache._key(script_key, [s.speaker for s in segs]) if script_key else ""
            directed = cache.load(dkey) if dkey else None
            if directed and len(directed) == len(segs):
                for s, d in zip(segs, directed):
                    s.style, s.stress = d["style"], d["stress"]
            else:
                direct_script(segs, args, progress, brief)
                if dkey:
                    cache.save(dkey, [{"style": s.style, "stress": s.stress} for s in segs])

        # 4. emotion, emphasis + speech ------------------------------------------
        emotion = apply_emotion(segs, voice_src, args)
        total_s = len(voice_src) / SR
        plans = []
        for s in segs:
            d = None
            if args.match_emphasis:
                clip = voice_src[int(max(0, s.start) * SR):int(min(total_s, s.end) * SR)]
                d = analyze_delivery(clip, amount=args.emphasis_amount)
            plans.append(plan_line(s, d, args))
        pron_text = os.environ.get("JELLYDUB_PRONUNCIATIONS", "")
        if args.pronounce and os.path.isfile(args.pronounce):
            with open(args.pronounce, encoding="utf-8") as f:
                pron_text += "\n" + f.read()
        pron = Pronouncer(pron_text, brief["terms"] if brief else ())
        if len(pron):
            log(f"Pronunciation notes: {len(pron)}")
        if args.dump_segments:
            with open(args.dump_segments, "w", encoding="utf-8") as f:
                json.dump([asdict(s) for s in segs], f, ensure_ascii=False, indent=1)
        progress.stage("tts")
        tts = TTS_BACKENDS[args.tts](args, refs, vbox)
        dub = build_dub_track(segs, tts, duration, work, args, progress, emotion, clips, plans, pron)
        dub_wav = os.path.join(work, "dub.wav")
        write_wav(dub_wav, dub)

        # 5. mix -----------------------------------------------------------------
        progress.stage("mix")
        os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)
        final_mix(background, dub_wav, args.output, args, separated)
        progress.finish()
        log(f"Wrote {args.output}")
        return 0
    except Exception as e:
        log(f"ERROR: {e}")
        return 1
    finally:
        if vbox is not None:
            vbox.close()
        if args.keep_work:
            log(f"work dir kept: {work}")
        else:
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
