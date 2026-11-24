#!/usr/bin/env python3
"""Extract members of a Doom 3 Xbox .gob using its .gfc catalog (task 162). Read-only on inputs.
Chunks are STBLz + zlib stream + ENBL (retail verified), <= 64 KB decoded each, chained by the
catalog's next-chunk field. Works on a full .gob or on a byte-range dump of one (pass --base = gob offset of the dump).
Usage: python3 -I gob_extract.py CAT.gfc GOB_OR_RANGE OUTDIR [--grep REGEX] [--base HEX]
       python3 -I gob_extract.py --selftest"""
import os, sys, re, zlib, struct
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gfc

def member(cat, blob, f, base=0):
    out = bytearray()
    for c in f["chain"]:
        size, off, _ = cat["chunks"][c]
        if off < base: raise ValueError(f"{f['name']}: chunk {c} before the dump")
        raw = blob[off - base:off - base + size]
        if len(raw) != size: raise ValueError(f"{f['name']}: chunk {c} outside the dump")
        # Retail stored_size includes the storage tag and closing marker.
        if raw.startswith(b"STBLz"):
            if not raw.endswith(b"ENBL"): raise ValueError("missing chunk closing marker")
            raw = raw[5:-4]
        dec = zlib.decompressobj()
        try: part = dec.decompress(raw, 65537)
        except zlib.error as e: raise ValueError(f"{f['name']}: invalid zlib chunk {c}") from e
        if len(part) > 65536 or not dec.eof or dec.unused_data or dec.unconsumed_tail:
            raise ValueError(f"{f['name']}: oversized, trailing or truncated chunk {c}")
        out += part
        if len(out) > f["size"]: raise ValueError(f"{f['name']}: member exceeds catalog size")
    if len(out) != f["size"]: raise ValueError(f"{f['name']}: got {len(out)} bytes, catalog says {f['size']}")
    return bytes(out)

def safe_path(outdir, name):
    rel = name.replace("\\", "/")
    if rel.startswith("/") or ":" in rel or ".." in rel.split("/"):
        raise ValueError("unsafe member path: " + name)
    root = os.path.realpath(outdir)
    p = os.path.realpath(os.path.join(root, rel))
    if os.path.commonpath((root, p)) != root or p == root:
        raise ValueError("path escapes outdir: " + name)
    return p

def selftest():
    import tempfile
    files = [(".\\base\\a.txt", b"hello " * 30000), (".\\base\\shaders\\t.xvu", b"\x78\x20\x02\x00" + b"\0" * 32)]
    gob, chunks, ftab, names = bytearray(), [], [], b""
    for name, data in files:
        first = len(chunks)
        parts = [data[i:i + 65536] for i in range(0, len(data), 65536)]
        for k, p in enumerate(parts):
            z = b"STBLz" + zlib.compress(p) + b"ENBL"
            off = len(gob); gob += z; gob += b"\0" * (-len(gob) % 2048)
            chunks.append([len(z), off, len(chunks) + 1 if k + 1 < len(parts) else 0x7fff])
        ftab.append((zlib.crc32(name.encode()), len(data), first))
        names += name.encode().ljust(gfc.NAME_LEN, b"\0")
    cat = struct.pack(">4I", 0x8008, len(gob), len(chunks), len(files))
    cat += b"".join(struct.pack(">3I", *c) for c in chunks) + b"\0\0\0\0" * len(chunks)
    cat += b"".join(struct.pack(">3I", *f) for f in ftab) + names
    d = tempfile.mkdtemp()
    open(d + "/t.gfc", "wb").write(cat); open(d + "/t.gob", "wb").write(gob)
    c = gfc.parse(d + "/t.gfc"); blob = open(d + "/t.gob", "rb").read()
    for (name, data), f in zip(files, c["files"]):
        assert f["name"] == name and member(c, blob, f) == data
    print("selftest OK")

if __name__ == "__main__":
    if sys.argv[1:2] == ["--selftest"]: selftest(); sys.exit()
    catp, gobp, outdir = sys.argv[1:4]; a = sys.argv[4:]
    rx = re.compile(a[a.index("--grep") + 1], re.I) if "--grep" in a else None
    base = int(a[a.index("--base") + 1], 16) if "--base" in a else 0
    cat = gfc.parse(catp); blob = open(gobp, "rb").read()
    n = failures = 0
    for f in cat["files"]:
        if rx and not rx.search(f["name"]): continue
        try: data = member(cat, blob, f, base)
        except ValueError as e: print("skip:", e); failures += 1; continue
        p = safe_path(outdir, f["name"]); os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "wb").write(data); n += 1
    print(f"extracted {n} files to {outdir}")
    sys.exit(1 if failures else 0)
