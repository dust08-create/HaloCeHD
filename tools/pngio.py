"""pngio.py - stdlib-only BMP / PNG helpers for screenshots and capture frames (task #60, D-proc-80).

The console writes 1280x720 32 bpp BMPs (3.7 MB). The PC side stores them as lossless PNG instead (about a third of the size),
with no Pillow needed (WSL readers may lack it). Pixels are 8-bit RGB; the BMP's unused alpha byte is dropped, exactly what
Pillow's `Image.open(bmp).convert('RGB')` does, so the round trip is pixel-identical to that.

  decode_bmp(bytes) -> (w, h, rgb)        24 / 32 bpp, uncompressed (BI_RGB, or BI_BITFIELDS with the usual BGRA masks), either row order
  encode_png(w, h, rgb) -> bytes          RGB, 8 bit, filter 0, zlib level 6
  decode_png(bytes) -> (w, h, rgb)        8-bit gray / RGB / RGBA / gray+alpha / palette, not interlaced (all five filter types)
  read_rgb(path) -> (w, h, rgb)           a .bmp or a .png (by content, not by extension): the one reader for tests and tools
  shot_to_png(path) -> (png_path, bytes)  BMP file -> PNG beside it (same stem), the BMP removed; a file that is not a valid BMP
                                          is left untouched and (path, None) is returned. A path ending .png holding BMP data is
                                          rewritten in place.
"""
import os
import stat
import struct
import zlib

PNG_SIG = b'\x89PNG\r\n\x1a\n'


def decode_bmp(d):
    if d[:2] != b'BM' or len(d) < 54: raise ValueError('not a BMP')
    off = struct.unpack_from('<I', d, 10)[0]
    dib = struct.unpack_from('<I', d, 14)[0]
    if dib < 40: raise ValueError('unsupported BMP header (%d)' % dib)
    w, h, planes, bpp, comp = struct.unpack_from('<iiHHI', d, 18)
    if planes != 1 or bpp not in (24, 32) or w <= 0 or h == 0: raise ValueError('unsupported BMP (%dx%d, %d bpp)' % (w, h, bpp))
    if comp == 3 and bpp == 32:
        if len(d) < 66 or struct.unpack_from('<III', d, 54) != (0xFF0000, 0xFF00, 0xFF): raise ValueError('unsupported BMP channel masks')
    elif comp != 0: raise ValueError('compressed BMP')
    top_down = h < 0; h = abs(h)
    stride = ((w * bpp + 31) // 32) * 4; px = bpp // 8
    if off + stride * (h - 1) + w * px > len(d): raise ValueError('truncated BMP')
    out = bytearray(w * h * 3)
    for y in range(h):
        s = off + stride * (y if top_down else h - 1 - y)
        row = d[s:s + w * px]; o = y * w * 3
        out[o + 0:o + w * 3:3] = row[2::px]; out[o + 1:o + w * 3:3] = row[1::px]; out[o + 2:o + w * 3:3] = row[0::px]
    return w, h, bytes(out)


def _chunk(tag, data):
    return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data) & 0xFFFFFFFF)


def encode_png(w, h, rgb, level=6):
    if len(rgb) != w * h * 3: raise ValueError('rgb is %d bytes, want %d' % (len(rgb), w * h * 3))
    rows = [b'\x00' + rgb[y * w * 3:(y + 1) * w * 3] for y in range(h)]
    return (PNG_SIG + _chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0))
            + _chunk(b'IDAT', zlib.compress(b''.join(rows), level)) + _chunk(b'IEND', b''))


def decode_png(d):
    if d[:8] != PNG_SIG: raise ValueError('not a PNG')
    p = 8; hdr = None; idat = []; pal = None
    while p + 8 <= len(d):
        n, tag = struct.unpack_from('>I4s', d, p); body = d[p + 8:p + 8 + n]; p += 12 + n
        if tag == b'IHDR': hdr = struct.unpack('>IIBBBBB', body)
        elif tag == b'PLTE': pal = body
        elif tag == b'IDAT': idat.append(body)
        elif tag == b'IEND': break
    if hdr is None: raise ValueError('PNG without IHDR')
    w, h, depth, ctype, _, _, inter = hdr
    chans = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(ctype)
    if depth != 8 or chans is None or inter: raise ValueError('unsupported PNG (depth %d, type %d, interlace %d)' % (depth, ctype, inter))
    raw = zlib.decompress(b''.join(idat)); stride = w * chans
    if len(raw) < (stride + 1) * h: raise ValueError('truncated PNG')
    img = bytearray(stride * h); prev = bytearray(stride)
    for y in range(h):
        f = raw[y * (stride + 1)]; cur = bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        if f == 1:
            for i in range(chans, stride): cur[i] = (cur[i] + cur[i - chans]) & 255
        elif f == 2:
            for i in range(stride): cur[i] = (cur[i] + prev[i]) & 255
        elif f == 3:
            for i in range(stride): cur[i] = (cur[i] + (((cur[i - chans] if i >= chans else 0) + prev[i]) >> 1)) & 255
        elif f == 4:
            for i in range(stride):
                a = cur[i - chans] if i >= chans else 0; b = prev[i]; c = prev[i - chans] if i >= chans else 0
                pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                cur[i] = (cur[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        elif f != 0: raise ValueError('bad PNG filter %d' % f)
        img[y * stride:(y + 1) * stride] = cur; prev = cur
    if ctype == 2: return w, h, bytes(img)
    out = bytearray(w * h * 3)
    if ctype == 6:
        for k in range(3): out[k::3] = img[k::4]
    elif ctype == 0 or ctype == 4:
        for k in range(3): out[k::3] = img[0::chans]
    else:
        if not pal: raise ValueError('palette PNG without PLTE')
        for i, v in enumerate(img): out[i * 3:i * 3 + 3] = pal[v * 3:v * 3 + 3]
    return w, h, bytes(out)


def read_rgb(path):
    with open(path, 'rb') as f: d = f.read()
    return decode_png(d) if d[:8] == PNG_SIG else decode_bmp(d)


def shot_to_png(path):
    """BMP file -> PNG with the same stem; the BMP is removed only after the PNG on disk was read back and equals the BMP's pixels.
    (path, None) when it is not a BMP we can read or anything fails (the .tmp is then removed)."""
    dst = os.path.splitext(path)[0] + '.png'; tmp = dst + '.tmp'
    try:
        try:
            with open(path, 'rb') as f: d = f.read()
            w, h, rgb = decode_bmp(d)
            png = encode_png(w, h, rgb)
            with open(tmp, 'wb') as f: f.write(png)
            with open(tmp, 'rb') as f: back = decode_png(f.read())
            if back != (w, h, rgb): raise ValueError('PNG does not match the BMP')
            os.replace(tmp, dst)
        except BaseException:
            try: os.remove(tmp)
            except OSError: pass
            raise
    except (OSError, ValueError, struct.error, zlib.error): return path, None
    if os.path.normcase(dst) != os.path.normcase(path):
        try: os.remove(path)
        except OSError:
            try: os.chmod(path, stat.S_IWRITE | stat.S_IREAD); os.remove(path)
            except OSError: pass
    return dst, len(png)