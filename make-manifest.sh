#!/usr/bin/env bash
# Builds the plugin, zips it, and writes/updates manifest.json (a Jellyfin plugin repository manifest).
#
#   ./make-manifest.sh --url https://example.com/jellydub     where you will host the files
#   Options: --dll PATH   use an already-built DLL instead of building
#            --out DIR    output folder (default ./release)
#
# Host the two files in the output folder (JellyDub_<version>.zip and manifest.json) at that URL, then in
# Jellyfin: Dashboard -> Plugins -> Repositories -> add  <url>/manifest.json
set -Eeuo pipefail
cd "$(dirname "$0")"
URL=""; DLL=""; OUT="release"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --url) URL="${2:?}"; shift ;;
    --dll) DLL="${2:?}"; shift ;;
    --out) OUT="${2:?}"; shift ;;
    -h|--help) sed -n '2,9p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown option $1" >&2; exit 2 ;;
  esac
  shift
done
[[ -n "$URL" ]] || { echo "--url is required (where the zip will be hosted)" >&2; exit 2; }
URL="${URL%/}"
CSPROJ=Jellyfin.Plugin.JellyDub/Jellyfin.Plugin.JellyDub.csproj
VERSION="$(sed -n 's:.*<AssemblyVersion>\(.*\)</AssemblyVersion>.*:\1:p' "$CSPROJ")"
TARGET_ABI="${TARGET_ABI:-12.4.0.0}"
mkdir -p "$OUT"

if [[ -z "$DLL" ]]; then
  DOTNET="${DOTNET:-/opt/jellydub/dotnet/dotnet}"; [[ -x "$DOTNET" ]] || DOTNET="$(command -v dotnet)"
  "$DOTNET" publish Jellyfin.Plugin.JellyDub -c Release -o "$OUT/build" --nologo -v minimal
  DLL="$OUT/build/Jellyfin.Plugin.JellyDub.dll"
fi
[[ -f "$DLL" ]] || { echo "DLL not found: $DLL" >&2; exit 1; }

ZIP="$OUT/JellyDub_$VERSION.zip"
STAGE="$(mktemp -d)"; cp "$DLL" "$STAGE/Jellyfin.Plugin.JellyDub.dll"; cp LICENSE "$STAGE/"
rm -f "$ZIP"; (cd "$STAGE" && zip -q -j "$PWD/z.zip" Jellyfin.Plugin.JellyDub.dll LICENSE) && mv "$STAGE/z.zip" "$ZIP"; rm -rf "$STAGE"

python3 - "$OUT/manifest.json" "$VERSION" "$TARGET_ABI" "$URL/JellyDub_$VERSION.zip" "$(md5sum "$ZIP" | cut -d' ' -f1)" <<'PY'
import json, os, sys, datetime
path, version, abi, src, md5 = sys.argv[1:6]
changelog = {
 "2.5.0.0": "Now under the GNU GPL v3. Installer: Ctrl-C always stops everything",
 "2.4.0.0": "Installer: fixes the one-line install freezing on Ubuntu 26.04, and shows what it is doing",
 "2.3.0.0": "Adds a disclaimer: for legally owned media, private viewing, no warranty",
 "2.2.0.0": "Sliders, presets and scene previews; rebuilt installer",
 "2.1.0.0": "Word emphasis, story-aware direction, pronunciation notes",
 "2.0.0.0": "Security hardening of the test buttons (keys no longer in URLs)",
 "1.9.0.0": "Subtitles as the script, language-model rewrite (Ollama/Speaches), --with-ollama",
 "1.8.0.0": "Fix series pages hanging; item-page button off by default",
}
entry = {"version": version, "changelog": changelog.get(version, "See README"), "targetAbi": abi,
         "sourceUrl": src, "checksum": md5,
         "timestamp": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
plugin = {"guid": "6b0f5f8e-2a8c-4d4e-9c3f-5d1a7e2b9c41", "name": "JellyDub", "category": "General",
          "overview": "AI English dubs for anime",
          "description": "Generates AI English dub audio tracks for anime with Whisper and text-to-speech. "
                         "Needs the worker Python environment: run install-ubuntu.sh from the project.",
          "owner": "local", "versions": []}
if os.path.exists(path):
    try: plugin = json.load(open(path))[0]
    except Exception: pass
plugin["versions"] = [v for v in plugin["versions"] if v["version"] != version]
plugin["versions"].insert(0, entry)          # newest first
json.dump([plugin], open(path, "w"), indent=2); open(path, "a").write("\n")
print(f"manifest.json: JellyDub {version}, md5 {md5}")
PY
echo "Upload $ZIP and $OUT/manifest.json to $URL/"
