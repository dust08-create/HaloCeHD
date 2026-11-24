#!/usr/bin/env python3
"""
xbe_add_section.py - add a new code/data section to an Xbox XBE.
Local replacement for grimdoomer's XboxImageXploder; output layout mirrors it
byte-for-byte (verified: stock Halo + ".cave" 0x2000 == 720pV1.xbe header).

Layout produced (same as XboxImageXploder):
  [image hdr][cert...][section table + NEW entry][page-ref words, renumbered
  sequentially: sec i head=base+2i, tail=base+2(i+1)][section names, NEW name
  last][align 4][rest of old header blob shifted; pointers into it fixed]
  New section: VA = align_up(max(va+vs), 0x1000); raw = align_up(last raw end,
  0x1000); inserted into the file at that raw offset (later file bytes shifted).

  --image-size {xploder,exact}: XboxImageXploder just adds the section size to
  SizeOfImage. 'exact' (default) sets it to align(maxVA+VS)-base, which stays
  correct for large caves.

Usage:
  xbe_add_section.py in.xbe out.xbe --name .cave --size 0x10000 [--flags 7]
  python3 -c "import xbe_add_section as x; ..."  (add_section(bytes,...) API)
"""
import struct, argparse, sys

def u32(d, o): return struct.unpack_from('<I', d, o)[0]
def p32(d, o, v): struct.pack_into('<I', d, o, v & 0xFFFFFFFF)
def align(v, a): return (v + a - 1) & ~(a - 1)

SEC = 0x38
# image-header fields that are VAs pointing into the header blob after names
HDR_PTRS = {0x14C: 'dbg_path', 0x150: 'dbg_file', 0x154: 'dbg_file_u',
            0x164: 'lib_versions', 0x168: 'kernel_lib', 0x16C: 'xapi_lib',
            0x170: 'logo'}

def parse_sections(d):
    base = u32(d, 0x104); n = u32(d, 0x11C); sh = u32(d, 0x120) - base
    out = []
    for i in range(n):
        o = sh + i * SEC
        fl, va, vs, ra, rs, nm, rc, hr, tr = struct.unpack_from('<9I', d, o)
        no = nm - base
        out.append(dict(flags=fl, va=va, vs=vs, ra=ra, rs=rs, name_ptr=nm,
                        name=d[no:d.index(b'\0', no)], refcnt=rc, head=hr,
                        tail=tr, digest=bytes(d[o + 0x24:o + 0x38])))
    return base, sh, out

def add_section(data, name, size, flags=7, image_size='exact', fill=b'\0'):
    d = bytes(data)
    base, sh, secs = parse_sections(d)
    hdr_size = u32(d, 0x108)
    first_raw = min(s['ra'] for s in secs)
    n = len(secs)
    tbl_end = sh + n * SEC                       # old end of section table
    # where the old names live (contiguous, right after page-ref words)
    names_start = min(s['name_ptr'] for s in secs) - base
    names_end = max(s['name_ptr'] - base + len(s['name']) + 1 for s in secs)
    blob_start = align(names_end, 4)             # e.g. library versions
    # --- new layout
    new_tbl_end = tbl_end + SEC
    refs_start = new_tbl_end
    refs_end = refs_start + (n + 2) * 2          # n+1 sections -> n+2 words
    new_names_start = refs_end
    name_b = name.encode() + b'\0'
    names_blob = b''.join(s['name'] + b'\0' for s in secs)
    new_names_end = new_names_start + len(names_blob) + len(name_b)
    new_blob_start = align(new_names_end, 4)
    shift = new_blob_start - blob_start
    blob = d[blob_start:hdr_size]
    new_hdr_end = new_blob_start + len(blob)
    if new_hdr_end > first_raw:
        raise SystemExit('header would overrun first section raw data '
                         '(0x%x > 0x%x)' % (new_hdr_end, first_raw))
    # --- new section placement
    va = align(max(s['va'] + s['vs'] for s in secs), 0x1000)
    raw = align(max(s['ra'] + s['rs'] for s in secs), 0x1000)
    size = align(size, 0x1000) if size % 0x1000 else size
    hdr = bytearray(d[:sh])
    tbl = bytearray()
    names_va = base + new_names_start
    cur = names_va
    for i, s in enumerate(secs):
        tbl += struct.pack('<9I', s['flags'], s['va'], s['vs'], s['ra'], s['rs'],
                           cur, s['refcnt'], base + refs_start + 2 * i,
                           base + refs_start + 2 * (i + 1)) + s['digest']
        cur += len(s['name']) + 1
    tbl += struct.pack('<9I', flags, va, size, raw, size, cur, 0,
                       base + refs_start + 2 * n, base + refs_start + 2 * (n + 1)) + b'\0' * 20
    out_hdr = hdr + tbl + b'\0' * (refs_end - refs_start) + names_blob + name_b
    out_hdr += b'\0' * (new_blob_start - len(out_hdr)) + blob
    out_hdr += b'\0' * (first_raw - len(out_hdr))
    out_hdr = bytearray(out_hdr)
    # fix image header
    p32(out_hdr, 0x11C, n + 1)
    p32(out_hdr, 0x108, first_raw if align(new_hdr_end, 0x1000) >= first_raw
        else align(new_hdr_end, 0x1000))
    for off in HDR_PTRS:
        v = u32(out_hdr, off)
        if v and base + blob_start <= v < base + hdr_size:
            p32(out_hdr, off, v + shift)
    if image_size == 'xploder':
        p32(out_hdr, 0x10C, u32(d, 0x10C) + size)
    else:
        p32(out_hdr, 0x10C, max(u32(d, 0x10C), va + size - base))
    body = d[first_raw:]
    rel = raw - first_raw
    body = body[:rel] + fill * size + body[rel:]
    info = dict(name=name, va=va, vs=size, raw=raw, rs=size)
    return bytes(out_hdr) + body, info

def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('inp'); ap.add_argument('out')
    ap.add_argument('--name', default='.cave')
    ap.add_argument('--size', type=lambda x: int(x, 0), default=0x2000)
    ap.add_argument('--flags', type=lambda x: int(x, 0), default=7)
    ap.add_argument('--image-size', choices=['exact', 'xploder'], default='exact')
    a = ap.parse_args()
    out, info = add_section(open(a.inp, 'rb').read(), a.name, a.size, a.flags, a.image_size)
    open(a.out, 'wb').write(out)
    print('Section Name:    %s\nVirtual Address: 0x%08x\nVirtual Size:    0x%08x\n'
          'File Offset:     0x%08x\nFile Size:       0x%08x' %
          (info['name'], info['va'], info['vs'], info['raw'], info['rs']))

if __name__ == '__main__':
    main()
