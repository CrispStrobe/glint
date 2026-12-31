#!/usr/bin/env python3
"""Regenerate Glint's AAC tables from pinned VisualOn sources. See docs/AAC_TABLES.md."""
import argparse
import hashlib
import itertools
from pathlib import Path
import re
import tempfile
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
NOTICE = ROOT / 'NOTICE'
HEADER = ROOT / 'src/aac_tables.hpp'
VO = 'a277487e051e92e99a532294eed3c673f4d879f2'
ROM = 'aacenc/src/aac_rom.c'
TNS = 'aacenc/src/tns.c'
FILES = {
    ROM: 'bebae3b53f4de70055c6328a24e3fc3172f3b15d40eb9e4556d6d8c2d91cb8b6',
    TNS: 'efb48e5a89a2e4a886d838630c2c95a865cda422d9e29e02079e9014e46c566b',
    'NOTICE': 'e2ae60e14bece975eeab49210fcaf4ee529b77e6ca13e7d6556b6bb203897b31',
    'COPYING': '8b3f1762349248d444ab9acbafe73941254e36e1064954da56bb9ddbd5873ddb',
}


def rate_candidates():
    return [base // divisor for divisor in (1, 2, 4, 8)
            for base in (96000, 88200, 64000)]


def domains():
    # Assume the first five pairs of books share alphabets within each pair.
    for number in range(1, 12):
        dimension = 4 if number <= 4 else 2
        maximum = (1, 2, 4, 7, 12, 16)[(number - 1) // 2]
        signed = number in (1, 2, 5, 6)
        values = range(-maximum if signed else 0, maximum + 1)
        yield str(number), list(itertools.product(values, repeat=dimension))
    yield 'sf', [(delta,) for delta in range(-60, 61)]


def require(condition, label):
    if not condition:
        raise ValueError(label)


def fields(obj, keys, label):
    require(type(obj) is dict and obj.keys() == set(keys), label)


def offsets(widths, length):
    require(type(widths) is list and all(type(n) is int and n > 0 and n % 4 == 0
                                         for n in widths), 'invalid band width')
    result = [0, *itertools.accumulate(widths)]
    require(result[-1] == length, 'band widths do not cover window')
    return result


def codebook(entries, alphabet):
    require(type(entries) is list and len(entries) == len(alphabet), 'wrong book size')
    words = {}
    for entry in entries:
        fields(entry, ['symbol', 'bits'], 'invalid entry')
        symbol, bits = entry['symbol'], entry['bits']
        require(type(symbol) is list and all(type(v) is int for v in symbol), 'invalid symbol')
        require(type(bits) is str and 0 < len(bits) <= 32 and set(bits) <= {'0', '1'}, 'invalid codeword')
        words[tuple(symbol)] = bits
    require(words.keys() == set(alphabet), 'missing, repeated or unknown symbol')
    ordered = sorted(words.values())
    require(all(not b.startswith(a) for a, b in zip(ordered, ordered[1:])),
            'duplicate or prefix collision')
    depth = max(map(len, ordered))
    require(sum(1 << (depth - len(w)) for w in ordered) == 1 << depth, 'incomplete tree')
    return [dict(symbol=s, length=len(words[s]), code=int(words[s], 2)) for s in alphabet]


def convert(data):
    fields(data, ['source', 'rates', 'books'], 'invalid input structure')
    source = data['source']
    fields(source, ['edition', 'rates', 'bands', 'tns', 'books'], 'missing provenance')
    require(all(type(s) is str and s.strip() for s in source.values()), 'empty provenance')
    rates = data['rates']
    require(type(rates) is list and len(rates) == len(rate_candidates()), 'wrong rate count')
    result = dict(source=source, rates=[], books={})
    for i, (row, hz) in enumerate(zip(rates, rate_candidates())):
        fields(row, ['hz', 'long', 'short'], 'invalid rate fields')
        require(type(row['hz']) is int and row['hz'] == hz, f'rate mismatch at index {i}')
        record = dict(index=i, hz=hz)
        for key, length in [('long', 1024), ('short', 128)]:
            window = row[key]
            fields(window, ['widths', 'tns_max_bands'], 'invalid window fields')
            bounds = offsets(window['widths'], length)
            limit = window['tns_max_bands']
            require(type(limit) is int and 0 < limit < len(bounds), 'invalid TNS band limit')
            record[key] = dict(offsets=bounds, tns_max_bands=limit)
        result['rates'].append(record)
    alphabets = dict(domains())
    fields(data['books'], alphabets, 'wrong codebook names')
    for key, symbols in alphabets.items():
        try:
            result['books'][key] = codebook(data['books'][key], symbols)
        except ValueError as exc:
            raise ValueError(f'book {key}: {exc}') from exc
    return result


def header(data, digest):
    rows = data['rates']
    books = data['books']
    lines = ['// Generated from table input, SHA-256 ' + digest,
             '// Structural validation only. See the input for source references.',
             '#pragma once', '#include <stdint.h>', 'namespace glint::aac_tables {',
             f'inline constexpr int kNumSampleRates = {len(rows)};']

    def array(kind, name, items):
        values = list(map(str, items))
        lines.append(f'inline constexpr {kind} {name}[{len(values)}] = {{')
        for i in range(0, len(values), 12):
            lines.append('    ' + ', '.join(values[i:i + 12]) + ',')
        lines.append('};')

    array('int', 'kSampleRates', (r['hz'] for r in rows))
    for window, capacity in [('long', 52), ('short', 15)]:
        label = window.title()
        parts = [r[window] for r in rows]
        counts = [len(p['offsets']) - 1 for p in parts]
        require(max(counts) <= capacity, f'{window} bands exceed Glint capacity')
        array('uint8_t', 'kNumSwb' + label, counts)
        array('uint8_t', 'kTnsMaxBands' + label, (p['tns_max_bands'] for p in parts))
        names = []
        for i, part in enumerate(parts):
            name = f'bandStart{label}{i}'
            array('uint16_t', name, part['offsets'])
            names.append(name)
        array('const uint16_t*', 'kSwbOffset' + label, names)

    spectral = [books[str(n)] for n in range(1, 12)]
    array('uint8_t', 'kBookDim', (len(b[0]['symbol']) for b in spectral))
    array('uint8_t', 'kBookLav', (max(b[-1]['symbol']) for b in spectral))
    array('uint8_t', 'kBookSigned', (int(min(b[0]['symbol']) < 0) for b in spectral))
    array('uint16_t', 'kBookSize', map(len, spectral))
    for key, book in books.items():
        limit = 19 if key == 'sf' else 16
        require(max(e['length'] for e in book) <= limit, f'book {key} exceeds Glint code width')
    for kind, field, suffix in [('uint8_t', 'length', 'Bits'), ('uint16_t', 'code', 'Codes')]:
        names = []
        for number, book in enumerate(spectral, 1):
            name = f'kSpec{suffix}{number}'
            array(kind, name, (entry[field] for entry in book))
            names.append(name)
        array('const ' + kind + '*', 'kSpec' + suffix, names)
        array('uint32_t' if field == 'code' else kind, 'kScf' + suffix,
              (entry[field] for entry in books['sf']))
    lines.append('} // namespace glint::aac_tables')
    return '\n'.join(lines) + '\n'


def verify(raw, expected, name):
    require(hashlib.sha256(raw).hexdigest() == expected, f'Unexpected input digest for {name}')
    return raw


def array(source, name):
    # Only called with the two verified C inputs. Reject expressions and
    # non-integer initializers rather than silently dropping any terms.
    match = re.search(r'\b' + re.escape(name) + r'\s*(?:\[[^]]*\]\s*)+=\s*\{(.*?)\}\s*;', source, re.S)
    require(match is not None, f'Missing {name}')
    body = re.sub(r'/\*.*?\*/|//[^\n]*', '', match[1], flags=re.S)
    values = body.replace('{', '').replace('}', '').strip().rstrip(',').split(',')
    return [int(v.strip(), 0) for v in values]


def inputs(folder):
    files = {path: verify((folder/path).read_bytes(), digest, path) for path, digest in FILES.items()}
    rom = files[ROM].decode('latin1')
    tns = files[TNS].decode('latin1')
    rates = [dict(hz=hz) for hz in array(rom, 'sampRateTab')]
    for window in ('Long', 'Short'):
        offsets = array(rom, 'sfBandTab' + window)
        starts = array(rom, 'sfBandTab' + window + 'Offset')
        counts = array(rom, 'sfBandTotal' + window)
        limits = array(tns, 'tnsMaxBands' + window + 'MainLow')
        require(len(starts) == len(counts) == len(limits) == len(rates) == 12, 'rate count')
        for rate, start, count, limit in zip(rates, starts, counts, limits):
            bands = offsets[start:start+count+1]
            require(len(bands) == count+1 and bands[0] == 0, 'bad partition')
            rate[window.lower()] = dict(widths=[y-x for x,y in zip(bands, bands[1:])],
                                        tns_max_bands=limit)
    books = {}
    for key, symbols in domains():
        suffix = 'scf' if key == 'sf' else key
        codes = array(rom, 'huff_ctab' + suffix)
        if key in ('sf', '11'):
            lengths = array(rom, 'huff_ltab' + suffix)
        else:
            # VisualOn packs consecutive odd/even book lengths high/low.
            first = (int(key) - 1) // 2 * 2 + 1
            pair = array(rom, f'huff_ltab{first}_{first+1}')
            lengths = [x >> 8 if int(key) == first else x & 255 for x in pair]
        require(len(lengths) == len(codes) == len(symbols), 'book size ' + key)
        entries = []
        for symbol, code, length in zip(symbols, codes, lengths):
            require(0 < length <= 32 and 0 <= code < 1 << length, 'invalid code ' + key)
            entries.append(dict(symbol=list(symbol), bits=format(code, f'0{length}b')))
        books[key] = entries
    refs = dict(edition=VO, rates=ROM, bands=ROM, tns=TNS, books=ROM)
    data = convert(dict(source=refs, rates=rates, books=books))
    text = ('VisualOn AAC tables\nCopyright 2003-2010, VisualOn, Inc.\n'
            'SPDX-License-Identifier: Apache-2.0\n'
            f'https://github.com/mstorsjo/vo-aacenc/tree/{VO}\n'
            'Modified for Glint by CrispAudio contributors. Extracted the numeric tables\n'
            'from aacenc/src/aac_rom.c and aacenc/src/tns.c, unpacked code lengths,\n'
            'and reorganized the bands and codebooks into C++17 arrays.\n')
    digest = hashlib.sha256(files[ROM] + files[TNS]).hexdigest()
    cpp = ''.join('// ' + line + '\n' for line in text.splitlines()) + header(data, digest)
    notice = text.encode() + b'\nUpstream NOTICE follows.\n\n' + files['NOTICE']
    return cpp.encode(), notice


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--srcdir', type=Path, help='local pinned vo-aacenc tree')
    source.add_argument('--fetch', action='store_true', help='download the four pinned files')
    parser.add_argument('--check', action='store_true', help='compare without writing')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as work:
        folder = args.srcdir or Path(work)
        if args.fetch:
            for name in FILES:
                path = folder / name
                path.parent.mkdir(parents=True, exist_ok=True)
                url = f'https://raw.githubusercontent.com/mstorsjo/vo-aacenc/{VO}/{name}'
                with urlopen(url, timeout=30) as response:
                    path.write_bytes(response.read())
        cpp, notice = inputs(folder)
    for target, raw in [(HEADER, cpp), (NOTICE, notice)]:
        if args.check:
            require(target.read_bytes() == raw, f'Reproduction mismatch: {target}')
        else:
            target.write_bytes(raw)
        print(hashlib.sha256(raw).hexdigest(), target.relative_to(ROOT))


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError) as error:
        raise SystemExit(str(error))
