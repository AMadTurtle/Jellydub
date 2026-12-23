#!/usr/bin/env bash
# One-line install:
#   curl -fsSL https://raw.githubusercontent.com/AMadTurtle/Jellydub/main/install.sh | sudo bash
# With options:  ... | sudo bash -s -- --quality best -y
# Downloads JellyDub and opens its setup screen.
set -euo pipefail
main() {
  [[ $EUID -eq 0 ]] || { echo "Run it with sudo." >&2; exit 1; }
  local c
  for c in curl tar python3; do command -v "$c" >/dev/null || { apt-get update -qq; apt-get install -y -qq "$c" >/dev/null; }; done
  tmp="$(mktemp -d)"; trap 'rm -rf "${tmp:?}"' EXIT
  echo "Downloading JellyDub..."
  curl -fsSL "${JELLYDUB_SOURCE:-https://github.com/AMadTurtle/Jellydub/archive/refs/heads/main.tar.gz}" | tar -xz -C "$tmp" --strip-components=1
  # The script itself arrives on standard input, so the setup screen needs the terminal back.
  if [[ -t 1 ]] && { true < /dev/tty; } 2>/dev/null; then
    "$tmp/install-ubuntu.sh" "$@" < /dev/tty
  else
    "$tmp/install-ubuntu.sh" "$@"
  fi
}
main "$@"
