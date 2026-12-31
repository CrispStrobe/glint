# WASM builds

The checked-in release module excludes AAC. Build from the repository root
with Emscripten 6.0.2 and CMake. Keep optional AAC-LC builds outside the
tracked directory. Ship the licenses from the chosen output directory.

```sh
bash bindings/wasm/build.sh
node bindings/wasm/test-stream.mjs OFF
out=$(mktemp -d)
GLINT_AAC=ON GLINT_WASM_OUT="$out" bash bindings/wasm/build.sh
cp bindings/wasm/test-stream.mjs "$out/"
node "$out/test-stream.mjs" ON
```

Check `_glint_has_aac()` before offering ADTS. The optional encoder emits
AAC-LC only. Do not infer the AAC profile of arbitrary container files from
their extension. No HE-AAC, SBR, PS or xHE-AAC encoding is implemented.

## Streaming

Use one `_stream_open(format, sampleRate, channels, kbps)` handle per job.
Use native codec rates, mono or stereo, and 48 kHz for Opus. Push 1 to 32768
interleaved float frames per call to `_stream_push(handle, ptr, frames, last)`.
Set last on the final nonempty block. A negative result indicates failure.
Copy the returned byte count from `_stream_data(handle)` before another call.
For MP3, prepend the Info frame from `_stream_tag(handle)` and the same data
accessor after the last block. Always call `_stream_close(handle)`. Use the
exported MP3 and AAC frame decoder functions as documented in glint.h.
