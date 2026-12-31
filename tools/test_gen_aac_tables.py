"""Synthetic tests for the pinned AAC table generator."""
from pathlib import Path
import subprocess
import tempfile
import unittest

from gen_aac_tables import codebook, convert, domains, header, inputs, offsets, rate_candidates


def synthetic_source():
    # Build unrelated complete binary trees by splitting shallow leaves.
    books = {}
    for key, alphabet in domains():
        leaves = ['']
        while len(leaves) < len(alphabet):
            leaf = leaves.pop(0)
            leaves.extend([leaf + '0', leaf + '1'])
        books[key] = [dict(symbol=list(s), bits=w) for s, w in zip(alphabet, leaves)][::-1]
    return dict(source=dict.fromkeys(('edition', 'rates', 'bands', 'tns', 'books'), 'test only'),
                rates=[dict(hz=hz, long=dict(widths=[512, 512], tns_max_bands=2),
                            short=dict(widths=[128], tns_max_bands=1)) for hz in rate_candidates()],
                books=books)


class Tests(unittest.TestCase):
    def test_digest(self):
        with tempfile.TemporaryDirectory() as folder:
            rom = Path(folder) / 'aacenc/src/aac_rom.c'
            rom.parent.mkdir(parents=True)
            rom.write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError, 'Unexpected input digest'):
                inputs(Path(folder))

    def test_convert(self):
        result = convert(synthetic_source())
        self.assertEqual(result['rates'][0]['long']['offsets'], [0, 512, 1024])
        self.assertEqual(result['books']['7'][0], dict(symbol=(0, 0), code=0, length=6))

    def test_codes(self):
        for words in [('0', '0'), ('0', '01'), ('0', '11'), ('', '1'), ('0', '2')]:
            with self.subTest(words=words), self.assertRaises(ValueError):
                codebook([dict(symbol=[i], bits=w) for i, w in enumerate(words)], [(0,), (1,)])

    def test_reject(self):
        for widths in ([3, 5], [4], [-4, 12], [8, 0]):
            with self.assertRaises(ValueError):
                offsets(widths, 8)
        for field, value in [('hz', 1), ('short', dict(widths=[128], tns_max_bands=2))]:
            data = synthetic_source()
            data['rates'][0][field] = value
            with self.assertRaises(ValueError):
                convert(data)
        data = synthetic_source()
        data['books']['sf'][0]['symbol'] = [0]
        with self.assertRaises(ValueError):
            convert(data)
        with self.assertRaises(ValueError):
            convert({})


class Adapter(unittest.TestCase):
    def test_api(self):
        data = convert(synthetic_source())
        output = header(data, 'synthetic')
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'probe.cpp'
            (Path(folder) / 'aac_tables.hpp').write_text(output, encoding='utf-8')
            source.write_text("""
#include "aac_tables.hpp"
using namespace glint::aac_tables;
static_assert(kNumSampleRates == 12);
static_assert(kBookDim[0] == 4 && kBookDim[10] == 2);
static_assert(kBookSigned[0] && !kBookSigned[2]);
static_assert(kBookLav[10] == 16 && kBookSize[10] == 289);
static_assert(kSpecBits[0][0] == 6 && kSpecCodes[0][0] == 17);
static_assert(kScfBits[0] == 6 && kScfCodes[0] == 57);
static_assert(kSwbOffsetLong[11][1] == 512 && kNumSwbLong[11] == 2);
static_assert(kSwbOffsetShort[0][1] == 128 && kTnsMaxBandsShort[0] == 1);
""", encoding='utf-8')
            subprocess.run(['c++', '-std=c++17', '-fsyntax-only', str(source)], check=True)

    def test_capacity(self):
        data = convert(synthetic_source())
        data['books']['11'][0]['length'] = 17
        with self.assertRaisesRegex(ValueError, 'code width'):
            header(data, 'synthetic')
        data = synthetic_source()
        data['rates'][0]['short']['widths'] = [4] * 32
        with self.assertRaisesRegex(ValueError, 'capacity'):
            header(convert(data), 'synthetic')


if __name__ == '__main__':
    unittest.main()
