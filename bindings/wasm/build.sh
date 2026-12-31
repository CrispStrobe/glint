#!/usr/bin/env bash
# Build a WebAssembly module exposing glint's one-shot codec API for use in
# browsers / webviews (e.g. the CrispAudio Tauri+web app). Produces
# glint.mjs (ES6 loader) + glint.wasm in this directory.
set -euo pipefail
cd "$(dirname "$0")/../.."   # repo root
out=${GLINT_WASM_OUT:-bindings/wasm}
case "${GLINT_AAC:-OFF}" in ON|OFF) ;; *) echo "Use GLINT_AAC=ON or OFF" >&2; exit 1 ;; esac
mkdir -p "$out"
# Ask CMake for the configured list including conditional AAC sources.
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cmake -S . -B "$tmp" -DGLINT_AAC="${GLINT_AAC:-OFF}" -DGLINT_WASM_MANIFEST=ON >/dev/null
args=()
while IFS= read -r line; do args+=("$line"); done < "$tmp/wasm-sources"
export EMCC_CORES=${EMCC_CORES:-2}
emcc \
  -std=c++17 -O3 -flto \
  -I include -I src \
  "${args[@]}" bindings/wasm/stream.cpp \
  -o "$out/glint.mjs" \
  -sMODULARIZE=1 -sEXPORT_ES6=1 \
  -sALLOW_MEMORY_GROWTH=1 \
  -sINITIAL_MEMORY=33554432 \
  -sSTACK_SIZE=2097152 \
  -sENVIRONMENT='web,worker,node' \
  -sEXPORTED_FUNCTIONS='["_glint_encode_audio","_glint_decode_audio","_glint_vorbis_decode","_glint_flac_decode","_glint_wav_read","_glint_wav_write","_glint_free","_glint_version","_glint_has_aac","_stream_open","_stream_push","_stream_data","_stream_tag","_stream_close","_glint_aac_dec_create","_glint_aac_decode","_glint_aac_dec_destroy","_glint_mp3_dec_create","_glint_mp3_decode","_glint_mp3_dec_destroy","_malloc","_free"]' \
  -sEXPORTED_RUNTIME_METHODS='["cwrap","getValue","setValue","HEAPU8","HEAPF32","HEAP32"]' \
  -sEXPORT_NAME=createGlint
cp LICENSE OPUS-LICENSE "$out/"
if [[ "${GLINT_AAC:-OFF}" == ON ]]; then cp NOTICE "$out/"; fi
ls -lh "$out/glint.wasm"
