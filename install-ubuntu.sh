#!/usr/bin/env bash
# =============================================================================
#  JellyDub installer for bare-metal Jellyfin on Ubuntu (built for 26.04)
#
#  What it does
#    1. Installs system packages (Python venv tools, espeak-ng, build deps)
#    2. Detects an NVIDIA GPU (optionally installs the driver)
#    3. Creates /opt/jellydub/venv with Python 3.12 (via uv) and installs:
#         faster-whisper, PyTorch (CUDA or CPU build), Kokoro TTS, Demucs 4.1
#         + optional Piper, XTTS-v2
#       and /opt/jellydub/venv-voice with Chatterbox (voice cloning with emotion,
#       and the speaker detection that gives each character one consistent voice)
#    4. Pre-downloads the Whisper and voice models into Jellyfin's data folder
#    5. Installs the .NET SDK matching your Jellyfin version, builds the plugin
#       against that exact version, and installs it into Jellyfin's plugins dir
#    6. Writes sensible plugin defaults (GPU vs CPU), restarts Jellyfin
#    7. Runs a smoke test as the jellyfin user
#
#  Usage:  sudo ./install-ubuntu.sh [options]      (run from the unzipped project folder)
#    --cpu                    Force CPU-only (smaller install, slower dubbing)
#    --install-nvidia-driver  Install the recommended NVIDIA driver if a GPU has none
#    --whisper-model NAME     large-v3 (GPU default) | medium (CPU default) | small
#    --no-demucs              Skip Demucs (vocal removal; needed for good voice matching)
#    --no-chatterbox          Skip the Chatterbox voice environment (no cloning/speaker detection)
#    --apply-recommended      Also switch existing JellyDub settings to the recommended
#                             voice setup (Chatterbox on GPU, Demucs on, speaker detection on)
#    --with-speaches          Also install Speaches (an OpenAI-compatible Whisper + Kokoro server)
#                             as a service, download its models and point JellyDub at it
#    --speaches-port N        Port for it (default 8010; it only listens on 127.0.0.1)
#    --with-ollama            Also install Ollama (a local language model server) and download a model.
#                             JellyDub uses it to rewrite subtitles as natural spoken English
#    --llm-model NAME         Model for it (default qwen2.5:7b-instruct, fits in 8 GB of GPU memory)
#    --with-piper             Also install Piper and a US-English voice
#    --with-xtts              Also install XTTS-v2 voice cloning (Coqui CPML licence:
#                             non-commercial use only; you agree to it by using this flag)
#    --all                    --with-piper --with-xtts
#    --skip-plugin            Only install the Python side; don't build/install the plugin
#    --no-restart             Don't restart Jellyfin at the end
#    -y, --yes                Don't ask questions
#  Safe to re-run: it updates what's there.
# =============================================================================
set -Eeuo pipefail

# ----------------------------------------------------------------- options
FORCE_CPU=0; INSTALL_DRIVER=0; WHISPER_MODEL=""; WITH_DEMUCS=1; WITH_PIPER=0; WITH_XTTS=0; WITH_SPEACHES=0; SPEACHES_PORT=8010; WITH_OLLAMA=0; LLM_MODEL="qwen2.5:7b-instruct"
WITH_CHATTERBOX=1; APPLY_RECOMMENDED=0
SKIP_PLUGIN=0; NO_RESTART=0; ASSUME_YES=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --cpu) FORCE_CPU=1 ;;
    --install-nvidia-driver) INSTALL_DRIVER=1 ;;
    --whisper-model) WHISPER_MODEL="${2:?--whisper-model needs a value}"; shift ;;
    --with-demucs) WITH_DEMUCS=1 ;;            # default now; kept for old command lines
    --no-demucs) WITH_DEMUCS=0 ;;
    --no-chatterbox) WITH_CHATTERBOX=0 ;;
    --apply-recommended) APPLY_RECOMMENDED=1 ;;
    --with-speaches) WITH_SPEACHES=1 ;;
    --speaches-port) SPEACHES_PORT="${2:?--speaches-port needs a value}"; shift ;;
    --with-ollama) WITH_OLLAMA=1 ;;
    --llm-model) LLM_MODEL="${2:?--llm-model needs a value}"; shift ;;
    --with-piper) WITH_PIPER=1 ;;
    --with-xtts) WITH_XTTS=1 ;;
    --all) WITH_PIPER=1; WITH_XTTS=1 ;;
    --skip-plugin) SKIP_PLUGIN=1 ;;
    --no-restart) NO_RESTART=1 ;;
    -y|--yes) ASSUME_YES=1 ;;
    -h|--help) sed -n '3,40p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Unknown option: $1 (see --help)" >&2; exit 2 ;;
  esac
  shift
done

# ----------------------------------------------------------------- helpers
BOLD=$'\e[1m'; GREEN=$'\e[32m'; YELLOW=$'\e[33m'; RED=$'\e[31m'; RESET=$'\e[0m'
step()  { echo; echo "${BOLD}==> $*${RESET}"; }
ok()    { echo "${GREEN}  ✓ $*${RESET}"; }
warn()  { echo "${YELLOW}  ! $*${RESET}"; }
die()   { echo "${RED}  ✗ $*${RESET}" >&2; exit 1; }
trap 'die "Failed at line $LINENO: $BASH_COMMAND"' ERR

ask() {  # ask "question" -> 0 for yes. Unattended (--yes or no terminal) means "no".
  [[ $ASSUME_YES -eq 1 || ! -t 0 ]] && return 1
  read -r -p "  ? $1 [y/N] " reply
  [[ "$reply" =~ ^[Yy] ]]
}

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$SCRIPT_DIR/Jellyfin.Plugin.JellyDub"
INSTALL_ROOT=/opt/jellydub
VENV="$INSTALL_ROOT/venv"
PY="$VENV/bin/python"
UV="$INSTALL_ROOT/uv-venv/bin/uv"
DOTNET_DIR="$INSTALL_ROOT/dotnet"
export UV_PYTHON_INSTALL_DIR="$INSTALL_ROOT/python"   # must be readable by the jellyfin user
export UV_CACHE_DIR="$INSTALL_ROOT/.uv-cache"
export UV_LINK_MODE=copy
export DOTNET_CLI_TELEMETRY_OPTOUT=1 DOTNET_NOLOGO=1

uvpip() { "$UV" pip install --python "$PY" "$@"; }

# with_timeout SECONDS cmd...: run a step that might stall on the network; 124 = timed out.
with_timeout() { local t=$1; shift; timeout --foreground -k 15 "$t" "$@"; }

# Hugging Face downloads: give up on a dead connection instead of waiting forever.
export HF_HUB_DOWNLOAD_TIMEOUT=60 HF_HUB_ETAG_TIMEOUT=30

# ----------------------------------------------------------------- 0. checks
step "Checking the system"
[[ $EUID -eq 0 ]] || die "Run with sudo: sudo $0 $*"
[[ "$(uname -m)" == "x86_64" ]] || warn "Only tested on x86_64; $(uname -m) may lack GPU wheels."

. /etc/os-release
if [[ "${ID:-}" != "ubuntu" ]]; then
  warn "This is ${PRETTY_NAME:-unknown}, not Ubuntu. Continuing, but apt package names may differ."
elif [[ "${VERSION_ID:-}" != "26.04" ]]; then
  warn "Built for Ubuntu 26.04; you have ${VERSION_ID}. It should still work."
else
  ok "Ubuntu ${VERSION_ID}"
fi

id jellyfin &>/dev/null || die "No 'jellyfin' user found. Is Jellyfin installed from the official repo?"
JF_USER=jellyfin
JF_GROUP="$(id -gn jellyfin)"

JELLYFIN_DATA_DIR=/var/lib/jellyfin
if [[ -f /etc/default/jellyfin ]]; then
  # shellcheck disable=SC1091
  JD="$(set +eu; . /etc/default/jellyfin >/dev/null 2>&1; echo "${JELLYFIN_DATA_DIR:-}")" || JD=""
  [[ -n "$JD" ]] && JELLYFIN_DATA_DIR="$JD"
fi
[[ -d "$JELLYFIN_DATA_DIR" ]] || die "Jellyfin data folder $JELLYFIN_DATA_DIR not found."
ok "Jellyfin data folder: $JELLYFIN_DATA_DIR"
MODELS_DIR="$JELLYFIN_DATA_DIR/jellydub-models"

JF_FFMPEG=/usr/lib/jellyfin-ffmpeg/ffmpeg
JF_FFPROBE=/usr/lib/jellyfin-ffmpeg/ffprobe
[[ -x "$JF_FFMPEG" ]] || { JF_FFMPEG="$(command -v ffmpeg || true)"; JF_FFPROBE="$(command -v ffprobe || true)"; }
[[ -n "$JF_FFMPEG" ]] || die "No ffmpeg found (expected jellyfin-ffmpeg at /usr/lib/jellyfin-ffmpeg)."
ok "ffmpeg: $JF_FFMPEG"

# Jellyfin version -> NuGet package version + .NET target
JF_VERSION="$(dpkg-query -W -f='${Version}' jellyfin-server 2>/dev/null || true)"
JF_VERSION="${JF_VERSION%%+*}"; JF_VERSION="${JF_VERSION%%-*}"
if [[ -z "$JF_VERSION" ]]; then
  JF_VERSION="$(curl -fsS --max-time 5 http://localhost:8096/System/Info/Public 2>/dev/null \
               | sed -n 's/.*"Version":"\([0-9.]*\)".*/\1/p' || true)"
fi
# Jellyfin 12+ dropped the "10." prefix and its packages say "12.4", not "12.4.0".
[[ "$JF_VERSION" =~ ^([0-9]+)\.([0-9]+)(\.([0-9]+))?$ ]] \
  || die "Couldn't detect the Jellyfin version (got '$JF_VERSION')."
JF_MAJOR="${BASH_REMATCH[1]}"; JF_MINOR="${BASH_REMATCH[2]}"; JF_PATCH="${BASH_REMATCH[4]:-0}"
JF_VERSION="$JF_MAJOR.$JF_MINOR.$JF_PATCH"          # NuGet form, e.g. 12.4.0
if (( JF_MAJOR == 10 )); then
  if   (( JF_MINOR <= 8 ));  then die "Jellyfin $JF_VERSION is too old; JellyDub needs 10.9 or newer."
  elif (( JF_MINOR <= 10 )); then JF_TFM=net8.0;  DOTNET_CHANNEL=8.0
  else                            JF_TFM=net9.0;  DOTNET_CHANNEL=9.0
  fi
elif (( JF_MAJOR == 12 )); then   JF_TFM=net10.0; DOTNET_CHANNEL=10.0
elif (( JF_MAJOR > 12 )); then    JF_TFM=net10.0; DOTNET_CHANNEL=10.0
  warn "Jellyfin $JF_VERSION is newer than this plugin was tested with (12.4); trying .NET 10."
else
  die "Unrecognised Jellyfin version $JF_VERSION."
fi
ok "Jellyfin $JF_VERSION (plugin target $JF_TFM)"

FREE_GB=$(( $(df --output=avail -k /opt | tail -1) / 1024 / 1024 ))
(( FREE_GB >= 20 )) || warn "Only ${FREE_GB} GB free on /opt; a full GPU install needs ~16 GB."

# ----------------------------------------------------------------- 1. apt
step "Installing system packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq --no-install-recommends \
  python3 python3-venv espeak-ng ca-certificates curl git pciutils libicu-dev >/dev/null
ok "python3-venv, espeak-ng, curl, git, pciutils, libicu"

# ----------------------------------------------------------------- 2. GPU
step "Looking for an NVIDIA GPU"
USE_GPU=0; GPU_CC=""
if [[ $FORCE_CPU -eq 1 ]]; then
  ok "CPU-only (--cpu)"
elif command -v nvidia-smi &>/dev/null && nvidia-smi -L &>/dev/null; then
  USE_GPU=1
  ok "$(nvidia-smi -L | head -1)"
  ok "Driver $(nvidia-smi --query-gpu=driver_version --format=csv,noheader | head -1)"
  GPU_CC="$(nvidia-smi --query-gpu=compute_cap --format=csv,noheader 2>/dev/null | head -1 | tr -d ' ')"
elif lspci | grep -qi 'vga.*nvidia\|3d.*nvidia'; then
  warn "An NVIDIA GPU is present but its driver isn't working (nvidia-smi failed)."
  if [[ $INSTALL_DRIVER -eq 1 ]] || ask "Install the recommended NVIDIA driver now? (needs a reboot)"; then
    apt-get install -y -qq ubuntu-drivers-common >/dev/null
    ubuntu-drivers install
    echo
    warn "Driver installed. Reboot, then run this script again to finish with GPU support."
    exit 0
  fi
  warn "Continuing CPU-only."
else
  ok "No NVIDIA GPU; installing the CPU version (dubbing will be slow; consider --whisper-model small)."
fi

if [[ -z "$WHISPER_MODEL" ]]; then
  WHISPER_MODEL=$([[ $USE_GPU -eq 1 ]] && echo large-v3 || echo medium)
fi
case "$WHISPER_MODEL" in
  *turbo*|distil*) die "$WHISPER_MODEL can't translate. Use large-v3, large-v2, medium or small." ;;
esac
ok "Whisper model: $WHISPER_MODEL"

# ----------------------------------------------------------------- 3. Python env
step "Creating the Python environment in $VENV"
mkdir -p "$INSTALL_ROOT"
if [[ ! -x "$UV" ]]; then
  python3 -m venv "$INSTALL_ROOT/uv-venv"
  "$INSTALL_ROOT/uv-venv/bin/pip" install -q --upgrade uv
fi
ok "uv $("$UV" --version | awk '{print $2}')"

if [[ ! -x "$PY" ]] || ! "$PY" -c 'import sys; sys.exit(0 if sys.version_info[:2]==(3,12) else 1)' 2>/dev/null; then
  rm -rf "$VENV"
  "$UV" python install 3.12 >/dev/null
  "$UV" venv -q --python 3.12 "$VENV"
fi
ok "$("$PY" --version) at $PY"

step "Installing PyTorch ($([[ $USE_GPU -eq 1 ]] && echo 'CUDA' || echo 'CPU') build) - this is the big download"
if [[ $USE_GPU -eq 1 ]]; then
  uvpip -q torch torchaudio --index-url https://download.pytorch.org/whl/cu128
else
  uvpip -q torch torchaudio --index-url https://download.pytorch.org/whl/cpu
fi
ok "torch $("$PY" -c 'import torch; print(torch.__version__)')"

step "Installing faster-whisper and Kokoro"
uvpip -q "faster-whisper>=1.1" numpy soundfile "kokoro>=0.9" pip
if [[ $USE_GPU -eq 1 ]]; then
  # CUDA 12 cuBLAS + cuDNN 9 for ctranslate2 (faster-whisper's engine)
  uvpip -q nvidia-cublas-cu12 "nvidia-cudnn-cu12==9.*"
fi
# Kokoro's English phonemizer needs this spaCy model; install it now because the
# jellyfin user can't write to the venv at runtime.
if "$PY" -c 'import en_core_web_sm' 2>/dev/null; then
  ok "spaCy English model already installed"
else
  echo "  Downloading the spaCy English model (~13 MB from GitHub)..."
  if ! with_timeout 300 "$PY" -m spacy download en_core_web_sm; then
    warn "spaCy's downloader failed or stalled; trying the direct wheel instead."
    SPACY_MINOR="$("$PY" -c 'import spacy; print(".".join(spacy.__version__.split(".")[:2]))')"
    with_timeout 300 "$UV" pip install --python "$PY" \
      "en_core_web_sm @ https://github.com/explosion/spacy-models/releases/download/en_core_web_sm-$SPACY_MINOR.0/en_core_web_sm-$SPACY_MINOR.0-py3-none-any.whl" \
      || die "Couldn't download the spaCy English model. Check that this server can reach github.com."
  fi
fi
ok "faster-whisper, Kokoro, spaCy English model"

if [[ $WITH_DEMUCS -eq 1 ]]; then
  step "Installing Demucs 4.1"
  # 4.1 dropped the old torchaudio<2.1 pin that would wreck this environment's PyTorch.
  uvpip -q "demucs>=4.1" 2>/dev/null \
    || uvpip -q "demucs @ git+https://github.com/adefossez/demucs.git@v4.1.0"
  ok "demucs"
fi

PIPER_VOICE=""
if [[ $WITH_PIPER -eq 1 ]]; then
  step "Installing Piper + a US-English voice"
  uvpip -q piper-tts
  mkdir -p "$INSTALL_ROOT/voices"
  base=https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium
  for f in en_US-lessac-medium.onnx en_US-lessac-medium.onnx.json; do
    [[ -s "$INSTALL_ROOT/voices/$f" ]] || curl -fsSL -o "$INSTALL_ROOT/voices/$f" "$base/$f"
  done
  PIPER_VOICE="$INSTALL_ROOT/voices/en_US-lessac-medium.onnx"
  ok "piper + $PIPER_VOICE"
fi

if [[ $WITH_XTTS -eq 1 ]]; then
  step "Installing XTTS-v2 (Coqui TTS)"
  warn "XTTS-v2 is under the Coqui Public Model Licence: non-commercial use only."
  uvpip -q coqui-tts
  ok "coqui-tts"
fi

VPY="$INSTALL_ROOT/venv-voice/bin/python"
if [[ $WITH_CHATTERBOX -eq 1 ]]; then
  step "Creating the voice environment (Chatterbox) in $INSTALL_ROOT/venv-voice"
  # Separate venv: Chatterbox pins torch 2.6 / transformers 5.2, which would break the main one.
  if [[ ! -x "$VPY" ]] || ! "$VPY" -c 'import sys; sys.exit(0 if sys.version_info[:2]==(3,12) else 1)' 2>/dev/null; then
    rm -rf "$INSTALL_ROOT/venv-voice"
    "$UV" venv -q --python 3.12 "$INSTALL_ROOT/venv-voice"
  fi
  TORCH_VER=2.6.0; TORCH_IDX=cpu
  if [[ $USE_GPU -eq 1 ]]; then
    TORCH_IDX=cu124
    if [[ -n "$GPU_CC" ]] && awk "BEGIN{exit !($GPU_CC >= 12.0)}"; then
      # RTX 50-series (Blackwell) needs CUDA 12.8 builds, which start at PyTorch 2.7.
      TORCH_VER=2.7.1; TORCH_IDX=cu128
      warn "RTX 50-series GPU: overriding Chatterbox's PyTorch 2.6 pin with 2.7.1 (CUDA 12.8)."
    fi
  fi
  printf 'torch==%s\ntorchaudio==%s\n' "$TORCH_VER" "$TORCH_VER" > "$INSTALL_ROOT/voice-overrides.txt"
  "$UV" pip install -q --python "$VPY" --override "$INSTALL_ROOT/voice-overrides.txt" \
    --extra-index-url "https://download.pytorch.org/whl/$TORCH_IDX" --index-strategy unsafe-best-match \
    chatterbox-tts "setuptools<81"
  # Chatterbox's watermarker (resemble-perth) silently disables itself without pkg_resources,
  # and Chatterbox then fails on every line. Make sure it really loads.
  "$VPY" -c 'import perth, sys; sys.exit(0 if perth.PerthImplicitWatermarker else 1)' 2>/dev/null \
    || { "$VPY" -c 'from perth.perth_net.perth_net_implicit.perth_watermarker import PerthImplicitWatermarker' || true
         warn "Chatterbox's watermarker doesn't load (error above); JellyDub will run without it."; }
  ok "Chatterbox $("$VPY" -c 'import importlib.metadata as m; print(m.version("chatterbox-tts"))'), torch $("$VPY" -c 'import torch; print(torch.__version__)')"
fi

SPEACHES_DIR="$INSTALL_ROOT/speaches"
SPEACHES_REF=993994f7984bf3fe9655b267448328cf66fccb42     # the version this plugin was tested with
SPEACHES_URL="http://127.0.0.1:$SPEACHES_PORT"
if [[ $WITH_SPEACHES -eq 1 ]]; then
  step "Installing Speaches (speech server) in $SPEACHES_DIR"
  [[ "$SPEACHES_PORT" =~ ^[0-9]+$ ]] || die "--speaches-port must be a number."
  if ss -ltn "sport = :$SPEACHES_PORT" 2>/dev/null | grep -q LISTEN && ! systemctl is-active --quiet jellydub-speaches; then
    die "Port $SPEACHES_PORT is already in use by another program. Pick a free one with --speaches-port."
  fi
  apt-get install -y -qq --no-install-recommends libportaudio2 ffmpeg git >/dev/null   # Speaches imports PortAudio
  if [[ ! -d "$SPEACHES_DIR/.git" ]]; then
    git clone -q https://github.com/speaches-ai/speaches.git "$SPEACHES_DIR"
  fi
  git -C "$SPEACHES_DIR" fetch -q origin "$SPEACHES_REF" 2>/dev/null || git -C "$SPEACHES_DIR" fetch -q origin
  git -C "$SPEACHES_DIR" checkout -q --force "$SPEACHES_REF"
  echo "  Installing its Python packages (PyTorch and friends, several GB; this takes a while)..."
  ( cd "$SPEACHES_DIR" && UV_PROJECT_ENVIRONMENT="$SPEACHES_DIR/.venv" with_timeout 3600 "$UV" sync -q --frozen --no-dev --python 3.12 ) \
    || die "Installing Speaches' Python packages failed (output above)."
  # ctranslate2 4.5 asks for an executable stack, which current kernels/glibc refuse to load.
  python3 "$SCRIPT_DIR/fix-execstack.py" "$SPEACHES_DIR/.venv/lib"
  ok "Speaches installed (commit ${SPEACHES_REF:0:8})"
fi

rm -rf "$UV_CACHE_DIR"          # several GB of downloaded wheels, no longer needed
chmod -R a+rX "$INSTALL_ROOT"

# ----------------------------------------------------------------- 4. models + service env
step "Downloading models into $MODELS_DIR"
mkdir -p "$MODELS_DIR"
export HF_HOME="$MODELS_DIR/huggingface" TORCH_HOME="$MODELS_DIR/torch" \
       TTS_HOME="$MODELS_DIR/tts" COQUI_TOS_AGREED=1

"$PY" - "$WHISPER_MODEL" <<'PYEOF'
import sys
from faster_whisper import download_model
print("  Whisper:", download_model(sys.argv[1]))
PYEOF

# Kokoro: fetch the model and every voice the worker can pick (~330 MB + 8 MB), with progress bars.
cat > "$INSTALL_ROOT/kokoro_fetch.py" <<'PYEOF'
from huggingface_hub import hf_hub_download
voices = ["af_heart", "af_bella", "af_nicole", "af_aoede", "af_kore", "af_sarah", "af_nova", "af_sky",
          "am_michael", "am_fenrir", "am_puck", "am_adam", "am_echo", "am_eric", "am_liam", "am_onyx"]
files = ["config.json", "kokoro-v1_0.pth"] + [f"voices/{v}.pt" for v in voices]
for i, f in enumerate(files, 1):
    print(f"  Kokoro file {i}/{len(files)}: {f}", flush=True)
    hf_hub_download("hexgrad/Kokoro-82M", f)
PYEOF
if ! with_timeout 1200 "$PY" "$INSTALL_ROOT/kokoro_fetch.py"; then
  warn "Kokoro download failed or stalled; retrying with the plain HTTP downloader (no Xet)."
  HF_HUB_DISABLE_XET=1 with_timeout 1200 "$PY" "$INSTALL_ROOT/kokoro_fetch.py" \
    || die "Couldn't download Kokoro from huggingface.co. Check this server's internet/DNS, then re-run."
fi
# Load test with the network switched off, so a slow connection can't hang it.
echo "  Loading Kokoro (first load can take a minute)..."
if ! HF_HUB_OFFLINE=1 with_timeout 600 "$PY" - <<'PYEOF'
import warnings; warnings.filterwarnings("ignore")
from kokoro import KPipeline
p = KPipeline(lang_code="a", repo_id="hexgrad/Kokoro-82M")
for _ in p("Model download test.", voice="af_heart"):
    pass
print("  Kokoro: ready (voice af_heart)")
PYEOF
then
  die "Kokoro didn't load within 10 minutes (see the output above)."
fi

if [[ $WITH_XTTS -eq 1 ]]; then
  "$PY" -c 'from TTS.api import TTS; TTS("tts_models/multilingual/multi-dataset/xtts_v2"); print("  XTTS-v2: ready")'
fi
if [[ $WITH_DEMUCS -eq 1 ]]; then
  "$PY" -c 'from demucs.pretrained import get_model; get_model("htdemucs"); print("  Demucs htdemucs: ready")'
fi
if [[ $WITH_CHATTERBOX -eq 1 ]]; then
  "$VPY" - <<'PYEOF2'
from huggingface_hub import hf_hub_download
for f in ["ve.safetensors", "t3_cfg.safetensors", "s3gen.safetensors", "tokenizer.json", "conds.pt"]:
    hf_hub_download(repo_id="ResembleAI/chatterbox", filename=f)
print("  Chatterbox: ready")
PYEOF2
fi
chown -R "$JF_USER:$JF_GROUP" "$MODELS_DIR"
ok "Models stored in $MODELS_DIR (owned by $JF_USER)"

# Tell Jellyfin (and so the worker it launches) where the models live.
mkdir -p /etc/systemd/system/jellyfin.service.d
cat > /etc/systemd/system/jellyfin.service.d/jellydub.conf <<EOF
# Added by the JellyDub installer
[Service]
Environment="HF_HOME=$MODELS_DIR/huggingface"
Environment="TORCH_HOME=$MODELS_DIR/torch"
Environment="TTS_HOME=$MODELS_DIR/tts"
Environment="HF_HUB_DOWNLOAD_TIMEOUT=60"
Environment="HF_HUB_ETAG_TIMEOUT=30"
EOF
if [[ $WITH_XTTS -eq 1 ]]; then
  echo 'Environment="COQUI_TOS_AGREED=1"' >> /etc/systemd/system/jellyfin.service.d/jellydub.conf
fi
systemctl daemon-reload
ok "systemd drop-in: /etc/systemd/system/jellyfin.service.d/jellydub.conf"

OLLAMA_URL="http://127.0.0.1:11434"
if [[ $WITH_OLLAMA -eq 1 ]]; then
  step "Installing Ollama and the model $LLM_MODEL"
  if ! command -v ollama >/dev/null 2>&1; then
    apt-get install -y -qq --no-install-recommends zstd >/dev/null      # its installer unpacks a .zst archive
    curl -fsSL --max-time 120 https://ollama.com/install.sh -o "$INSTALL_ROOT/ollama-install.sh" \
      || die "Couldn't download Ollama's installer from ollama.com."
    with_timeout 3600 sh "$INSTALL_ROOT/ollama-install.sh" >/dev/null 2>&1 \
      || die "Ollama's installer failed. Try it by hand: sh $INSTALL_ROOT/ollama-install.sh"
  fi
  # Give the video memory back soon after each rewrite so the voice engine can have it.
  mkdir -p /etc/systemd/system/ollama.service.d
  cat > /etc/systemd/system/ollama.service.d/jellydub.conf <<OLLEOF
# Added by the JellyDub installer
[Service]
Environment="OLLAMA_KEEP_ALIVE=30s"
Environment="OLLAMA_CONTEXT_LENGTH=8192"
OLLEOF
  systemctl daemon-reload
  systemctl enable -q ollama 2>/dev/null || true
  systemctl restart ollama
  for _ in $(seq 1 30); do
    curl -fsS --max-time 2 "$OLLAMA_URL/api/version" >/dev/null 2>&1 && break
    sleep 2
  done
  curl -fsS --max-time 2 "$OLLAMA_URL/api/version" >/dev/null 2>&1 \
    || { journalctl -u ollama -n 20 --no-pager >&2 || true; die "Ollama didn't start (log above)."; }
  echo "  Downloading $LLM_MODEL (a few GB)..."
  with_timeout 3600 ollama pull "$LLM_MODEL" || die "Couldn't download the model $LLM_MODEL."
  ok "Ollama running on $OLLAMA_URL with $LLM_MODEL"
fi

if [[ $WITH_SPEACHES -eq 1 ]]; then
  step "Starting the Speaches service"
  # ctranslate2 and onnxruntime find CUDA through the pip-installed NVIDIA libraries.
  NV_LIBS="$(find "$SPEACHES_DIR/.venv/lib" -path '*site-packages/nvidia/*/lib' -type d 2>/dev/null | paste -sd: - || true)"
  cat > /etc/systemd/system/jellydub-speaches.service <<SVCEOF
[Unit]
Description=Speaches speech server (used by JellyDub)
After=network-online.target

[Service]
User=$JF_USER
Group=$JF_GROUP
WorkingDirectory=$SPEACHES_DIR
Environment=HF_HOME=$MODELS_DIR/huggingface
Environment=ENABLE_UI=false
Environment=STT_MODEL_TTL=300
Environment=TTS_MODEL_TTL=300
Environment=DO_NOT_TRACK=1
Environment=CHAT_COMPLETION_BASE_URL=$OLLAMA_URL/v1
Environment=LD_LIBRARY_PATH=$NV_LIBS
ExecStart=$SPEACHES_DIR/.venv/bin/uvicorn --factory speaches.main:create_app --host 127.0.0.1 --port $SPEACHES_PORT
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
SVCEOF
  systemctl daemon-reload
  systemctl enable -q jellydub-speaches
  systemctl restart jellydub-speaches
  echo "  Waiting for it to start..."
  for _ in $(seq 1 90); do
    curl -fsS --max-time 2 "$SPEACHES_URL/health" >/dev/null 2>&1 && break
    sleep 2
  done
  if ! curl -fsS --max-time 2 "$SPEACHES_URL/health" >/dev/null 2>&1; then
    systemctl stop jellydub-speaches 2>/dev/null || true
    journalctl -u jellydub-speaches -n 30 --no-pager >&2 || true
    die "Speaches didn't start (log above)."
  fi
  ok "Speaches is running on $SPEACHES_URL (service: jellydub-speaches)"

  SPEACHES_STT="Systran/faster-whisper-$WHISPER_MODEL"
  SPEACHES_TTS="speaches-ai/Kokoro-82M-v1.0-ONNX"
  for m in "$SPEACHES_STT" "$SPEACHES_TTS"; do
    echo "  Downloading $m into Speaches (a few minutes)..."
    code="$(curl -sS -o /dev/null -w '%{http_code}' --max-time 3600 -X POST "$SPEACHES_URL/v1/models/$m" || true)"
    [[ "$code" == 200 || "$code" == 201 ]] \
      || die "Speaches couldn't download $m (HTTP $code). See: journalctl -u jellydub-speaches"
  done
  ok "Models ready in Speaches: $SPEACHES_STT, $SPEACHES_TTS"
fi

# ----------------------------------------------------------------- 5. build + install plugin
PLUGIN_DIR=""
if [[ $SKIP_PLUGIN -eq 0 ]]; then
  [[ -f "$PROJECT_DIR/Jellyfin.Plugin.JellyDub.csproj" ]] \
    || die "Plugin source not found at $PROJECT_DIR. Run this script from the unzipped project folder."

  step "Installing the .NET $DOTNET_CHANNEL SDK (to $DOTNET_DIR)"
  if ! "$DOTNET_DIR/dotnet" --list-sdks 2>/dev/null | grep -q "^${DOTNET_CHANNEL%.0}\."; then
    curl -fsSL https://dot.net/v1/dotnet-install.sh -o "$INSTALL_ROOT/dotnet-install.sh"
    bash "$INSTALL_ROOT/dotnet-install.sh" --channel "$DOTNET_CHANNEL" --install-dir "$DOTNET_DIR" >/dev/null
  fi
  ok "dotnet SDK $("$DOTNET_DIR/dotnet" --list-sdks | tail -1 | awk '{print $1}')"

  step "Building JellyDub against Jellyfin $JF_VERSION"
  BUILD_DIR="$(mktemp -d)"
  cp -r "$PROJECT_DIR" "$BUILD_DIR/src"
  build() {
    "$DOTNET_DIR/dotnet" publish "$BUILD_DIR/src/Jellyfin.Plugin.JellyDub.csproj" -c Release \
      -o "$BUILD_DIR/out" -p:JellyfinVersion="$1" -p:JellyfinTfm="$JF_TFM" --nologo -v minimal \
      | grep -E "error|warning CS8|Build succeeded" || true
    [[ -f "$BUILD_DIR/out/Jellyfin.Plugin.JellyDub.dll" ]]
  }
  if ! build "$JF_VERSION"; then
    warn "Jellyfin.Controller $JF_VERSION isn't on NuGet; retrying with $JF_MAJOR.$JF_MINOR.*"
    build "$JF_MAJOR.$JF_MINOR.*"
  fi
  [[ -f "$BUILD_DIR/out/Jellyfin.Plugin.JellyDub.dll" ]] || die "Build produced no DLL."
  ok "Built Jellyfin.Plugin.JellyDub.dll"

  step "Installing the plugin"
  PLUGINS="$JELLYFIN_DATA_DIR/plugins"
  # The version lives in the .csproj only; bump it there (by 0.1 per release).
  PLUGIN_VERSION="$(sed -n 's:.*<AssemblyVersion>\(.*\)</AssemblyVersion>.*:\1:p' "$PROJECT_DIR/Jellyfin.Plugin.JellyDub.csproj")"
  [[ -n "$PLUGIN_VERSION" ]] || die "Couldn't read the plugin version from the .csproj."
  PLUGIN_DIR="$PLUGINS/JellyDub_$PLUGIN_VERSION"
  mkdir -p "$PLUGINS"
  find "$PLUGINS" -maxdepth 1 -type d -name 'JellyDub_*' -exec rm -rf {} +
  mkdir -p "$PLUGIN_DIR"
  cp "$BUILD_DIR/out/Jellyfin.Plugin.JellyDub.dll" "$PLUGIN_DIR/"
  cat > "$PLUGIN_DIR/meta.json" <<EOF
{
  "category": "General",
  "changelog": "2.1: word emphasis, story-aware direction, pronunciation notes. 2.0: test buttons send keys in the request body and refuse link-local addresses. 1.9: subtitles as the script, language-model rewrite (Ollama/Speaches). 1.8: fix series pages hanging (item-page button off by default). 1.7: Plugin Pages sidebar page off by default. 1.6: fix Speaches failing to start on new kernels. 1.5: Speaches support, working manual dubbing, item-page button and Plugin Pages sidebar page",
  "description": "Generates AI English dub audio tracks for anime with Whisper and text-to-speech.",
  "guid": "6b0f5f8e-2a8c-4d4e-9c3f-5d1a7e2b9c41",
  "name": "JellyDub",
  "overview": "AI English dubs for anime",
  "owner": "local",
  "targetAbi": "$JF_VERSION.0",
  "timestamp": "$(date -u +%Y-%m-%dT%H:%M:%SZ)",
  "version": "$PLUGIN_VERSION",
  "status": "Active",
  "autoUpdate": false,
  "assemblies": []
}
EOF
  rm -rf "$BUILD_DIR"

  # First-time defaults; an existing config (your saved settings) is left alone.
  CONF_DIR="$PLUGINS/configurations"
  CONF="$CONF_DIR/Jellyfin.Plugin.JellyDub.xml"
  mkdir -p "$CONF_DIR"
  if [[ ! -f "$CONF" ]]; then
    TTS_ENGINE=$([[ $USE_GPU -eq 1 && $WITH_CHATTERBOX -eq 1 ]] && echo chatterbox || echo kokoro); VOICE=af_heart
    cat > "$CONF" <<EOF
<?xml version="1.0" encoding="utf-8"?>
<PluginConfiguration xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xmlns:xsd="http://www.w3.org/2001/XMLSchema">
  <PythonPath>$PY</PythonPath>
  <WhisperModel>$WHISPER_MODEL</WhisperModel>
  <Device>$([[ $USE_GPU -eq 1 ]] && echo cuda || echo cpu)</Device>
  <TtsEngine>$TTS_ENGINE</TtsEngine>
  <Voice>$VOICE</Voice>
  <SeparateVocals>$([[ $WITH_DEMUCS -eq 1 ]] && echo true || echo false)</SeparateVocals>
  <CastVoices>true</CastVoices>
</PluginConfiguration>
EOF
    ok "Default settings written ($CONF)"
  elif [[ $APPLY_RECOMMENDED -eq 1 ]]; then
    REC_ENGINE=$([[ $USE_GPU -eq 1 && $WITH_CHATTERBOX -eq 1 ]] && echo chatterbox || echo kokoro)
    python3 - "$CONF" "$REC_ENGINE" "$([[ $WITH_DEMUCS -eq 1 ]] && echo true || echo false)" "$VPY" <<'PYEOF3'
import sys, xml.etree.ElementTree as ET
path, engine, separate, vpy = sys.argv[1:5]
ET.register_namespace("xsi", "http://www.w3.org/2001/XMLSchema-instance")
ET.register_namespace("xsd", "http://www.w3.org/2001/XMLSchema")
tree = ET.parse(path); root = tree.getroot()
for key, val in {"TtsEngine": engine, "SeparateVocals": separate, "CastVoices": "true",
                 "CloneVoices": "true", "VoicePythonPath": vpy}.items():
    el = root.find(key)
    if el is None:
        el = ET.SubElement(root, key)
    el.text = val
tree.write(path, encoding="utf-8", xml_declaration=True)
print(f"  engine={engine}, remove Japanese voices={separate}, speaker detection=on")
PYEOF3
    ok "Switched your existing settings to the recommended voice setup"
  else
    warn "Keeping your existing settings in $CONF"
    warn "For the new voice features, pick 'Chatterbox' and tick 'Remove the Japanese voices' in"
    warn "Dashboard → Plugins → JellyDub, or re-run this script with --apply-recommended."
  fi
  if [[ $WITH_SPEACHES -eq 1 ]]; then
    python3 - "$CONF" "$SPEACHES_URL" "$SPEACHES_STT" "$SPEACHES_TTS" <<'PYEOF4'
import sys, xml.etree.ElementTree as ET
path, url, stt, tts = sys.argv[1:5]
ET.register_namespace("xsi", "http://www.w3.org/2001/XMLSchema-instance")
ET.register_namespace("xsd", "http://www.w3.org/2001/XMLSchema")
tree = ET.parse(path); root = tree.getroot()
for key, val in {"TranscribeWith": "speaches", "TtsEngine": "speaches", "SpeachesUrl": url,
                 "SpeachesSttModel": stt, "SpeachesTtsModel": tts}.items():
    el = root.find(key)
    if el is None:
        el = ET.SubElement(root, key)
    el.text = val
tree.write(path, encoding="utf-8", xml_declaration=True)
PYEOF4
    ok "JellyDub now transcribes and speaks through Speaches ($SPEACHES_URL)"
  fi
  if [[ $WITH_OLLAMA -eq 1 ]]; then
    python3 - "$CONF" "$LLM_MODEL" <<'PYEOF5'
import sys, xml.etree.ElementTree as ET
path, model = sys.argv[1:3]
ET.register_namespace("xsi", "http://www.w3.org/2001/XMLSchema-instance")
ET.register_namespace("xsd", "http://www.w3.org/2001/XMLSchema")
tree = ET.parse(path); root = tree.getroot()
for key, val in {"LlmBackend": "ollama", "LlmModel": model, "ScriptFrom": "auto"}.items():
    el = root.find(key)
    if el is None:
        el = ET.SubElement(root, key)
    el.text = val
tree.write(path, encoding="utf-8", xml_declaration=True)
PYEOF5
    ok "JellyDub now uses English subtitles when it finds them, and rewrites lines with $LLM_MODEL"
  fi
  chown -R "$JF_USER:$JF_GROUP" "$PLUGIN_DIR" "$CONF_DIR"
  ok "Installed to $PLUGIN_DIR"
fi

# ----------------------------------------------------------------- 6. smoke test (as jellyfin)
step "Testing as the $JF_USER user"
TEST_DIR="$(mktemp -d)"; chown "$JF_USER:$JF_GROUP" "$TEST_DIR"
WORKER="$PROJECT_DIR/Worker/jellydub.py"
cp "$WORKER" "$TEST_DIR/jellydub.py"; cp "$PROJECT_DIR/Worker/voicebox.py" "$TEST_DIR/voicebox.py"
chmod a+r "$TEST_DIR/jellydub.py" "$TEST_DIR/voicebox.py"
as_jf() {
  sudo -u "$JF_USER" env HOME="$JELLYFIN_DATA_DIR" HF_HOME="$HF_HOME" TORCH_HOME="$TORCH_HOME" \
    TTS_HOME="$TTS_HOME" JELLYDUB_FFMPEG="$JF_FFMPEG" JELLYDUB_FFPROBE="$JF_FFPROBE" \
    HF_HUB_OFFLINE=1 PYTHONUNBUFFERED=1 "$@"     # all models were downloaded above
}
# run_worker SECONDS LOG OUTPUT args...: run the worker as jellyfin, show its stages live,
# and on failure or a stall print the end of its log.
run_worker() {
  local secs=$1 log=$2 out=$3; shift 3
  if ! as_jf timeout -k 15 "$secs" "$PY" "$TEST_DIR/jellydub.py" --output "$out" "$@" </dev/null 2>&1 \
       | tee "$log" | grep --line-buffered '^JELLYDUB_STAGE' | sed -u 's/^JELLYDUB_STAGE /    stage: /' \
     || [[ ! -s "$out" ]]; then
    echo "  --- last lines of the worker log ---" >&2
    grep -v '^JELLYDUB_' "$log" | tail -25 >&2
    local last; last="$(grep '^JELLYDUB_STAGE' "$log" | tail -1 | cut -d' ' -f2)"
    [[ -n "$last" ]] && warn "Last stage reached: $last"
    return 1
  fi
}

# a) Whisper loads (and on GPU, actually runs on CUDA)
DEVICE=$([[ $USE_GPU -eq 1 ]] && echo cuda || echo cpu)
"$JF_FFMPEG" -nostdin -v error -y -f lavfi -i "anoisesrc=d=3:a=0.01" -ar 16000 -ac 1 -c:a pcm_s16le "$TEST_DIR/silence.wav"
chown "$JF_USER" "$TEST_DIR/silence.wav"
as_jf "$PY" - "$TEST_DIR" "$WHISPER_MODEL" "$DEVICE" <<'PYEOF'
import sys
sys.path.insert(0, sys.argv[1])
import jellydub
if sys.argv[3] == "cuda":
    jellydub.preload_cuda_libs()
from faster_whisper import WhisperModel
m = WhisperModel(sys.argv[2], device=sys.argv[3],
                 compute_type="float16" if sys.argv[3] == "cuda" else "int8")
# Same path the worker uses: ffmpeg-decoded samples, not faster-whisper's PyAV decoder.
audio = jellydub.read_wav_mono(sys.argv[1] + "/silence.wav")
segs, info = m.transcribe(audio, task="translate", language="ja")
list(segs)
print(f"  Whisper {sys.argv[2]} runs on {sys.argv[3]}")
PYEOF
ok "Whisper OK"

# b) Kokoro + mixing end to end on a tiny fake episode
"$JF_FFMPEG" -nostdin -v error -y -f lavfi -i "color=c=black:s=160x90:d=8" \
  -f lavfi -i "sine=frequency=330:duration=8" -map 0:v -map 1:a -c:v libx264 -preset ultrafast \
  -c:a aac -metadata:s:a:0 language=jpn "$TEST_DIR/Test S01E01.mkv"
cat > "$TEST_DIR/lines.json" <<'EOF'
[{"start": 1.0, "end": 3.5, "text": "Hello! JellyDub is installed and working."},
 {"start": 4.5, "end": 7.0, "text": "Enjoy your dubbed anime."}]
EOF
chown -R "$JF_USER:$JF_GROUP" "$TEST_DIR"
run_worker 900 "$TEST_DIR/kokoro.log" "$TEST_DIR/Test S01E01.English AI Dub.en.mka" \
  --input "$TEST_DIR/Test S01E01.mkv" --segments-json "$TEST_DIR/lines.json" \
  --tts kokoro --voice af_heart --device "$DEVICE" --work-dir "$TEST_DIR" --no-cast \
  || die "Kokoro test failed or took over 15 minutes (log above)."
SAMPLE=/tmp/jellydub-test-dub.mka
cp "$TEST_DIR/Test S01E01.English AI Dub.en.mka" "$SAMPLE"; chmod a+r "$SAMPLE"
ok "Kokoro voice + mixing OK (sample: $SAMPLE)"

# c) Voice environment: speaker detection + Chatterbox cloning the Kokoro voice from (b)
if [[ $WITH_CHATTERBOX -eq 1 ]]; then
  [[ $USE_GPU -eq 1 ]] || warn "Chatterbox on CPU is slow; this test can take a few minutes."
  "$JF_FFMPEG" -nostdin -v error -y -i "$SAMPLE" -map 0:a:0 -c copy -metadata:s:a:0 language=jpn "$TEST_DIR/Clone S01E01.mka"
  chown -R "$JF_USER:$JF_GROUP" "$TEST_DIR"
  run_worker 1800 "$TEST_DIR/voice.log" "$TEST_DIR/Clone S01E01.English AI Dub.en.mka" \
    --input "$TEST_DIR/Clone S01E01.mka" --segments-json "$TEST_DIR/lines.json" \
    --tts chatterbox --voice-python "$VPY" --device "$DEVICE" --work-dir "$TEST_DIR" \
    || die "Chatterbox voice test failed or stalled (log above)."
  SAMPLE2=/tmp/jellydub-test-clone.mka
  cp "$TEST_DIR/Clone S01E01.English AI Dub.en.mka" "$SAMPLE2"; chmod a+r "$SAMPLE2"
  ok "Speaker detection + Chatterbox cloning OK (sample: $SAMPLE2)"
fi

# d) Speaches: translate + speak through its API
if [[ $WITH_SPEACHES -eq 1 ]]; then
  code="$(curl -sS -o "$TEST_DIR/sp.json" -w '%{http_code}' --max-time 600 \
    -F model="$SPEACHES_STT" -F response_format=verbose_json -F file=@"$TEST_DIR/silence.wav" \
    "$SPEACHES_URL/v1/audio/translations" || true)"
  [[ "$code" == 200 ]] || { cat "$TEST_DIR/sp.json" >&2 2>/dev/null; die "Speaches transcription test failed (HTTP $code)."; }
  ok "Speaches speech recognition OK"
  chown -R "$JF_USER:$JF_GROUP" "$TEST_DIR"
  run_worker 600 "$TEST_DIR/speaches.log" "$TEST_DIR/Speaches S01E01.English AI Dub.en.mka" \
    --input "$TEST_DIR/Test S01E01.mkv" --segments-json "$TEST_DIR/lines.json" \
    --tts speaches --voice af_heart --speaches-url "$SPEACHES_URL" --speaches-tts-model "$SPEACHES_TTS" \
    --device "$DEVICE" --work-dir "$TEST_DIR" --no-cast \
    || die "Speaches voice test failed (log above)."
  ok "Speaches voices + mixing OK"
fi
# e) language model: ask it for a rewrite, the way the worker does
if [[ $WITH_OLLAMA -eq 1 ]]; then
  reply="$(curl -sS --max-time 600 "$OLLAMA_URL/v1/chat/completions" -H 'Content-Type: application/json' \
    -d "$(python3 -c 'import json,sys; print(json.dumps({"model": sys.argv[1], "temperature": 0, "stream": False, "messages": [{"role": "user", "content": "Rewrite as natural spoken English dialogue, one short line: I shall be going to the station now, Tanaka."}]}))' "$LLM_MODEL")" || true)"
  text="$(printf '%s' "$reply" | python3 -c 'import json,sys; print(json.load(sys.stdin)["choices"][0]["message"]["content"].strip())' 2>/dev/null || true)"
  [[ -n "$text" ]] || { echo "$reply" | head -c 400 >&2; die "The language model $LLM_MODEL didn't answer (reply above)."; }
  ok "Language model OK: \"$text\""
fi
rm -rf "$TEST_DIR"

# ----------------------------------------------------------------- 7. restart
if [[ $SKIP_PLUGIN -eq 0 && $NO_RESTART -eq 0 ]]; then
  step "Restarting Jellyfin"
  systemctl restart jellyfin
  for _ in $(seq 1 30); do
    curl -fsS --max-time 2 http://localhost:8096/System/Info/Public >/dev/null 2>&1 && break
    sleep 2
  done
  ok "Jellyfin restarted"
fi

# ----------------------------------------------------------------- done
cat <<EOF

${GREEN}${BOLD}JellyDub is installed.${RESET}

  Python env     $VENV
  Models         $MODELS_DIR
  Whisper        $WHISPER_MODEL on $([[ $USE_GPU -eq 1 ]] && echo GPU || echo CPU)
  Voice engines  $([[ $WITH_CHATTERBOX -eq 1 ]] && echo "chatterbox, ")kokoro$([[ $WITH_PIPER -eq 1 ]] && echo ", piper ($PIPER_VOICE)")$([[ $WITH_XTTS -eq 1 ]] && echo ", xtts")$([[ $WITH_DEMUCS -eq 1 ]] && echo "  +demucs")
  Ollama         $([[ $WITH_OLLAMA -eq 1 ]] && echo "$OLLAMA_URL, $LLM_MODEL" || echo "not installed (add --with-ollama)")
  Speaches       $([[ $WITH_SPEACHES -eq 1 ]] && echo "$SPEACHES_URL (service: jellydub-speaches)" || echo "not installed (add --with-speaches)")
  Plugin         ${PLUGIN_DIR:-not installed (--skip-plugin)}
  Test sample    $SAMPLE  (play it to hear the voice)

Next:
  1. Open Jellyfin → Dashboard → Plugins → JellyDub
  2. Put your anime library's name under "Anime libraries" and save
  3. Search for one episode and click "Dub" to try it
     (for the Dub button on item pages and the JellyDub sidebar page, install the
      "File Transformation" and "Plugin Pages" plugins from the same Jellyfin repository
      that provides them, then restart Jellyfin)

To update later: unzip the new version and run this script again.
EOF
