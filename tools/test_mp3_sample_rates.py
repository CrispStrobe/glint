#!/usr/bin/env python3
"""Independent MP3 wire/PCM regressions at every supported sample rate.

Foreign LAME streams exercise long and forced-short blocks in mono/stereo.
Hand-built 8 kHz streams cover switched Huffman regions and mixed blocks.
Glint streams are decoded by FFmpeg, with a separate input-quality floor.
Raw decoder comparisons require identical frame counts and high SNR over
the entire output: no alignment search, warm-up removal, or gain fitting.

Requires Python + numpy, FFmpeg, libmp3lame, libmpg123, and a C++17 compiler unless
--decoder supplies an already-built tools/mp3_dec_cli.cpp executable.

Usage: python3 tools/test_mp3_sample_rates.py [path/to/glint_cli]
       python3 tools/test_mp3_sample_rates.py path/to/glint_cli --section encoder --fixed

Default: 75 cases (39 decoder + 36 double-path encoder). --fixed selects
the fixed encoder and its supported long blocks: 18 encoder cases, or 57
with the unchanged 39-case decoder matrix. It never substitutes long
blocks for the foreign forced-short decoder fixtures.
"""

import argparse
import contextlib
import ctypes
import ctypes.util
import json
import math
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import wave

import numpy as np

REPO = Path(__file__).resolve().parent.parent
RATES = (8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000)
DECODER_SNR_FLOOR = 85.0
ENCODER_SNR_FLOOR = 16.0
# CBR streaming output has no rewritten gapless tag: encoder 1104 +
# Layer III synthesis 529. This fixed latency is not an alignment search.
ENCODER_LATENCY = 1633
# Feed the streaming CLI enough trailing silence to drain synthesis delay.
# Every original signal sample is compared; the raw decoder check also
# includes every emitted padding/tail sample, without trimming either side.
ENCODER_TAIL = 2304


def run(command, log, **kwargs):
    result = subprocess.run([str(x) for x in command], capture_output=True,
                            timeout=60, **kwargs)
    Path(str(log) + '.stdout').write_bytes(result.stdout)
    Path(str(log) + '.stderr').write_bytes(result.stderr)
    if result.returncode:
        raise RuntimeError(f"Command failed ({result.returncode}): "
                           f"{' '.join(str(x) for x in command)}\n"
                           f"{result.stderr.decode(errors='replace')[:400]}")
    return result


def signal(rate, channels):
    """Deterministic, nonperiodic PCM with distinct stereo channels."""
    n = rate * 4 // 5
    t = np.arange(n) / rate
    rng = np.random.RandomState(712 + rate + channels)
    samples = []
    for channel in range(channels):
        noise = rng.normal(0, 1, n)
        low = np.convolve(noise, np.ones(5) / 5, mode='same')
        value = (0.24 * np.sin(2 * np.pi * (311 + channel * 137) * t)
                 + 0.11 * np.sin(2 * np.pi * (907 + channel * 193) * t)
                 + 0.025 * low + 0.008 * noise)
        for at in (0.17, 0.39, 0.61):
            start = int(at * rate)
            count = min(int(0.012 * rate), n - start)
            value[start:start + count] += (0.16 * rng.normal(0, 1, count)
                                            * np.exp(-np.arange(count) / (rate * 0.003)))
        samples.append(value)
    return np.rint(np.clip(np.column_stack(samples), -0.85, 0.85)
                   * 32767).astype('<i2')


def write_wav(path, samples, rate):
    with wave.open(str(path), 'wb') as stream:
        stream.setparams((samples.shape[1], 2, rate, 0, 'NONE', 'not compressed'))
        stream.writeframes(samples.tobytes())


class Lame:
    """Use the public LAME C API; the optional command-line frontend is not needed."""
    def __init__(self):
        name = ctypes.util.find_library('mp3lame')
        if not name:
            raise RuntimeError('libmp3lame is required for independent MP3 fixtures')
        self.lib = ctypes.CDLL(name)
        self.lib.lame_init.restype = ctypes.c_void_p
        self.lib.lame_init.argtypes = []
        self.lib.lame_close.argtypes = [ctypes.c_void_p]
        self.lib.lame_close.restype = ctypes.c_int
        self.lib.lame_init_params.argtypes = [ctypes.c_void_p]
        self.lib.lame_init_params.restype = ctypes.c_int
        for name in ('num_channels', 'in_samplerate', 'out_samplerate',
                     'brate', 'mode', 'quality', 'bWriteVbrTag',
                     'no_short_blocks', 'force_short_blocks'):
            function = getattr(self.lib, 'lame_set_' + name)
            function.argtypes = [ctypes.c_void_p, ctypes.c_int]
            function.restype = ctypes.c_int
        short = ctypes.POINTER(ctypes.c_short)
        byte = ctypes.POINTER(ctypes.c_ubyte)
        self.lib.lame_encode_buffer.argtypes = [ctypes.c_void_p, short, short,
                                               ctypes.c_int, byte, ctypes.c_int]
        self.lib.lame_encode_buffer.restype = ctypes.c_int
        self.lib.lame_encode_buffer_interleaved.argtypes = [ctypes.c_void_p, short,
                                                           ctypes.c_int, byte, ctypes.c_int]
        self.lib.lame_encode_buffer_interleaved.restype = ctypes.c_int
        self.lib.lame_encode_flush.argtypes = [ctypes.c_void_p, byte, ctypes.c_int]
        self.lib.lame_encode_flush.restype = ctypes.c_int

    def encode(self, samples, rate, short_blocks):
        context = self.lib.lame_init()
        if not context:
            raise RuntimeError('lame_init failed')
        try:
            channels = samples.shape[1]
            config = {'num_channels': channels, 'in_samplerate': rate,
                      'out_samplerate': rate, 'brate': 128 if channels == 2 else 64,
                      'mode': 1 if channels == 2 else 3, 'quality': 2,
                      'bWriteVbrTag': 0,
                      'force_short_blocks' if short_blocks else 'no_short_blocks': 1}
            for name, value in config.items():
                if getattr(self.lib, 'lame_set_' + name)(context, value) < 0:
                    raise RuntimeError(f'LAME rejected {name}={value}')
            if self.lib.lame_init_params(context) < 0:
                raise RuntimeError('lame_init_params failed')
            count = len(samples)
            size = int(1.25 * count) + 7200
            buffer = (ctypes.c_ubyte * size)()
            pcm = samples.ctypes.data_as(ctypes.POINTER(ctypes.c_short))
            if channels == 2:
                used = self.lib.lame_encode_buffer_interleaved(context, pcm, count, buffer, size)
            else:
                used = self.lib.lame_encode_buffer(context, pcm, pcm, count, buffer, size)
            if used < 0:
                raise RuntimeError(f'LAME encode failed: {used}')
            output = bytes(buffer[:used])
            used = self.lib.lame_encode_flush(context, buffer, size)
            if used < 0:
                raise RuntimeError(f'LAME flush failed: {used}')
            return output + bytes(buffer[:used])
        finally:
            self.lib.lame_close(context)


class Bits:
    def __init__(self, data=b''):
        self.bits = ''.join(f'{byte:08b}' for byte in data)
        self.offset = 0

    def get(self, count):
        value = self.bits[self.offset:self.offset + count]
        if len(value) != count:
            raise ValueError('Truncated MP3 side information')
        self.offset += count
        return int(value, 2) if count else 0

    def put(self, value, count):
        assert 0 <= value < (1 << count)
        self.bits += f'{value:0{count}b}'

    def bytes(self):
        bits = self.bits + '0' * (-len(self.bits) % 8)
        return bytes(int(bits[i:i + 8], 2) for i in range(0, len(bits), 8))


class Mpg123:
    """Independent float decoder for the 24 kHz band-table convention.

    LAME and mpg123 use a long-band boundary of 332. Some FFmpeg releases
    use 330 instead. At 24 kHz, mpg123 is the hard PCM oracle; FFmpeg is
    still decoded, checked for errors/frame count, and reported explicitly.
    Only the installed public API is used; no decoder implementation is
    included in this test. https://www.mpg123.de/api/mpg123_8h.shtml
    """
    def __init__(self):
        name = ctypes.util.find_library('mpg123')
        if not name:
            raise RuntimeError('libmpg123 is required for the independent 24 kHz control')
        self.lib = ctypes.CDLL(name)
        self.lib.mpg123_init.restype = ctypes.c_int
        self.lib.mpg123_init.argtypes = []
        self.lib.mpg123_new.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.c_int)]
        self.lib.mpg123_new.restype = ctypes.c_void_p
        self.lib.mpg123_delete.argtypes = [ctypes.c_void_p]
        self.lib.mpg123_delete.restype = None
        self.lib.mpg123_format_none.argtypes = [ctypes.c_void_p]
        self.lib.mpg123_format.argtypes = [ctypes.c_void_p, ctypes.c_long, ctypes.c_int, ctypes.c_int]
        self.lib.mpg123_open.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        self.lib.mpg123_getformat.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_long),
                                            ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int)]
        self.lib.mpg123_read.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t,
                                       ctypes.POINTER(ctypes.c_size_t)]
        if self.lib.mpg123_init() != 0:
            raise RuntimeError('mpg123_init failed')

    def decode(self, path, rate, channels):
        error = ctypes.c_int()
        context = self.lib.mpg123_new(None, ctypes.byref(error))
        if not context:
            raise RuntimeError(f'mpg123_new failed: {error.value}')
        try:
            if self.lib.mpg123_format_none(context) != 0 or self.lib.mpg123_format(context, rate, channels, 0x200) != 0:
                raise RuntimeError('mpg123 could not select float32 output')
            if self.lib.mpg123_open(context, os.fsencode(path)) != 0:
                raise RuntimeError('mpg123_open failed')
            output = []
            buffer = ctypes.create_string_buffer(65536)
            while True:
                done = ctypes.c_size_t()
                status = self.lib.mpg123_read(context, buffer, len(buffer), ctypes.byref(done))
                output.append(buffer.raw[:done.value])
                if status == -11:  # MPG123_NEW_FORMAT
                    actual_rate, actual_channels, encoding = ctypes.c_long(), ctypes.c_int(), ctypes.c_int()
                    if self.lib.mpg123_getformat(context, ctypes.byref(actual_rate), ctypes.byref(actual_channels), ctypes.byref(encoding)) != 0:
                        raise RuntimeError('mpg123_getformat failed')
                    if (actual_rate.value, actual_channels.value, encoding.value) != (rate, channels, 0x200):
                        raise ValueError('mpg123 returned an unexpected PCM format')
                elif status == -12:  # MPG123_DONE
                    break
                elif status != 0:
                    raise RuntimeError(f'mpg123_read failed: {status}')
            return np.frombuffer(b''.join(output), dtype=np.float32).reshape(-1, channels)
        finally:
            self.lib.mpg123_delete(context)


def frames(data):
    """Parse elementary frame boundaries and actual block types independently."""
    offset = 0
    if data[:3] == b'ID3':
        size = 0
        for byte in data[6:10]:
            size = (size << 7) | (byte & 127)
        offset = 10 + size
    result = []
    while offset < len(data):
        header = data[offset:offset + 4]
        if len(header) != 4 or header[0] != 255 or header[1] & 224 != 224:
            raise ValueError(f'Invalid MP3 header at byte {offset}')
        version = (header[1] >> 3) & 3
        index = (header[2] >> 2) & 3
        bitrate_index = header[2] >> 4
        if ((header[1] >> 1) & 3) != 1 or version not in (0, 2, 3) or index == 3 or not 1 <= bitrate_index <= 14:
            raise ValueError('Unsupported MP3 frame header')
        mpeg1 = version == 3
        rate = (44100, 48000, 32000)[index] // (1 if mpeg1 else 2 if version == 2 else 4)
        bitrates = ((0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320)
                    if mpeg1 else (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160))
        length = (144000 if mpeg1 else 72000) * bitrates[bitrate_index] // rate + ((header[2] >> 1) & 1)
        channels = 1 if header[3] >> 6 == 3 else 2
        side_size = (17 if channels == 1 else 32) if mpeg1 else (9 if channels == 1 else 17)
        begin = offset + 4 + (0 if header[1] & 1 else 2)
        if offset + length > len(data):
            raise ValueError('Truncated MP3 frame')
        side = Bits(data[begin:begin + side_size])
        side.get(9 if mpeg1 else 8)
        side.get((5 if channels == 1 else 3) if mpeg1 else channels)
        if mpeg1:
            side.get(4 * channels)
        blocks = []
        for _ in range((2 if mpeg1 else 1) * channels):
            side.get(12 + 9 + 8 + (4 if mpeg1 else 9))
            switching = side.get(1)
            if switching:
                block, mixed = side.get(2), side.get(1)
                side.get(10 + 9)
            else:
                block, mixed = 0, 0
                side.get(15 + 4 + 3)
            side.get(3 if mpeg1 else 2)
            blocks.append((block, mixed))
        result.append({'offset': offset, 'bytes': length, 'rate': rate,
                       'channels': channels, 'samples': 1152 if mpeg1 else 576,
                       'blocks': blocks})
        offset += length
    if not result:
        raise ValueError('MP3 contains no frames')
    return result


def boundary_fixture(channels, mixed):
    """8 kHz switched frames with table 1 below, table 0 above the boundary.

    A nonzero coefficient at line 54 tests the 72-line mixed/short region;
    line 90 in start/stop blocks tests their 108-line region. No reservoir,
    scalefactors, metadata tags, or external media are involved.
    """
    output = bytearray()
    for block in (0, 1, 2, 2, 3, 0) * 2:
        side, main = Bits(), Bits()
        side.put(0, 8)
        side.put(0, channels)
        for channel in range(channels):
            line = (54 if block == 2 else 90) - 4 * channel
            pairs = line // 2 + 1
            side.put(pairs + 2, 12)
            side.put(pairs, 9)
            side.put(210, 8)
            side.put(0, 9)
            side.put(int(block != 0), 1)
            if block:
                side.put(block, 2)
                side.put(int(mixed and block == 2), 1)
                side.put(1, 5)
                side.put(0, 5)
                side.put(0, 9)
            else:
                for _ in range(3):
                    side.put(1, 5)
                side.put(7, 4)
                side.put(0, 3)
            side.put(0, 2)
            # Table 1: (0,0) -> 1; (1,0) -> 01 plus its sign bit.
            for _ in range(pairs - 1):
                main.put(1, 1)
            main.put(1, 2)
            main.put(channel, 1)
        header = bytes((0xff, 0xe3, 0x28, 0xc0 if channels == 1 else 0))
        frame = header + side.bytes() + main.bytes()
        assert len(side.bytes()) == (9 if channels == 1 else 17)
        output.extend(frame + bytes(144 - len(frame)))
    return bytes(output)


def snr(reference, actual):
    if reference.shape != actual.shape or not reference.size:
        raise ValueError(f'PCM shape mismatch: {actual.shape} != {reference.shape}')
    if not np.isfinite(reference).all() or not np.isfinite(actual).all():
        raise ValueError('Non-finite PCM')
    reference = reference.astype(np.float64)
    actual = actual.astype(np.float64)
    energy = float(np.sum(reference * reference))
    if energy <= 0:
        raise ValueError('Reference PCM has no signal')
    error = float(np.sum((actual - reference) ** 2))
    return 10 * math.log10(energy / max(error, 1e-30))


def decode_pair(decoder, mp3, directory, rate, channels, oracle):
    metadata = frames(mp3.read_bytes())
    if any(f['rate'] != rate or f['channels'] != channels for f in metadata):
        raise ValueError('Encoded MP3 rate/channels do not match the requested format')
    ours, reference = mp3.with_suffix('.glint.f32'), mp3.with_suffix('.ffmpeg.f32')
    run([decoder, mp3, ours], directory / (mp3.stem + '.glint'))
    run(['ffmpeg', '-nostdin', '-v', 'error', '-xerror', '-y', '-i', mp3,
         '-map', '0:a:0', '-c:a', 'pcm_f32le', '-f', 'f32le', reference],
        directory / (mp3.stem + '.ffmpeg'))
    expected = sum(f['samples'] for f in metadata)
    actual = np.fromfile(ours, dtype='<f4').reshape(-1, channels)
    pcm = np.fromfile(reference, dtype='<f4').reshape(-1, channels)
    if len(actual) != expected or len(pcm) != expected:
        raise ValueError(f'Raw PCM frame count: glint={len(actual)}, '
                         f'ffmpeg={len(pcm)}, headers={expected}')
    ffmpeg_snr = snr(pcm, actual)
    if rate == 24000:
        pcm = oracle.decode(mp3, rate, channels)
        pcm.astype('<f4').tofile(mp3.with_suffix('.mpg123.f32'))
        if len(pcm) != expected:
            raise ValueError(f'mpg123 raw frame count {len(pcm)} != {expected}')
    value = snr(pcm, actual)
    if value < DECODER_SNR_FLOOR:
        raise ValueError(f'Unaligned decoder SNR {value:.2f} dB < {DECODER_SNR_FLOOR}')
    return pcm, metadata, {'decoder_snr_db': value, 'ffmpeg_snr_db': ffmpeg_snr,
                           'oracle': 'mpg123' if rate == 24000 else 'ffmpeg'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('encoder', nargs='?', type=Path, default=REPO / 'build/glint_cli')
    parser.add_argument('--decoder', type=Path, help='Prebuilt raw-frame MP3 decoder CLI')
    parser.add_argument('--section', choices=('all', 'decoder', 'encoder'), default='all')
    parser.add_argument('--fixed', action='store_true',
                        help='Use the fixed encoder path and test long blocks only')
    parser.add_argument('--work-dir', type=Path, help='New directory in which to retain fixtures and logs')
    parser.add_argument('--json', type=Path, help='Write machine-readable results')
    args = parser.parse_args()
    if not shutil.which('ffmpeg'):
        parser.error('FFmpeg is required')
    results = []
    manager = (contextlib.nullcontext(str(args.work_dir)) if args.work_dir
               else tempfile.TemporaryDirectory(prefix='glint-mp3-rates-'))
    if args.work_dir:
        args.work_dir.mkdir(parents=True, exist_ok=False)
    with manager as temp:
        directory = Path(temp)
        oracle = Mpg123()
        decoder = args.decoder
        if decoder is None:
            decoder = directory / 'mp3dec'
            run(shlex.split(os.environ.get('CXX', 'c++')) + ['-std=c++17', '-O2', '-I', REPO / 'src',
                REPO / 'tools/mp3_dec_cli.cpp', REPO / 'src/mp3_decoder.cpp', '-o', decoder], directory / 'compile')

        def case(name, function):
            try:
                detail = function()
                results.append({'name': name, 'status': 'pass', **detail})
                print(f'PASS {name}: {detail}', flush=True)
            except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired) as error:
                results.append({'name': name, 'status': 'fail', 'error': str(error)})
                print(f'FAIL {name}: {error}', flush=True)

        if args.section != 'encoder':
            lame = Lame()
            for rate in RATES:
                for channels in (1, 2):
                    samples = signal(rate, channels)
                    for short in (False, True):
                        name = f'lame-{rate}-{channels}ch-' + ('short' if short else 'long')

                        def foreign(name=name, samples=samples, rate=rate, channels=channels, short=short):
                            mp3 = directory / (name + '.mp3')
                            mp3.write_bytes(lame.encode(samples, rate, short))
                            _, metadata, metrics = decode_pair(decoder, mp3, directory, rate, channels, oracle)
                            blocks = [block for frame in metadata for block, _ in frame['blocks']]
                            if short and 2 not in blocks or not short and any(block != 0 for block in blocks):
                                raise ValueError('LAME did not emit the requested block type')
                            return {**metrics, 'mp3_frames': len(metadata), 'short_granules': blocks.count(2)}
                        case(name, foreign)
            for channels, mixed in ((1, False), (1, True), (2, True)):
                name = f'boundary-8000-{channels}ch-' + ('mixed' if mixed else 'switched')

                def boundary(name=name, channels=channels, mixed=mixed):
                    mp3 = directory / (name + '.mp3')
                    mp3.write_bytes(boundary_fixture(channels, mixed))
                    _, metadata, metrics = decode_pair(decoder, mp3, directory, 8000, channels, oracle)
                    return {**metrics, 'mp3_frames': len(metadata)}
                case(name, boundary)

        if args.section != 'decoder':
            for rate in RATES:
                for channels in (1, 2):
                    samples = signal(rate, channels)
                    wav = directory / f'input-{rate}-{channels}ch.wav'
                    padded = np.pad(samples, ((0, ENCODER_TAIL), (0, 0)))
                    write_wav(wav, padded, rate)
                    for short in ((False,) if args.fixed else (False, True)):
                        name = f'glint-{rate}-{channels}ch-' + ('fixed' if args.fixed else 'short' if short else 'speed')

                        def encoded(name=name, samples=samples, wav=wav, rate=rate, channels=channels, short=short):
                            mp3 = directory / (name + '.mp3')
                            env = dict(os.environ)
                            env.pop('GLINT_FORCE_SHORT', None)
                            if short:
                                env['GLINT_FORCE_SHORT'] = '1'
                            bitrate = (128 if channels == 2 else 64) if rate < 32000 else (192 if channels == 2 else 128)
                            run([args.encoder.resolve(), wav, mp3, '-b', bitrate,
                                 '-m', 'joint' if channels == 2 else 'mono', '-p', 'fixed' if args.fixed else 'double',
                                 '-q', 'best' if short else 'speed'], directory / (name + '.encode'), env=env)
                            pcm, metadata, metrics = decode_pair(decoder, mp3, directory, rate, channels, oracle)
                            blocks = [block for frame in metadata for block, _ in frame['blocks']]
                            if short and 2 not in blocks:
                                raise ValueError('Forced-short encoder fixture contains no short blocks')
                            stop = ENCODER_LATENCY + len(samples)
                            if len(pcm) < stop:
                                raise ValueError('Encoder flush did not retain the complete input')
                            quality = snr(samples.astype(np.float64) / 32768, pcm[ENCODER_LATENCY:stop])
                            if quality < ENCODER_SNR_FLOOR:
                                raise ValueError(f'Independent encoder SNR {quality:.2f} dB < {ENCODER_SNR_FLOOR}')
                            return {**metrics, 'encoder_snr_db': quality,
                                    'encoder_source_frames': len(samples), 'encoder_tail_frames': ENCODER_TAIL,
                                    'mp3_frames': len(metadata), 'short_granules': blocks.count(2)}
                        case(name, encoded)

    summary = {'cases': results, 'failures': sum(r['status'] != 'pass' for r in results)}
    if args.json:
        args.json.write_text(json.dumps(summary, indent=2, allow_nan=False) + '\n')
    print(f"{'FAIL' if summary['failures'] else 'PASS'}: {len(results)} cases, {summary['failures']} failures")
    return bool(summary['failures'])


if __name__ == '__main__':
    raise SystemExit(main())
