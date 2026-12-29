#!/bin/sh
# Renders the short clips the site uses into ../public/film. Needs FFMPEG and Chrome; see render.mjs.
set -e
cd "$(dirname "$0")"; out=../public/film; mkdir -p "$out"
clip() { node render.mjs --bare --out "$out/$1.mp4" --from "$2" --to "$3" --scale .6667 --crf 25; node render.mjs --bare --tall --out "$out/$1-tall.mp4" --from "$2" --to "$3" --scale .6667 --crf 26; }
clip block 8 13
clip allow 13 17
clip ask 17 24.5
