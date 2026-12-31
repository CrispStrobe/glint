# Reproducing the AAC-LC tables

Glint ships a generated C++17 header, so normal builds work offline.
Run these commands from the repository root with Python 3.9+ and a C++17 compiler.

```sh
python3 -B tools/test_gen_aac_tables.py
python3 -B tools/gen_aac_tables.py --fetch --check
```

The check downloads four files from VisualOn
[vo-aacenc revision a277487](https://github.com/mstorsjo/vo-aacenc/tree/a277487e051e92e99a532294eed3c673f4d879f2)
into a temporary directory. For an offline check, replace `--fetch` with
`--srcdir /path/to/vo-aacenc`. Both modes verify the four SHA-256 digests in
[the generator](../tools/gen_aac_tables.py) before parsing any tables.
The check compares both outputs byte for byte. Omit `--check` to rewrite
`src/aac_tables.hpp` and `NOTICE`.

- [aac_rom.c](https://github.com/mstorsjo/vo-aacenc/blob/a277487e051e92e99a532294eed3c673f4d879f2/aacenc/src/aac_rom.c)
  supplies twelve sample rates, long and short scalefactor band partitions,
  eleven spectral Huffman books and the scalefactor book. Books 1 through
  10 pack the odd and even code lengths into high and low bytes.
- [tns.c](https://github.com/mstorsjo/vo-aacenc/blob/a277487e051e92e99a532294eed3c673f4d879f2/aacenc/src/tns.c#L50-L54)
  supplies the long and short TNS limits.
- The generator verifies `COPYING` and `NOTICE`. The generated [NOTICE](../NOTICE)
  describes the modifications and includes VisualOn's notice and Apache-2.0
  terms. Keep it alongside [LICENSE](../LICENSE) when redistributing the
  tables in source or binary form, including WebAssembly.

The generator enumerates symbol tuples in lexicographic order and checks
the sample rate order, 1024/128 window coverage, TNS bounds, complete
prefix trees and C++ array limits. The header records the SHA-256 digest
of the raw bytes of `aac_rom.c` followed by `tns.c`. Synthetic tests cover
invalid inputs and compile a C++ probe. These structural checks alone
cannot establish AAC conformance.

Earlier releases used a two-source generator described in the historical
experiment log. The current generator only reads VisualOn data. The tracked
header is used solely for comparison in check mode.
