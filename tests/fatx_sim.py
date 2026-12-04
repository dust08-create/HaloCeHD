"""fatx_sim.py - a small simulated FATX volume behind the emulated kernel (task 033a). Not a test suite (tests/run_all.py only
collects tests/emu_*.py): emu_shots.py imports it.

Models what the screenshot / bug-snapshot code touches: directories with entry enumeration (NtQueryDirectoryFile, class 1),
creation dispositions and collisions, writes with a disk quota and injected failures, delete (NtSetInformationFile class 13,
delete-on-close, refused on an 'open elsewhere' name or a non-empty folder), rename (class 10), free space (class 3 of
NtQueryVolumeInformationFile). Kernel entry points are reached two ways, like on the console: the asm side through its import
pointers (ptr_NtCreateFile ...) and the C side through the PE export table at 0x80010000 (ordinal -> stub).
Paths are lower-cased for the lookups (FATX is case-insensitive) and kept as the code wrote them."""
import struct

CLUSTER = 16384
ST_DISK_FULL, ST_NOT_FOUND, ST_PATH_NOT_FOUND, ST_COLLISION = 0xC000007F, 0xC0000034, 0xC000003A, 0xC0000035
ST_SHARING, ST_NOT_EMPTY, ST_NO_MORE, ST_EOF, ST_CANNOT_MAKE = 0xC0000043, 0xC0000101, 0x80000006, 0xC0000011, 0xC00002EA


# Halo's pre-allocated files on Z: with the Z: slot patch (#244): FIVE cache slots + savegame.bin (685 MiB). cache005.map (47 MiB) is
# gone: the patched boot loop no longer creates it and deletes it. HALO_Z_STOCK_EXTRA is what an unpatched boot would leave behind.
HALO_Z_SLOTS = (('cache000.map', 0x11600000), ('cache001.map', 0x11600000), ('cache002.map', 0x2300000), ('cache003.map', 0x2F00000),
                ('cache004.map', 0x2F00000), ('savegame.bin', 0x380000))
HALO_Z_STOCK_EXTRA = ('cache005.map', 0x2F00000)


class Sparse:
    """a file body of n zero bytes that costs no memory (Halo's 685 MiB of cache slots on Z:); read as zeros, never written by the code under test"""
    def __init__(s, n): s.n = n
    def __len__(s): return s.n
    def __getitem__(s, k):
        if isinstance(k, slice): a, b, _ = k.indices(s.n); return bytes(max(0, min(b - a, 1 << 20)))
        return 0


class Fatx:
    def __init__(s, E, stub_base=0x80030000, entry_limit=4096):
        s.E = E; s.mu = E.mu; s.entry_limit = entry_limit
        s.files = {}                 # lower path -> [orig path, bytes]
        s.dirs = {'\\??\\d:': '\\??\\D:'}
        s.cap = 1 << 40              # volume size in bytes (quota) of D: (task 033b: Z: has its own, zcap): used = sum of file sizes (rounded to clusters)
        s.zcap = 1 << 40
        s.dirs['\\??\\z:'] = '\\??\\Z:'
        s.ro = set()                 # volume letters ('d' / 'z') that refuse every create (write-protected)
        s.flushes = 0; s.fail_flush = False
        s.cut = {}; s.cutn = {}      # lower-path substring -> k: the k-th write to a matching file and every later one fails (a cut: power loss / device error), 0 bytes
        s.mtime = {}; s.tick = 1000   # lower path -> last write time (a counter; the LRU order of the Z: cache)
        s.locked = set()             # lower paths 'open elsewhere': cannot be deleted (sharing violation)
        s.fail_after = {}            # lower path -> total bytes after which every write to it fails (disk full)
        s.fail_rename = False
        # task 067: asynchronous reads (a handle opened without FILE_SYNCHRONOUS_IO_*, options & 0x30 == 0). amode 'inline': the read
        # completes inside the call (the kernel had the data); 'pend': NtReadFile returns STATUS_PENDING and the IO status block stays
        # 0x103 until complete() delivers the data. FILE_NO_INTERMEDIATE_BUFFERING (0x8): offset and length must be sector multiples.
        s.amode = 'inline'; s.pending = []; s.areads = []; s.fail_read = {}   # areads: (path, offset, length); fail_read: lower-path substring -> status
        s.fail_create = {}           # substring of the lower path -> status
        s.h = {}                     # handle -> dict(path, isdir, pos, delete, qpos)
        s.next_h = 0x100
        s.log = []                   # (op, path / info)
        s.qdir_calls = 0; s.created = []; s.deleted = []; s.renamed = []; s.qvol_calls = 0
        s.stub_base = stub_base
        s._export_table()

    # ---- the kernel's export table (C side) and the asm side's import pointers
    def _export_table(s):
        E = s.E
        E.w32(0x80010000 + 0x3C, 0x80); E.w32(0x80010000 + 0x80 + 0x78, 0x1000)
        E.w32(0x80011000 + 0x10, 1); E.w32(0x80011000 + 0x1C, 0x2000)
        table = [(187, 'NtClose', 1, s.nt_close), (190, 'NtCreateFile', 9, s.nt_create), (198, 'NtFlushBuffersFile', 2, s.nt_flush), (207, 'NtQueryDirectoryFile', 10, s.nt_qdir),
                 (218, 'NtQueryVolumeInformationFile', 5, s.nt_qvol), (219, 'NtReadFile', 8, s.nt_read), (226, 'NtSetInformationFile', 5, s.nt_setinfo),
                 (236, 'NtWriteFile', 8, s.nt_write)]
        s.addr = {}
        for ordn, name, n, fn in table:
            a = s.stub_base + ordn * 16; s.addr[name] = a
            E.w32(0x80012000 + 4 * (ordn - 1), a - 0x80010000); E.stubs[a] = (name, n, fn)

    def hook_asm(s, S):
        for nm in ('NtClose', 'NtCreateFile', 'NtReadFile', 'NtWriteFile'): s.E.w32(S['ptr_' + nm], s.addr[nm])

    # ---- helpers for the tests
    @staticmethod
    def vol(low): return 'z' if low.startswith('\\??\\z:') else 'd'
    def used(s, vol='d'): return sum((len(v[1]) + CLUSTER - 1) // CLUSTER * CLUSTER for k, v in s.files.items() if s.vol(k) == vol)
    def free(s, vol='d'): return (s.zcap if vol == 'z' else s.cap) - s.used(vol)
    def set_free(s, nbytes): s.cap = s.used() + nbytes
    def set_zfree(s, nbytes): s.zcap = s.used('z') + nbytes
    def mkdir(s, p): s.dirs[p.lower()] = p
    def put(s, p, data=b''):
        parent = p.rsplit('\\', 1)[0]
        assert parent.lower() in s.dirs, parent
        s.files[p.lower()] = [p, Sparse(data) if isinstance(data, int) else bytes(data)]; s.tick += 1; s.mtime[p.lower()] = s.tick
    def children(s, d):
        d = d.lower().rstrip('\\') + '\\'
        out = [(v[0].rsplit('\\', 1)[1], False, len(v[1])) for k, v in s.files.items() if k.startswith(d) and '\\' not in k[len(d):]]
        out += [(v.rsplit('\\', 1)[1], True, 0) for k, v in s.dirs.items() if k.startswith(d) and '\\' not in k[len(d):]]
        return out
    def names(s, d): return sorted(n for n, _, _ in s.children(d))

    # ---- kernel entry points (stdcall stubs get the argument tuple)
    def _path(s, oa):
        E = s.E; ostr = E.r32(oa + 4); ln = struct.unpack('<H', E.mem(ostr, 2))[0]
        return E.mem(E.r32(ostr + 4), ln).decode()
    def nt_create(s, a):
        E = s.E; h_ptr, acc, oa, iosb, alloc, attr, share, disp, opts = a
        name = s._path(oa).rstrip('\\'); low = name.lower(); isdir = bool(opts & 1); parent = low.rsplit('\\', 1)[0]      # (a volume root is opened as \\??\\Z:\\)
        E.w32(h_ptr, 0)
        for sub, st in s.fail_create.items():
            if sub in low and disp in (2, 3, 5) and not (low in s.files or low in s.dirs): return st
        if parent not in s.dirs and low not in s.dirs: return ST_PATH_NOT_FOUND
        if low in s.dirs and not isdir: return 0xC00000BA          # is a directory
        if low in s.files and isdir: return 0xC0000103             # not a directory
        exists = low in s.dirs if isdir else low in s.files
        if disp == 1 and not exists: return ST_NOT_FOUND
        if disp == 2 and exists: return ST_COLLISION
        if exists and (acc & 0x10000) and low in s.locked: return ST_SHARING
        if not exists:
            if s.vol(low) in s.ro and disp in (2, 3, 5): return 0xC00000A2        # write-protected
            if len(s.children(parent)) >= s.entry_limit: return ST_CANNOT_MAKE
            if isdir: s.dirs[low] = name
            else: s.files[low] = [name, b'']
            s.created.append(name)
        elif disp == 5 and not isdir: s.files[low][1] = b''
        E.w32(iosb, 0); E.w32(iosb + 4, 2 if not exists else 3 if disp == 5 else 1)      # IoStatus.Information: FILE_CREATED / FILE_OVERWRITTEN / FILE_OPENED
        hid = s.next_h; s.next_h += 1
        s.h[hid] = dict(path=name, low=low, isdir=isdir, pos=0, delete=False, qpos=0, opts=opts)
        E.w32(h_ptr, hid); s.log.append(('open', name, disp)); return 0
    def nt_close(s, a):
        h = s.h.pop(a[0], None)
        if h is None: return 0xC0000008
        s.log.append(('close', h['path']))
        if h['delete']:
            if h['isdir']: s.dirs.pop(h['low'], None)
            else: s.files.pop(h['low'], None)
            s.deleted.append(h['path'])
        return 0
    def nt_write(s, a):
        E = s.E; h = s.h[a[0]]; f = s.files[h['low']]; data = E.mem(a[5], a[6])
        off = struct.unpack('<Q', E.mem(a[7], 8))[0] if a[7] else h['pos']
        n = len(data)
        for sub, k in s.cut.items():
            if sub in h['low']:
                s.cutn[sub] = s.cutn.get(sub, 0) + 1
                if s.cutn[sub] >= k:
                    s.log.append(('cutwrite', h['path'], 0)); E.w32(a[4], 0xC0000185); E.w32(a[4] + 4, 0); return 0xC0000185
        if h['low'] in s.fail_after: n = max(0, min(n, s.fail_after[h['low']] - off))
        # quota: new clusters needed vs free
        need = ((off + n + CLUSTER - 1) // CLUSTER - (len(f[1]) + CLUSTER - 1) // CLUSTER) * CLUSTER
        vf = s.free(s.vol(h['low']))
        if need > vf:
            ok_cl = max(0, vf // CLUSTER); n = max(0, min(n, ((len(f[1]) + CLUSTER - 1) // CLUSTER + ok_cl) * CLUSTER - off))
        f[1] = f[1][:off] + b'\0' * max(0, off - len(f[1])) + data[:n] + f[1][off + n:]
        h['pos'] = off + n; s.log.append(('write', h['path'], n)); s.tick += 1; s.mtime[h['low']] = s.tick
        E.w32(a[4], 0 if n == len(data) else ST_DISK_FULL); E.w32(a[4] + 4, n)
        return 0 if n == len(data) else ST_DISK_FULL
    def complete(s, n=None):
        """deliver the first n (default: all) pending asynchronous reads: the data, then the IO status block"""
        k = len(s.pending) if n is None else min(n, len(s.pending))
        for iosb, buf, data, st in s.pending[:k]:
            if data: s.mu.mem_write(buf, data)
            s.E.w32(iosb, st); s.E.w32(iosb + 4, len(data))
        del s.pending[:k]; return k
    def nt_read(s, a):
        E = s.E; h = s.h[a[0]]
        if not h.get('opts', 0x20) & 0x30 and not h['isdir']:
            assert a[7], 'an asynchronous read needs a byte offset'
            off = struct.unpack('<Q', E.mem(a[7], 8))[0]
            if h['opts'] & 8 and (off % 512 or a[6] % 512): return 0xC000000D      # unbuffered: sector multiples only
            s.areads.append((h['path'], off, a[6]))
            for sub, st in s.fail_read.items():
                if sub in h['low']: return st
            data = bytes(s.files[h['low']][1][off:off + a[6]]) if h['low'] in s.files else b''
            st = 0 if data else ST_EOF
            if s.amode == 'pend':
                E.w32(a[4], 0x103); E.w32(a[4] + 4, 0); s.pending.append((a[4], a[5], data, st)); return 0x103
            if data: s.mu.mem_write(a[5], data)
            E.w32(a[4], st); E.w32(a[4] + 4, len(data)); return st
        if a[7]: h['pos'] = struct.unpack('<Q', E.mem(a[7], 8))[0]      # (task 063: ByteOffset, as nt_write; a synchronous handle's position follows)
        data = s.files[h['low']][1][h['pos']:h['pos'] + a[6]]; h['pos'] += len(data)
        if not data: E.w32(a[4] + 4, 0); return ST_EOF
        s.mu.mem_write(a[5], data); E.w32(a[4] + 4, len(data)); return 0
    def nt_flush(s, a):
        s.flushes += 1; s.log.append(('flush', s.h[a[0]]['path'])); s.E.w32(a[1], 0); s.E.w32(a[1] + 4, 0)
        return 0xC0000185 if s.fail_flush else 0
    def nt_qvol(s, a):
        E = s.E; s.qvol_calls += 1
        v = s.vol(s.h[a[0]]['low']); cap = s.zcap if v == 'z' else s.cap
        units = cap // CLUSTER if cap < (1 << 39) else 0x7FFFFFFF; avail = max(0, s.free(v) // CLUSTER) if cap < (1 << 39) else 0x7FFFFFFF
        s.mu.mem_write(a[2], struct.pack('<QQII', units, avail, CLUSTER // 512, 512)); E.w32(a[1], 0); E.w32(a[1] + 4, 24); return 0
    def nt_qdir(s, a):
        E = s.E; h = s.h[a[0]]; buf, ln, restart = a[5], a[6], a[9]
        s.qdir_calls += 1
        if restart: h['qpos'] = 0
        ch = s.children(h['path']); out = b''; n = 0; lastoff = 0
        while h['qpos'] + n < len(ch):
            nm, isdir, size = ch[h['qpos'] + n]; nb = nm.encode()
            ent = struct.pack('<IIQQQQQQII', 0, h['qpos'] + n, 0, 0, s.mtime.get((h['low'].rstrip('\\') + '\\' + nm).lower(), 0), 0, size, size, 0x10 if isdir else 0x80, len(nb)) + nb
            ent += b'\0' * (-len(ent) % 8)
            if len(out) + len(ent) > ln: break
            lastoff = len(out); out += ent; n += 1
        if not n:
            E.w32(a[4], ST_NO_MORE); E.w32(a[4] + 4, 0); return ST_NO_MORE
        # chain NextEntryOffset
        b = bytearray(out); pos = 0
        for _ in range(n - 1):
            ln_e = struct.unpack_from('<I', b, pos + 60)[0] + 64; ln_e += -ln_e % 8; struct.pack_into('<I', b, pos, ln_e); pos += ln_e
        s.mu.mem_write(buf, bytes(b)); h['qpos'] += n; E.w32(a[4], 0); E.w32(a[4] + 4, len(b)); return 0
    def nt_setinfo(s, a):
        E = s.E; h = s.h[a[0]]; info, ln, cls = a[2], a[3], a[4]
        if cls == 13:                                   # FileDispositionInformation
            if E.mem(info, 1)[0]:
                if h['low'] in s.locked: return ST_SHARING
                if h['isdir'] and s.children(h['path']): return ST_NOT_EMPTY
            h['delete'] = bool(E.mem(info, 1)[0]); return 0
        if cls == 10:                                   # FileRenameInformation {BOOLEAN repl, HANDLE root, OBJECT_STRING}
            repl = E.mem(info, 1)[0]; ostr = info + 8; l = struct.unpack('<H', E.mem(ostr, 2))[0]
            dst = E.mem(E.r32(ostr + 4), l).decode(); dl = dst.lower()
            if s.fail_rename: return 0xC0000022
            if dl in s.files or dl in s.dirs:
                if not repl: return ST_COLLISION
                if dl in s.locked: return ST_SHARING
            f = s.files.pop(h['low']); s.files[dl] = [dst, f[1]]; s.renamed.append((h['path'], dst)); s.mtime[dl] = s.mtime.pop(h['low'], s.tick)
            h['path'] = dst; h['low'] = dl; return 0
        return 0xC0000003
