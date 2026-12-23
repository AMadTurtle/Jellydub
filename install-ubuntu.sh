#!/usr/bin/env bash
# =============================================================================
#  JellyDub installer for a Jellyfin server on Ubuntu (not Docker).
#
#    sudo ./install-ubuntu.sh            opens the setup screen
#    sudo ./install-ubuntu.sh --help     every option
#
#  Safe to run again: it keeps your settings and only does what's missing.
#  Afterwards the same things are available as "jellydub setup", "jellydub sound",
#  "jellydub update", "jellydub status" and "jellydub uninstall".
#
#  setup/jellydub_setup.py decides what to install (screen, options, settings);
#  this script does the installing.
# =============================================================================
set -Eeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$SCRIPT_DIR/Jellyfin.Plugin.JellyDub"
SETUP="$SCRIPT_DIR/setup/jellydub_setup.py"
ROOT=/opt/jellydub
VENV="$ROOT/venv";  PY="$VENV/bin/python"
VPY="$ROOT/venv-voice/bin/python"
UV="$ROOT/uv-venv/bin/uv"
DOTNET_DIR="$ROOT/dotnet"
STAMPS="$ROOT/.installed"
LOG=/var/log/jellydub-install.log

export UV_PYTHON_INSTALL_DIR="$ROOT/python"      # must be readable by the jellyfin user
export UV_CACHE_DIR="$ROOT/.uv-cache" UV_LINK_MODE=copy
export DOTNET_CLI_TELEMETRY_OPTOUT=1 DOTNET_NOLOGO=1 DEBIAN_FRONTEND=noninteractive
export HF_HUB_DOWNLOAD_TIMEOUT=60 HF_HUB_ETAG_TIMEOUT=30    # give up on a dead connection instead of hanging
export LC_ALL=C.UTF-8 PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
export GIT_TERMINAL_PROMPT=0 MSBUILDTERMINALLOGGER=off      # nobody can answer a question asked in the middle of a step

# ----------------------------------------------------------------- showing what happens
if [[ -t 1 ]]; then
  BOLD=$'\e[1m'; GREEN=$'\e[32m'; YELLOW=$'\e[33m'; RED=$'\e[31m'; CYAN=$'\e[36m'; DIM=$'\e[2m'; RESET=$'\e[0m'
else
  BOLD=; GREEN=; YELLOW=; RED=; CYAN=; DIM=; RESET=
fi
ok()   { echo "${GREEN}  ✓${RESET} $*"; }
warn() { echo "${YELLOW}  ! $*${RESET}"; }
die()  { echo "${RED}  ✗ $*${RESET}" >&2; exit 1; }
trap 'die "Stopped unexpectedly at line $LINENO: $BASH_COMMAND"' ERR

TMP="$(mktemp -d)"; CHILD=""
stop_child() { if [[ -n "$CHILD" ]]; then kill "$CHILD" 2>/dev/null || true; wait "$CHILD" 2>/dev/null || true; CHILD=""; fi; }
trap 'stop_child; rm -rf "${TMP:?}"' EXIT
trap 'stop_child; echo; echo "Stopped. Run it again to carry on where it left off."; exit 130' INT TERM HUP

# Used inside the steps.
detail() { echo "${CYAN}  → $*${RESET}"; }                # what's happening now
fail()   { printf '%s' "$*" > "$TMP/why"; exit 1; }      # stop, with a reason

# Steps run as their own script under setup/show.py, which shows their output live and logs it. They get a copy of
# this script's variables and functions, and can't pass any back.
write_steps() {
  local v
  {
    echo 'set -Eeuo pipefail'
    for v in $(compgen -v); do
      case "$v" in
        BASH*|EPOCH*|COMP_*|DIRSTACK|EUID|FUNCNAME|GROUPS|HISTCMD|IFS|LINENO|OPTARG|OPTERR|OPTIND|PIPESTATUS|PPID|PS4|RANDOM|SECONDS|SHELLOPTS|SRANDOM|UID|_|v) ;;
        *) declare -p "$v" ;;
      esac
    done
    declare -f
    echo "trap 'echo \"This failed: \$BASH_COMMAND\"; exit 1' ERR"
    echo '"$1"'
  } > "$TMP/steps.sh"
}

STEP=0; STEPS=0
step() {   # step "Label" function
  local label=$1 fn=$2 started=$SECONDS status=0 took
  STEP=$((STEP + 1)); rm -f "$TMP/why"
  echo; echo "${BOLD}[$STEP/$STEPS] $label${RESET}"
  printf '\n######## %s\n' "$label" >> "$LOG"
  python3 "$SCRIPT_DIR/setup/show.py" "$LOG" bash "$TMP/steps.sh" "$fn" &
  CHILD=$!
  wait "$CHILD" || status=$?
  CHILD=""; took=$((SECONDS - started))
  if [[ $status -ne 0 ]]; then
    echo >&2
    die "$(cat "$TMP/why" 2>/dev/null || echo "\"$label\" failed; the lines above say why.") The full log is $LOG. Run the same command again to carry on from here."
  fi
  ok "$label ${DIM}(took $((took / 60)):$(printf %02d $((took % 60))))${RESET}"
}

# A part is done when its stamp holds the version we'd install now.
stamped() { [[ "$(cat "$STAMPS/$1" 2>/dev/null)" == "$2" ]]; }
stamp()   { mkdir -p "$STAMPS"; printf '%s' "$2" > "$STAMPS/$1"; }
limit()   { local t=$1; shift; timeout -k 15 "$t" "$@"; }

# ----------------------------------------------------------------- checks
for a in "$@"; do
  case "$a" in -h|--help|--list-sliders) command -v python3 >/dev/null || die "This needs python3."; exec python3 "$SETUP" choose - - - "$a" ;; esac
done
[[ $EUID -eq 0 ]] || die "Run it with sudo: sudo $0 $*"
VERSION="$(sed -n 's:.*<AssemblyVersion>\(.*\)</AssemblyVersion>.*:\1:p' "$PROJECT_DIR/Jellyfin.Plugin.JellyDub.csproj")"
echo "${BOLD}JellyDub $VERSION installer${RESET}"
echo "Checking this server:"
ok "$(. /etc/os-release 2>/dev/null; echo "${PRETTY_NAME:-Linux}")"
id jellyfin &>/dev/null || die "There is no 'jellyfin' user here. Install Jellyfin from its official Ubuntu repository first (this doesn't work with Docker)."
command -v python3 >/dev/null || { apt-get update -qq; apt-get install -y -qq python3 >/dev/null; }

DATA=/var/lib/jellyfin
if [[ -f /etc/default/jellyfin ]]; then
  # shellcheck disable=SC1091
  D="$(set +eu; . /etc/default/jellyfin >/dev/null 2>&1; echo "${JELLYFIN_DATA_DIR:-}")" || D=""
  [[ -n "$D" ]] && DATA="$D"
fi
[[ -d "$DATA" ]] || die "Jellyfin's data folder $DATA isn't there. Start Jellyfin once, then try again."
JF_GROUP="$(id -gn jellyfin)"
MODELS="$DATA/jellydub-models"
CONF="$DATA/plugins/configurations/Jellyfin.Plugin.JellyDub.xml"

FFMPEG=/usr/lib/jellyfin-ffmpeg/ffmpeg; FFPROBE=/usr/lib/jellyfin-ffmpeg/ffprobe
[[ -x "$FFMPEG" ]] || { FFMPEG="$(command -v ffmpeg || true)"; FFPROBE="$(command -v ffprobe || true)"; }
[[ -n "$FFMPEG" ]] || die "No ffmpeg found (expected jellyfin-ffmpeg in /usr/lib/jellyfin-ffmpeg)."

# Jellyfin version -> package version + .NET target
JF="$(dpkg-query -W -f='${Version}' jellyfin-server 2>/dev/null || true)"; JF="${JF%%+*}"; JF="${JF%%-*}"
[[ -n "$JF" ]] || JF="$(curl -fsS --max-time 5 http://localhost:8096/System/Info/Public 2>/dev/null | sed -n 's/.*"Version":"\([0-9.]*\)".*/\1/p' || true)"
[[ "$JF" =~ ^([0-9]+)\.([0-9]+)(\.([0-9]+))?$ ]] || die "Couldn't tell which Jellyfin version this is (got '$JF')."
JF_MAJOR="${BASH_REMATCH[1]}"; JF_MINOR="${BASH_REMATCH[2]}"; JF="$JF_MAJOR.$JF_MINOR.${BASH_REMATCH[4]:-0}"
if   (( JF_MAJOR == 10 && JF_MINOR <= 8 ));  then die "Jellyfin $JF is too old; JellyDub needs 10.9 or newer."
elif (( JF_MAJOR == 10 && JF_MINOR <= 10 )); then JF_TFM=net8.0
elif (( JF_MAJOR == 10 ));                   then JF_TFM=net9.0
elif (( JF_MAJOR >= 12 ));                   then JF_TFM=net10.0
else die "Unrecognised Jellyfin version $JF."; fi
ok "Jellyfin $JF, data in $DATA"
ok "ffmpeg: $FFMPEG"

# A GPU without a working driver
if ! nvidia-smi -L &>/dev/null && lspci 2>/dev/null | grep -i 'vga.*nvidia\|3d.*nvidia' >/dev/null; then
  warn "There is an NVIDIA GPU here, but its driver isn't working."
  yes=0
  [[ " $* " == *" --install-nvidia-driver "* ]] && yes=1
  if [[ $yes -eq 0 && -t 0 && " $* " != *" -y "* && " $* " != *" --yes "* ]]; then
    read -r -p "  Install the recommended driver now? Needs a reboot. [y/N] " reply; [[ "$reply" =~ ^[Yy] ]] && yes=1
  fi
  if [[ $yes -eq 1 ]]; then
    apt-get update -q; apt-get install -y -q ubuntu-drivers-common; ubuntu-drivers install
    echo; echo "Driver installed. Reboot, then run this again."; exit 0
  fi
  warn "Carrying on without the GPU."
elif nvidia-smi -L &>/dev/null; then
  ok "GPU: $(nvidia-smi --query-gpu=name --format=csv,noheader 2>/dev/null | head -n 1 || true)"
else
  ok "No NVIDIA GPU, so everything will run on the CPU"
fi

# ----------------------------------------------------------------- choices
status=0
[[ ! -t 0 || ! -t 1 ]] || echo "Opening the setup screen..."
python3 "$SETUP" choose "$TMP/answers.json" "$DATA" "$CONF" "$@" || status=$?
[[ $status -eq 0 ]] || exit "$([[ $status -eq 3 ]] && echo 0 || echo "$status")"
VARS="$(python3 "$SETUP" shell "$TMP/answers.json")"; eval "$VARS"
[[ $SOUND_ONLY -eq 1 || $DISK_OK -eq 1 ]] || die "Not enough free disk for this (it needs about $DOWNLOAD_GB GB). Free some space or pick a lower --quality."
DEVICE=$([[ $USE_GPU -eq 1 ]] && echo cuda || echo cpu); DEVICE_NAME=$([[ $USE_GPU -eq 1 ]] && echo GPU || echo CPU)
SPEACHES_DIR="$ROOT/speaches"; SPEACHES_URL="http://127.0.0.1:$SPEACHES_PORT"
SPEACHES_REF=993994f7984bf3fe9655b267448328cf66fccb42      # the version this plugin was tested with
SPEACHES_STT="Systran/faster-whisper-$WHISPER_MODEL"; SPEACHES_TTS=speaches-ai/Kokoro-82M-v1.0-ONNX
OLLAMA_URL=http://127.0.0.1:11434
export HF_HOME="$MODELS/huggingface" TORCH_HOME="$MODELS/torch" TTS_HOME="$MODELS/tts" COQUI_TOS_AGREED=1

umask 022
if [[ -f "$LOG" ]]; then mv -f "$LOG" "$LOG.old"; fi
echo "JellyDub $VERSION on Jellyfin $JF, $(date)" > "$LOG"

# ----------------------------------------------------------------- the steps
apply_settings() {
  python3 "$SETUP" apply "$TMP/answers.json" "$CONF"
  chown "jellyfin:$JF_GROUP" "$(dirname "$CONF")" "$CONF"
}

wait_for() { local _; for _ in $(seq 1 "$2"); do curl -fsS --max-time 2 "$1" >/dev/null 2>&1 && return 0; sleep 2; done; return 1; }

restart_jellyfin() {
  detail "restarting the jellyfin service"
  systemctl restart jellyfin
  detail "waiting for it to answer"
  wait_for http://localhost:8096/System/Info/Public 60 && return 0
  systemctl is-active --quiet jellyfin || fail "Jellyfin didn't start again. See: journalctl -u jellyfin -n 50"
  warn "Jellyfin is running but didn't answer on port 8096 (fine if you use another port)."
}

if [[ $SOUND_ONLY -eq 1 ]]; then
  write_steps
  STEPS=$((2 - NO_RESTART))
  step "Saving the sound settings" apply_settings
  [[ $NO_RESTART -eq 1 ]] || step "Restarting Jellyfin" restart_jellyfin
  exit 0
fi

PACKAGES="python3-venv espeak-ng ca-certificates curl git pciutils libicu-dev"
[[ $WITH_SPEACHES -eq 0 ]] || PACKAGES+=" libportaudio2 ffmpeg"
have_packages() {
  local p
  for p in $PACKAGES; do [[ "$(dpkg-query -W -f='${Status}' "$p" 2>/dev/null)" == "install ok installed" ]] || return 1; done
}
install_packages() {
  detail "refreshing Ubuntu's package lists"
  apt-get update -q
  detail "installing $PACKAGES"
  # shellcheck disable=SC2086
  apt-get install -y -q --no-install-recommends $PACKAGES || fail "Ubuntu's package manager couldn't install: $PACKAGES."
}

py312() { [[ -x "$1/bin/python" ]] && "$1/bin/python" -c 'import sys; sys.exit(sys.version_info[:2] != (3, 12))' 2>/dev/null; }
make_venv() {  # make_venv DIR: a Python 3.12 environment, kept if it's already right
  if [[ ! -x "$UV" ]]; then
    detail "getting uv"
    python3 -m venv "$ROOT/uv-venv"; "$ROOT/uv-venv/bin/pip" install --upgrade uv
  fi
  if ! py312 "$1"; then
    detail "Python 3.12"
    rm -rf "${1:?}"; "$UV" python install 3.12; "$UV" venv --python 3.12 "$1"
  fi
}
pipm() { "$UV" pip install --python "$PY" "$@"; }

MAIN_KEY="1 $DEVICE demucs=$WITH_DEMUCS piper=$WITH_PIPER xtts=$WITH_XTTS"
install_main() {
  make_venv "$VENV"
  detail "PyTorch (the big one, a few GB with a GPU)"
  pipm torch torchaudio --index-url "https://download.pytorch.org/whl/$([[ $USE_GPU -eq 1 ]] && echo cu128 || echo cpu)" \
    || fail "PyTorch wouldn't install."
  detail "Whisper and Kokoro"
  pipm "faster-whisper>=1.1" numpy soundfile "kokoro>=0.9" pip
  # CUDA 12 cuBLAS + cuDNN 9 for ctranslate2 (faster-whisper's engine)
  [[ $USE_GPU -eq 0 ]] || pipm nvidia-cublas-cu12 "nvidia-cudnn-cu12==9.*"
  if ! "$PY" -c 'import en_core_web_sm' 2>/dev/null; then
    # Kokoro needs it, and the jellyfin user can't write here later.
    detail "English language data"
    if ! limit 300 "$PY" -m spacy download en_core_web_sm; then
      local v; v="$("$PY" -c 'import spacy; print(".".join(spacy.__version__.split(".")[:2]))')"
      limit 300 "$UV" pip install --python "$PY" \
        "en_core_web_sm @ https://github.com/explosion/spacy-models/releases/download/en_core_web_sm-$v.0/en_core_web_sm-$v.0-py3-none-any.whl" \
        || fail "Couldn't download the English language data from github.com."
    fi
  fi
  if [[ $WITH_DEMUCS -eq 1 ]]; then
    detail "Demucs"
    # 4.1 dropped the old torchaudio<2.1 pin that would wreck this environment's PyTorch.
    pipm "demucs>=4.1" || pipm "demucs @ git+https://github.com/adefossez/demucs.git@v4.1.0"
  fi
  if [[ $WITH_PIPER -eq 1 ]]; then detail "Piper"; pipm piper-tts; fi
  if [[ $WITH_XTTS -eq 1 ]]; then detail "XTTS-v2"; pipm coqui-tts; fi
  chmod -R a+rX "$ROOT/python" "$VENV"
  stamp main "$MAIN_KEY"
}

# Separate from the main one: Chatterbox pins torch 2.6 / transformers 5.2, which would break it.
VOICE_KEY="1 $DEVICE $GPU_CC"
install_voice() {
  make_venv "$ROOT/venv-voice"
  local torch=2.6.0 index=cpu
  if [[ $USE_GPU -eq 1 ]]; then
    index=cu124
    # RTX 50-series (Blackwell) needs CUDA 12.8 builds, which start at PyTorch 2.7.
    if [[ -n "$GPU_CC" ]] && awk "BEGIN{exit !($GPU_CC >= 12.0)}"; then torch=2.7.1; index=cu128; fi
  fi
  detail "Chatterbox and PyTorch $torch"
  printf 'torch==%s\ntorchaudio==%s\n' "$torch" "$torch" > "$ROOT/voice-overrides.txt"
  "$UV" pip install --python "$VPY" --override "$ROOT/voice-overrides.txt" \
    --extra-index-url "https://download.pytorch.org/whl/$index" --index-strategy unsafe-best-match \
    chatterbox-tts "setuptools<81" || fail "Chatterbox wouldn't install."
  # Its watermarker silently disables itself without pkg_resources, and every line then fails.
  "$VPY" -c 'import perth, sys; sys.exit(0 if perth.PerthImplicitWatermarker else 1)' \
    || warn "Chatterbox's watermarker doesn't load; JellyDub will run without it."
  chmod -R a+rX "$ROOT/python" "$ROOT/venv-voice"
  stamp voice "$VOICE_KEY"
}

MODELS_KEY="1 $WHISPER_MODEL demucs=$WITH_DEMUCS voice=$WITH_VOICE_ENV chatterbox=$WITH_CHATTERBOX piper=$WITH_PIPER xtts=$WITH_XTTS"
get_models() {
  mkdir -p "$MODELS"
  detail "Whisper $WHISPER_MODEL"
  "$PY" -c 'import sys; from faster_whisper import download_model; print(download_model(sys.argv[1]))' "$WHISPER_MODEL" \
    || fail "Couldn't download Whisper $WHISPER_MODEL from huggingface.co."

  detail "Kokoro voices"
  cat > "$TMP/kokoro.py" <<'PYEOF'
from huggingface_hub import hf_hub_download
voices = ["af_heart", "af_bella", "af_nicole", "af_aoede", "af_kore", "af_sarah", "af_nova", "af_sky",
          "am_michael", "am_fenrir", "am_puck", "am_adam", "am_echo", "am_eric", "am_liam", "am_onyx"]
for f in ["config.json", "kokoro-v1_0.pth"] + [f"voices/{v}.pt" for v in voices]:
    print(f, flush=True)
    hf_hub_download("hexgrad/Kokoro-82M", f)
PYEOF
  limit 1200 "$PY" "$TMP/kokoro.py" || HF_HUB_DISABLE_XET=1 limit 1200 "$PY" "$TMP/kokoro.py" \
    || fail "Couldn't download Kokoro from huggingface.co. Check this server's internet connection."

  if [[ $WITH_DEMUCS -eq 1 ]]; then
    detail "voice remover"
    "$PY" -c 'from demucs.pretrained import get_model; get_model("htdemucs")'
  fi
  if [[ $WITH_VOICE_ENV -eq 1 ]]; then
    detail "$([[ $WITH_CHATTERBOX -eq 1 ]] && echo "Chatterbox voices" || echo "speaker detection")"
    "$VPY" - "$WITH_CHATTERBOX" <<'PYEOF'
import sys
from huggingface_hub import hf_hub_download
for f in ["ve.safetensors"] + (["t3_cfg.safetensors", "s3gen.safetensors", "tokenizer.json", "conds.pt"] if sys.argv[1] == "1" else []):
    hf_hub_download(repo_id="ResembleAI/chatterbox", filename=f)
PYEOF
  fi
  if [[ $WITH_XTTS -eq 1 ]]; then
    detail "XTTS voices"
    "$PY" -c 'from TTS.api import TTS; TTS("tts_models/multilingual/multi-dataset/xtts_v2")'
  fi
  if [[ $WITH_PIPER -eq 1 ]]; then
    detail "Piper voice"
    mkdir -p "$ROOT/voices"
    local f
    for f in en_US-lessac-medium.onnx en_US-lessac-medium.onnx.json; do
      [[ -s "$ROOT/voices/$f" ]] || curl -fL --progress-bar -o "$ROOT/voices/$f" "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium/$f"
    done
  fi
  detail "handing the models to the jellyfin user"
  chown -R "jellyfin:$JF_GROUP" "$MODELS"
  stamp models "$MODELS_KEY"
}

OLLAMA_KEY="1 $LLM_MODEL"
install_ollama() {
  if ! command -v ollama >/dev/null 2>&1; then
    detail "Ollama itself"
    apt-get install -y -q --no-install-recommends zstd        # its installer unpacks a .zst archive
    curl -fsSL --max-time 120 https://ollama.com/install.sh -o "$TMP/ollama.sh" || fail "Couldn't download Ollama's installer from ollama.com."
    limit 3600 sh "$TMP/ollama.sh" || fail "Ollama's own installer failed."
  fi
  # Hand the GPU memory back soon after each use, so the voice engine can have it. The default
  # context (4096) silently cuts off longer scripts.
  mkdir -p /etc/systemd/system/ollama.service.d
  printf '# Added by the JellyDub installer\n[Service]\nEnvironment="OLLAMA_KEEP_ALIVE=30s"\nEnvironment="OLLAMA_CONTEXT_LENGTH=8192"\n' \
    > /etc/systemd/system/ollama.service.d/jellydub.conf
  systemctl daemon-reload
  systemctl enable -q ollama || true
  systemctl restart ollama
  wait_for "$OLLAMA_URL/api/version" 30 || { journalctl -u ollama -n 20 --no-pager || true; fail "Ollama didn't start."; }
  detail "downloading $LLM_MODEL"
  limit 7200 ollama pull "$LLM_MODEL" || fail "Couldn't download the language model $LLM_MODEL."
  stamp ollama "$OLLAMA_KEY"
}

SPEACHES_KEY="1 $SPEACHES_REF $SPEACHES_PORT $WHISPER_MODEL $DEVICE"
install_speaches() {
  # Our own service gives the port up first; anything still on it belongs to someone else.
  systemctl stop jellydub-speaches 2>/dev/null || true
  if ss -ltn "sport = :$SPEACHES_PORT" 2>/dev/null | grep LISTEN >/dev/null; then
    fail "Port $SPEACHES_PORT is used by another program. Pick another with --speaches-port."
  fi
  detail "getting its source"
  [[ -d "$SPEACHES_DIR/.git" ]] || git clone --progress https://github.com/speaches-ai/speaches.git "$SPEACHES_DIR"
  git -C "$SPEACHES_DIR" fetch -q origin "$SPEACHES_REF" || git -C "$SPEACHES_DIR" fetch -q origin
  git -C "$SPEACHES_DIR" checkout -q --force "$SPEACHES_REF"
  detail "its Python packages"
  [[ -x "$UV" ]] || make_venv "$VENV"
  ( cd "$SPEACHES_DIR" && UV_PROJECT_ENVIRONMENT="$SPEACHES_DIR/.venv" limit 3600 "$UV" sync --frozen --no-dev --python 3.12 ) \
    || fail "Speaches' Python packages wouldn't install."
  # ctranslate2 4.5 asks for an executable stack, which current kernels/glibc refuse to load.
  detail "making its libraries load on this kernel"
  python3 "$SCRIPT_DIR/fix-execstack.py" "$SPEACHES_DIR/.venv/lib"
  chmod -R a+rX "$ROOT/python" "$SPEACHES_DIR"
  # ctranslate2 and onnxruntime find CUDA through the pip-installed NVIDIA libraries.
  local libs; libs="$(find "$SPEACHES_DIR/.venv/lib" -path '*site-packages/nvidia/*/lib' -type d 2>/dev/null | paste -sd: - || true)"
  cat > /etc/systemd/system/jellydub-speaches.service <<UNIT
[Unit]
Description=Speaches speech server (used by JellyDub)
After=network-online.target

[Service]
User=jellyfin
Group=$JF_GROUP
WorkingDirectory=$SPEACHES_DIR
Environment=HF_HOME=$MODELS/huggingface
Environment=ENABLE_UI=false
Environment=STT_MODEL_TTL=300
Environment=TTS_MODEL_TTL=300
Environment=DO_NOT_TRACK=1
Environment=CHAT_COMPLETION_BASE_URL=$OLLAMA_URL/v1
Environment=LD_LIBRARY_PATH=$libs
ExecStart=$SPEACHES_DIR/.venv/bin/uvicorn --factory speaches.main:create_app --host 127.0.0.1 --port $SPEACHES_PORT
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT
  systemctl daemon-reload
  systemctl enable -q jellydub-speaches
  systemctl restart jellydub-speaches
  detail "starting it"
  if ! wait_for "$SPEACHES_URL/health" 90; then
    systemctl stop jellydub-speaches || true
    journalctl -u jellydub-speaches -n 30 --no-pager || true
    fail "Speaches didn't start."
  fi
  local m code
  for m in "$SPEACHES_STT" "$SPEACHES_TTS"; do
    detail "$m (a few minutes; Speaches downloads it without showing progress)"
    code="$(curl -sS -o /dev/null -w '%{http_code}' --max-time 3600 -X POST "$SPEACHES_URL/v1/models/$m" || true)"
    [[ "$code" == 200 || "$code" == 201 ]] || fail "Speaches couldn't download $m (HTTP $code)."
  done
  stamp speaches "$SPEACHES_KEY"
}

PLUGINS="$DATA/plugins"
PLUGIN_DIR="$PLUGINS/JellyDub_$VERSION"
SOURCE_HASH="$(cd "$PROJECT_DIR" && find . -type f -not -path './bin/*' -not -path './obj/*' -not -name '*.pyc' -print0 | sort -z | xargs -0 sha1sum | sha1sum | cut -c1-12)"
PLUGIN_KEY="$VERSION $JF $SOURCE_HASH"
install_plugin() {
  local channel="${JF_TFM#net}" build="$TMP/build"
  if ! "$DOTNET_DIR/dotnet" --list-sdks 2>/dev/null | grep "^${channel%.0}\." >/dev/null; then
    detail ".NET $channel"
    curl -fsSL https://dot.net/v1/dotnet-install.sh -o "$TMP/dotnet-install.sh" || fail "Couldn't download .NET from Microsoft."
    bash "$TMP/dotnet-install.sh" --channel "$channel" --install-dir "$DOTNET_DIR"
  fi
  detail "compiling for Jellyfin $JF"
  mkdir -p "$build/src"
  ( cd "$PROJECT_DIR" && tar -c --exclude=./bin --exclude=./obj . ) | tar -x -C "$build/src"
  compile() { "$DOTNET_DIR/dotnet" publish "$build/src/Jellyfin.Plugin.JellyDub.csproj" -c Release -o "$build/out" \
                -p:JellyfinVersion="$1" -p:JellyfinTfm="$JF_TFM" --nologo -v minimal; }
  compile "$JF" || compile "$JF_MAJOR.$JF_MINOR.*" || fail "The plugin didn't compile against Jellyfin $JF."
  mkdir -p "$PLUGINS/configurations"
  local old
  for old in "${PLUGINS:?}"/JellyDub_*/; do
    if [[ -f "${old}Jellyfin.Plugin.JellyDub.dll" ]]; then rm -rf "${old:?}"; fi
  done
  detail "installing it to $PLUGIN_DIR"
  mkdir -p "$PLUGIN_DIR"
  cp "$build/out/Jellyfin.Plugin.JellyDub.dll" "$PLUGIN_DIR/"
  cat > "$PLUGIN_DIR/meta.json" <<META
{
  "category": "General",
  "changelog": "https://github.com/AMadTurtle/Jellydub#versions",
  "description": "Generates AI English dub audio tracks for anime with Whisper and text-to-speech.",
  "guid": "6b0f5f8e-2a8c-4d4e-9c3f-5d1a7e2b9c41",
  "name": "JellyDub",
  "overview": "AI English dubs for anime",
  "owner": "local",
  "targetAbi": "$JF.0",
  "timestamp": "$(date -u +%Y-%m-%dT%H:%M:%SZ)",
  "version": "$VERSION",
  "status": "Active",
  "autoUpdate": false,
  "assemblies": []
}
META
  chown -R "jellyfin:$JF_GROUP" "$PLUGIN_DIR"
  stamp plugin "$PLUGIN_KEY"
}

finish_setup() {
  detail "telling Jellyfin where the models are"
  # Tell Jellyfin, and so the worker it starts, where the models are.
  mkdir -p /etc/systemd/system/jellyfin.service.d
  {
    printf '# Added by the JellyDub installer\n[Service]\n'
    printf 'Environment="%s"\n' "HF_HOME=$MODELS/huggingface" "TORCH_HOME=$MODELS/torch" "TTS_HOME=$MODELS/tts" \
      "HF_HUB_DOWNLOAD_TIMEOUT=60" "HF_HUB_ETAG_TIMEOUT=30"
    if [[ $WITH_XTTS -eq 1 ]]; then printf 'Environment="COQUI_TOS_AGREED=1"\n'; fi
  } > /etc/systemd/system/jellyfin.service.d/jellydub.conf
  systemctl daemon-reload
  detail "adding the jellydub command"
  # Keep the source, so "jellydub setup" works after the download is deleted.
  if [[ "$SCRIPT_DIR" != "$ROOT/src" ]]; then
    rm -rf /opt/jellydub/src.new /opt/jellydub/src.old
    mkdir -p "$ROOT/src.new"
    ( cd "$SCRIPT_DIR" && cp -r LICENSE DISCLAIMER.md install-ubuntu.sh fix-execstack.py jellydub setup Jellyfin.Plugin.JellyDub "$ROOT/src.new/" )
    if [[ -d "$ROOT/src" ]]; then mv "$ROOT/src" "$ROOT/src.old"; fi
    mv "$ROOT/src.new" "$ROOT/src"
    rm -rf /opt/jellydub/src.old
  fi
  install -m 755 "$ROOT/src/jellydub" /usr/local/bin/jellydub
  if [[ $SKIP_PLUGIN -eq 0 ]]; then detail "saving the plugin's settings"; apply_settings; fi
  cp "$TMP/answers.json" "$ROOT/setup.json"
}

as_jf() {   # the way Jellyfin will run it, with no network for model downloads
  # setpriv, not sudo: it leaves the terminal alone.
  setpriv --reuid=jellyfin --regid="$JF_GROUP" --init-groups env HOME="$DATA" HF_HOME="$HF_HOME" TORCH_HOME="$TORCH_HOME" TTS_HOME="$TTS_HOME" \
    JELLYDUB_FFMPEG="$FFMPEG" JELLYDUB_FFPROBE="$FFPROBE" HF_HUB_OFFLINE=1 PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 COQUI_TOS_AGREED=1 "$@"
}
TEST_KEY="$MAIN_KEY / $VOICE_KEY / $MODELS_KEY / $ENGINE / $WITH_SPEACHES $SPEACHES_KEY / $WITH_OLLAMA $OLLAMA_KEY / $SOURCE_HASH"
try_it() {
  local t="$TMP/test"; mkdir -p "$t"; chmod 755 "$TMP"
  cp "$PROJECT_DIR"/Worker/*.py "$t/"
  "$FFMPEG" -nostdin -v error -y -f lavfi -i "anoisesrc=d=3:a=0.01" -ar 16000 -ac 1 -c:a pcm_s16le "$t/noise.wav"
  "$FFMPEG" -nostdin -v error -y -f lavfi -i "color=c=black:s=160x90:d=8" -f lavfi -i "sine=frequency=330:duration=8" \
    -map 0:v -map 1:a -c:v libx264 -preset ultrafast -c:a aac -metadata:s:a:0 language=jpn "$t/Test.mkv"
  echo '[{"start":1.0,"end":3.5,"text":"Hello! JellyDub is installed and working."},{"start":4.5,"end":7.0,"text":"Enjoy your dubbed anime."}]' > "$t/lines.json"
  chown -R "jellyfin:$JF_GROUP" "$t"
  dub() {  # dub NAME INPUT ENGINE args...: a tiny dub, showing its stages; everything it said if it fails
    local name=$1 input=$2 engine=$3; shift 3
    if as_jf timeout -k 15 1800 "$PY" "$t/jellydub.py" --input "$t/$input" --output "$t/$name.mka" --segments-json "$t/lines.json" \
         --tts "$engine" --device "$DEVICE" --work-dir "$t" "$@" 2>&1 | tee "$t/$name.log" | sed -un 's/^JELLYDUB_STAGE /    /p' \
       && [[ -s "$t/$name.mka" ]]; then return 0; fi
    grep -v '^JELLYDUB_' "$t/$name.log" | tail -n 40
    return 1
  }

  detail "Whisper $WHISPER_MODEL on the $DEVICE_NAME"
  as_jf "$PY" - "$t" "$WHISPER_MODEL" "$DEVICE" <<'PYEOF' || fail "Whisper doesn't run on this server's $DEVICE_NAME."
import sys
folder, model, device = sys.argv[1:4]
sys.path.insert(0, folder)
import jellydub
if device == "cuda":
    jellydub.preload_cuda_libs()
from faster_whisper import WhisperModel
m = WhisperModel(model, device=device, compute_type="float16" if device == "cuda" else "int8")
segs, _ = m.transcribe(jellydub.read_wav_mono(folder + "/noise.wav"), task="translate", language="ja")
list(segs)
PYEOF
  detail "a short test dub with Kokoro"
  dub kokoro Test.mkv kokoro --voice af_heart --no-cast || fail "The Kokoro test dub failed."
  cp "$t/kokoro.mka" "$ROOT/sample.mka"
  if [[ $WITH_CHATTERBOX -eq 1 ]]; then
    detail "a short test dub with Chatterbox, cloning a voice"
    "$FFMPEG" -nostdin -v error -y -i "$t/kokoro.mka" -map 0:a:0 -c copy -metadata:s:a:0 language=jpn "$t/Clone.mka"
    chown "jellyfin:$JF_GROUP" "$t/Clone.mka"
    dub chatterbox Clone.mka chatterbox --voice-python "$VPY" || fail "The Chatterbox test dub failed."
    [[ $ENGINE != chatterbox ]] || cp "$t/chatterbox.mka" "$ROOT/sample.mka"
  fi
  if [[ $ENGINE == xtts || $ENGINE == piper ]]; then
    detail "a short test dub with $ENGINE"
    dub "$ENGINE" Test.mkv "$ENGINE" --voice "$([[ $ENGINE == piper ]] && echo "$ROOT/voices/en_US-lessac-medium.onnx" || echo "Ana Florence")" --no-cast \
      || fail "The $ENGINE test dub failed."
    cp "$t/$ENGINE.mka" "$ROOT/sample.mka"
  fi
  if [[ $WITH_SPEACHES -eq 1 ]]; then
    detail "Speaches: transcribing, then a short test dub"
    curl -fsS -o /dev/null --max-time 600 -F model="$SPEACHES_STT" -F response_format=verbose_json -F file=@"$t/noise.wav" \
      "$SPEACHES_URL/v1/audio/translations" || fail "Speaches couldn't transcribe."
    dub speaches Test.mkv speaches --voice af_heart --speaches-url "$SPEACHES_URL" --speaches-tts-model "$SPEACHES_TTS" --no-cast \
      || fail "The Speaches test dub failed."
  fi
  if [[ $WITH_OLLAMA -eq 1 ]]; then
    detail "asking $LLM_MODEL to rewrite a line"
    python3 - "$OLLAMA_URL" "$LLM_MODEL" <<'PYEOF' || fail "The language model $LLM_MODEL didn't answer."
import json, sys, urllib.request
body = {"model": sys.argv[2], "stream": False, "messages": [{"role": "user", "content": "Rewrite as natural spoken English, one short line: I shall be going to the station now, Tanaka."}]}
req = urllib.request.Request(sys.argv[1] + "/v1/chat/completions", json.dumps(body).encode(), {"Content-Type": "application/json"})
text = json.load(urllib.request.urlopen(req, timeout=600))["choices"][0]["message"]["content"].strip()
print(text)
sys.exit(not text)
PYEOF
  fi
  stamp tests "$TEST_KEY"
}

# ----------------------------------------------------------------- run what's needed
mkdir -p "$ROOT" "$STAMPS"
if [[ $REPAIR -eq 1 ]]; then rm -f /opt/jellydub/.installed/*; fi      # forget what's done
TODO=(); HERE=()
part() {   # part NEEDED? "Label" function
  if [[ $1 -eq 1 ]]; then TODO+=("$2|$3"); else HERE+=("$2"); fi
}
no() { if "$@"; then echo 0; else echo 1; fi; }          # 1 when the check says it's not there
part "$(no have_packages)" "System packages" install_packages
part "$(no eval '[[ -x "$PY" ]] && stamped main "$MAIN_KEY"')" "Speech recognition and mixing" install_main
if [[ $WITH_VOICE_ENV -eq 1 ]]; then part "$(no eval '[[ -x "$VPY" ]] && stamped voice "$VOICE_KEY"')" "Voice cloning and speaker detection" install_voice; fi
part "$(no eval '[[ -d "$MODELS" ]] && stamped models "$MODELS_KEY"')" "Downloading the models" get_models
if [[ $WITH_OLLAMA -eq 1 ]]; then part "$(no eval 'command -v ollama >/dev/null && stamped ollama "$OLLAMA_KEY"')" "Language model" install_ollama; fi
if [[ $WITH_SPEACHES -eq 1 ]]; then part "$(no stamped speaches "$SPEACHES_KEY")" "Speaches server" install_speaches; fi
if [[ $SKIP_PLUGIN -eq 0 ]]; then
  part "$(no eval '[[ -f "$PLUGIN_DIR/Jellyfin.Plugin.JellyDub.dll" ]] && stamped plugin "$PLUGIN_KEY"')" "Building the plugin" install_plugin
fi
part 1 "Saving your settings" finish_setup
if [[ $SKIP_TESTS -eq 0 ]]; then part "$(no stamped tests "$TEST_KEY")" "Trying it out" try_it; fi
if [[ $SKIP_PLUGIN -eq 0 && $NO_RESTART -eq 0 ]]; then part 1 "Restarting Jellyfin" restart_jellyfin; fi

STEPS=${#TODO[@]}
echo
echo "For media you legally own, for private viewing. How you use it is your responsibility, and it comes with no warranty."
echo "${DIM}https://github.com/AMadTurtle/Jellydub/blob/main/DISCLAIMER.md${RESET}"
echo
echo "${BOLD}Whisper $WHISPER_MODEL, $ENGINE voices, on the $DEVICE_NAME. About $DOWNLOAD_GB GB more disk.${RESET}"
if [[ ${#HERE[@]} -gt 0 ]]; then
  echo "Already here, so skipped:"
  for t in "${HERE[@]}"; do ok "$t"; done
fi
echo "To do:"
i=0; for t in "${TODO[@]}"; do i=$((i + 1)); echo "    $i. ${t%%|*}"; done
echo "${DIM}Everything below is also saved in $LOG. Ctrl-C stops it safely; running it again carries on.${RESET}"
write_steps
for t in "${TODO[@]}"; do step "${t%%|*}" "${t##*|}"; done
rm -rf /opt/jellydub/.uv-cache          # several GB of downloaded packages, no longer needed

echo
echo "${GREEN}${BOLD}JellyDub is ready.${RESET}"
echo "  1. Open Jellyfin, then Dashboard, Plugins, JellyDub."
echo "  2. Find an episode under \"Hear it\", move the sliders until you like it, and save."
echo "  3. Search for a show at the top and press Dub."
if [[ -f "$ROOT/sample.mka" ]]; then echo "  A test recording is in $ROOT/sample.mka."; fi
echo
echo "Later on:"
echo "  sudo jellydub setup    change what's installed"
echo "  sudo jellydub sound    the sliders, in the terminal"
echo "  sudo jellydub update   get the newest version"
echo "  jellydub status        check that all is well"
