#!/usr/bin/env python3
"""Parse a Doom 3 Xbox .gfc catalog (big-endian) - layout derived in task 162 from the retail files + the xbe reader.
Layout: header {u32 version 0x8008, u32 gob_size, u32 n_chunks, u32 n_files}
        chunks[n_chunks] {u32 stored_size, u32 gob_offset, u32 next_chunk (0x7fff = last)}
        chunk_check[n_chunks] u32
        files[n_files] {u32 name_crc, u32 size, u32 first_chunk}
        names[n_files] 264-byte NUL-terminated path (0xCC padding)
Usage: python3 -I gfc.py FILE.gfc [--list] [--grep REGEX] [--chunk BYTES]"""
import struct, sys, re, math, collections

NAME_LEN = 264
END = 0x7fff
ENDS = (END, 0xffffffff)

def parse(path):
    d = open(path, "rb").read()
    if len(d) < 16: raise ValueError("truncated catalog header")
    ver, gob_size, nc, nf = struct.unpack_from(">4I", d, 0)
    if ver != 0x8008 or 16 + 16 * nc + (12 + NAME_LEN) * nf != len(d):
        raise ValueError("invalid catalog version or length")
    o = 16
    chunks = [struct.unpack_from(">3I", d, o + 12 * i) for i in range(nc)]; o += 12 * nc
    check = list(struct.unpack_from(">%dI" % nc, d, o)); o += 4 * nc
    files = [struct.unpack_from(">3I", d, o + 12 * i) for i in range(nf)]; o += 12 * nf
    names = []
    for i in range(nf):
        raw = d[o + NAME_LEN * i:o + NAME_LEN * (i + 1)]
        names.append(raw.split(b"\0")[0].decode("latin1"))
    for size, off, nxt in chunks:
        if size == 0 or off + size > gob_size or (nxt not in ENDS and nxt >= nc):
            raise ValueError("invalid chunk bounds or link")
    out = []
    for (crc, size, first), name in zip(files, names):
        chain, seen, c = [], set(), first
        while c not in ENDS:
            if c >= nc or c in seen: raise ValueError("invalid or cyclic chunk chain")
            seen.add(c)
            chain.append(c); c = chunks[c][2]
        if chain and size > 65536 * len(chain): raise ValueError("member exceeds chunk capacity")
        stored = sum(chunks[c][0] for c in chain)
        out.append(dict(name=name, crc=crc, size=size, chain=chain, stored=stored,
                        gob_off=chunks[chain[0]][1] if chain else None))
    return dict(version=ver, gob_size=gob_size, n_chunks=nc, n_files=nf, chunks=chunks, check=check, files=out)

def fit_chunk(cat):
    """Smallest power-of-two chunk size (uncompressed) consistent with every file's chain length."""
    for p in range(10, 21):
        x = 1 << p
        if all(len(f["chain"]) == max(1, math.ceil(f["size"] / x)) for f in cat["files"] if f["chain"]): return x
    return None

if __name__ == "__main__":
    cat = parse(sys.argv[1]); args = sys.argv[2:]
    print(f"version {cat['version']:#x} gob_size {cat['gob_size']} chunks {cat['n_chunks']} files {cat['n_files']}"
          f" chunk_unc {fit_chunk(cat)}")
    tot = sum(f['size'] for f in cat['files']); st = sum(f['stored'] for f in cat['files'])
    print(f"total size {tot} stored {st} ratio {st / max(tot, 1):.3f}")
    ext = collections.Counter(f['name'].rsplit('.', 1)[-1].lower() for f in cat['files'])
    print("extensions:", ", ".join(f"{k}:{v}" for k, v in ext.most_common(40)))
    rx = re.compile(args[args.index('--grep') + 1], re.I) if '--grep' in args else None
    if '--list' in args or rx:
        for f in cat['files']:
            if rx and not rx.search(f['name']): continue
            print(f"{f['gob_off']:#010x} {f['size']:9d} {f['stored']:9d} {len(f['chain']):3d}ch {f['crc']:08x} {f['name']}")
