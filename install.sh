#!/usr/bin/env bash
# One-line install:
#   curl -fsSL https://raw.githubusercontent.com/AMadTurtle/Jellydub/main/install.sh | bash
# With options:  ... | bash -s -- --quality best -y
# Downloads JellyDub and starts its installer, which asks for your password (sudo).
set -euo pipefail
main() {
  local url=https://raw.githubusercontent.com/AMadTurtle/Jellydub/main/install.sh c run=() keys=0
  { true < /dev/tty; } 2>/dev/null && [[ -t 1 ]] && keys=1

  # "curl ... | sudo bash" can't have a setup screen: on Ubuntu 26.04 sudo leaves a piped script without a keyboard
  # and suspends it the moment it asks for one. So the script calls sudo itself, with the terminal attached.
  if [[ $keys -eq 1 && ! -t 0 && " $* " != *" -y "* && " $* " != *" --yes "* && "$(cat "/proc/$PPID/comm" 2>/dev/null)" == sudo* ]]; then
    echo "Leave out \"sudo\" and run it like this. It asks for your password when it needs it:"
    echo
    echo "  curl -fsSL $url | bash"
    exit 1
  fi

  if [[ $EUID -ne 0 ]]; then
    command -v sudo >/dev/null || { echo "This needs sudo, or run it as root." >&2; exit 1; }
    run=(sudo)
  fi
  for c in curl tar; do command -v "$c" >/dev/null || { "${run[@]}" apt-get update; "${run[@]}" apt-get install -y "$c"; }; done
  tmp="$(mktemp -d)"; trap 'rm -rf "${tmp:?}"' EXIT
  echo "Downloading JellyDub..."
  curl -fsSL "${JELLYDUB_SOURCE:-https://github.com/AMadTurtle/Jellydub/archive/refs/heads/main.tar.gz}" | tar -xz -C "$tmp" --strip-components=1
  chmod 755 "$tmp"
  [[ $EUID -eq 0 ]] || echo "Starting the installer. If it asks for a password, that's your own (sudo)."
  # The script itself arrives on standard input, so the installer needs the terminal back.
  if [[ $keys -eq 1 ]]; then
    "${run[@]}" "$tmp/install-ubuntu.sh" "$@" < /dev/tty
  else
    "${run[@]}" "$tmp/install-ubuntu.sh" "$@"
  fi
}
main "$@"
