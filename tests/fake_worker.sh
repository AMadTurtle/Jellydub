#!/bin/bash
# Stands in for the Python worker inside the Jellyfin container: reports progress and writes a short tone.
echo "$*" >> /fake/calls
while [[ $# -gt 0 ]]; do [[ "$1" == --output ]] && out="$2"; shift; done
echo "JELLYDUB_STAGE tts"; echo "JELLYDUB_PROGRESS 40"; sleep 3
"${JELLYDUB_FFMPEG:-ffmpeg}" -nostdin -v error -y -f lavfi -i sine=d=2 -metadata:s:a:0 language=eng "$out" || { echo "ERROR: no audio" >&2; exit 1; }
echo "JELLYDUB_PROGRESS 100"
