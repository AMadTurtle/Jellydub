#!/usr/bin/env python3
"""
JellyDub voice helper. Runs inside its own venv (/opt/jellydub/venv-voice) because
Chatterbox pins PyTorch/transformers versions that clash with the main worker's packages.

Speaks JSON lines: one request per line on stdin, one reply per line on the protocol pipe.
  {"cmd": "embed", "wavs": [path, ...]}                 -> {"embeds": [[...256 floats] | null, ...]}
  {"cmd": "voice", "id": "spk0", "ref": path}            -> {"ok": true}
  {"cmd": "synth", "voice": "spk0", "text": "...", "out": path,
   "exaggeration": 0.6, "cfg_weight": 0.3, "temperature": 0.8}   -> {"ok": true, "sr": 24000}
  {"cmd": "quit"}
Every reply carries "error" instead when something goes wrong.

Model weights download on first use into HF_HOME. The voice encoder (~6 MB) loads on its own,
so speaker detection works even when only Kokoro is used for speech.
"""
import json
import os
import sys
import wave

# Keep the protocol channel clean: libraries print to stdout, so move fd 1 to stderr and
# answer on a private duplicate of the original stdout.
_proto = os.fdopen(os.dup(1), "w", buffering=1)
os.dup2(2, 1)
sys.stdout = sys.stderr

import numpy as np  # noqa: E402
import torch  # noqa: E402

REPO = "ResembleAI/chatterbox"
DEVICE = os.environ.get("JELLYDUB_VOICE_DEVICE", "auto")
if DEVICE == "auto":
    DEVICE = "cuda" if torch.cuda.is_available() else "cpu"

_ve = None
_tts = None
_voices = {}


def reply(obj):
    _proto.write(json.dumps(obj) + "\n")
    _proto.flush()


def read_wav(path, sr):
    import librosa
    wav, _ = librosa.load(path, sr=sr, mono=True)
    return wav.astype(np.float32)


def write_wav(path, samples, sr):
    pcm = (np.clip(samples, -1.0, 1.0) * 32767.0).astype("<i2")
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm.tobytes())


def voice_encoder():
    global _ve
    if _ve is None:
        if _tts is not None:
            _ve = _tts.ve
        else:
            from huggingface_hub import hf_hub_download
            from safetensors.torch import load_file
            from chatterbox.models.voice_encoder import VoiceEncoder
            _ve = VoiceEncoder()
            _ve.load_state_dict(load_file(hf_hub_download(repo_id=REPO, filename="ve.safetensors")))
            _ve.to(DEVICE).eval()
    return _ve


def ensure_watermarker():
    """Chatterbox builds perth.PerthImplicitWatermarker(). resemble-perth sets that to None when
    its real implementation fails to import (most often: no setuptools/pkg_resources), which
    surfaces as "'NoneType' object is not callable". Find out why, and fall back if needed."""
    import perth
    if getattr(perth, "PerthImplicitWatermarker", None) is not None:
        return
    try:
        from perth.perth_net.perth_net_implicit.perth_watermarker import PerthImplicitWatermarker
        perth.PerthImplicitWatermarker = PerthImplicitWatermarker
        return
    except Exception as e:
        why = f"{type(e).__name__}: {e}"
    print(f"WARNING: Chatterbox's audio watermarker (resemble-perth) can't load ({why}); "
          "continuing without the watermark. Re-run install-ubuntu.sh to fix it.", file=sys.stderr)

    class NoWatermark:
        def apply_watermark(self, wav, sample_rate=None, **kw):
            return wav

    perth.PerthImplicitWatermarker = getattr(perth, "DummyWatermarker", None) or NoWatermark


def tts():
    global _tts
    if _tts is None:
        ensure_watermarker()
        from chatterbox.tts import ChatterboxTTS
        _tts = ChatterboxTTS.from_pretrained(device=DEVICE)
        if _tts.conds is not None:
            _voices["default"] = _tts.conds
    return _tts


def cmd_embed(req):
    ve = voice_encoder()
    out = []
    min_len = int(1.7 * 16000)  # the encoder works on 1.6 s windows
    for path in req["wavs"]:
        try:
            wav = read_wav(path, 16000)
            if len(wav) < 1600:
                out.append(None)
                continue
            if len(wav) < min_len:  # loop short lines; keeps the timbre, fills the window
                wav = np.tile(wav, int(np.ceil(min_len / len(wav))))[:min_len]
            emb = ve.embeds_from_wavs([wav], sample_rate=16000, trim_top_db=None)[0]
            emb = emb / (np.linalg.norm(emb) + 1e-9)
            out.append([round(float(x), 5) for x in emb])
        except Exception as e:  # one bad clip shouldn't sink the episode
            print(f"embed failed for {path}: {e}", file=sys.stderr)
            out.append(None)
    return {"embeds": out}


def cmd_voice(req):
    model = tts()
    model.prepare_conditionals(req["ref"], exaggeration=float(req.get("exaggeration", 0.5)))
    _voices[req["id"]] = model.conds
    return {"ok": True}


def cmd_synth(req):
    model = tts()
    vid = req.get("voice") or "default"
    if vid not in _voices:
        vid = "default"
    model.conds = _voices[vid]
    wav = model.generate(
        req["text"],
        exaggeration=float(req.get("exaggeration", 0.5)),
        cfg_weight=float(req.get("cfg_weight", 0.3)),
        temperature=float(req.get("temperature", 0.8)),
    )
    _voices[vid] = model.conds  # generate() may swap in a new emotion setting
    samples = wav.squeeze(0).float().cpu().numpy()
    if not np.isfinite(samples).all():
        raise RuntimeError("Chatterbox produced invalid audio (NaN/inf)")
    if samples.size == 0 or float(np.max(np.abs(samples))) < 1e-3:
        raise RuntimeError("Chatterbox produced silence for this line")
    write_wav(req["out"], samples, model.sr)
    return {"ok": True, "sr": model.sr}


HANDLERS = {"embed": cmd_embed, "voice": cmd_voice, "synth": cmd_synth}


def main():
    print(f"voicebox ready on {DEVICE}", file=sys.stderr)
    reply({"ready": True, "device": DEVICE})
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            if req.get("cmd") == "quit":
                reply({"ok": True})
                break
            reply(HANDLERS[req["cmd"]](req))
        except Exception as e:
            reply({"error": f"{type(e).__name__}: {e}"})


if __name__ == "__main__":
    main()
