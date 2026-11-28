#!/usr/bin/env python3
"""114m: offline all-permutation/all-LOD GEAA census using an unmodified telem XBE.

  python3 tools/measure/geaa_load_build.py builds/TAG.xbe re/maps --json OUT.json

No console, filesystem emulation, Python geometry builder, or product-code patch.
Map inputs must be retail Xbox .map files supported by halomap.HaloMap. Each part
is measured independently with ample simulated arena room; this measures demand,
not the current small pool's admission/eviction policy. Includes actual shader /
alpha filtering, rigid->skinned fallback, default F1/F2 and F-S conversions. Forced
F1/F2 alternatives are optional (--formats); never sum alternatives as residency.
Missing required campaign maps make the report incomplete and exit status 2.
"""
import argparse
import collections
import hashlib
import json
from pathlib import Path
import struct
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'tools'), str(ROOT / 'tests')]
from halomap import HaloMap
from xbe_info import parse
import uc_native
from unicorn import Uc, UC_ARCH_X86, UC_MODE_32, UC_HOOK_CODE
from unicorn.x86_const import UC_X86_REG_ESP, UC_X86_REG_EIP, UC_X86_REG_EAX, UC_X86_REG_EDX, UC_X86_REG_ECX

CAMPAIGN = 'a10 a30 a50 b30 b40 c10 c20 c40 d20 d40'.split()
MP = 'beavercreek bloodgulch boardingaction carousel chillout damnation hangemhigh longest prisoner putput ratrace sidewinder wizard'.split()


def align(n, a=4096):
    return (n + a - 1) & -a


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class Emu:
    """Reuse xbe_info, halomap, and the suites' native Unicorn instruction counter.

    Kernel allocation/free and MmIsAddressValid are the only external stubs.
    se_tsc returns the suite's 2-cycle/instruction virtual time. All builder,
    sampler, quantizer and real table-pool instructions execute unchanged.
    """
    AUX, STACK, RET, ARENA, ARENA_SIZE = 0x83000000, 0x7F000000, 0x7F00F000, 0x84800000, 0x3000000
    REC, AM = AUX + 0x100, AUX + 0x200

    def __init__(self, xbe):
        self.syms = {}
        for line in Path(xbe).with_suffix('.nm').read_text().splitlines():
            q = line.split()
            if len(q) == 3:
                # sems_build may have an optimized ABI: enter via sem_find.
                self.syms.setdefault(q[2].split('.')[0], int(q[0], 16))
        self.mu = Uc(UC_ARCH_X86, UC_MODE_32)
        self.mu.mem_map(0, 0x500000)
        data, _, secs = parse(str(xbe))
        for sec in secs:
            self.mu.mem_write(sec['va'], data[sec['ra']:sec['ra'] + sec['rs']])
        for va, size in ((self.AUX, 0x1000000), (self.STACK, 0x10000),
                         (self.ARENA, self.ARENA_SIZE), (0x80010000, 0x20000)):
            self.mu.mem_map(va, size)
        self.live = {}
        self.peak = 0
        self.counter = uc_native.counter(self.mu)
        self.hook('se_tsc', 0, self.tsc)
        if 'fr_contig_alloc' in self.syms:
            self.hook('fr_contig_alloc', 5, self.alloc)
            self.hook('fr_contig_free', 1, self.free)
        # Also support non-FLIGHTREC telem binaries.
        self.w(0x1D6728, 0x80028000)
        self.w(0x1D66DC, 0x80028010)
        self.hook(0x80028000, 5, self.alloc)
        self.hook(0x80028010, 1, self.free)
        # Minimal kernel PE export table, as in emu_gpu's fixture.
        self.w(0x8001003C, 0x100)
        self.w(0x80010178, 0x200)
        self.w(0x80010210, 1)
        self.w(0x8001021C, 0x2000)
        self.w(0x80012000 + 4 * 173, 0x18020)
        self.hook(0x80028020, 1, self.valid)
        for name, value in [('se_abud', 48 << 20), ('seam_pkb', 48 << 10),
                            ('seam_hyb', 1), ('occ_frame_no', 1), ('gov_tsc_us', 733)]:
            self.set(name, value)
        self.tag_region = None

    def w(self, a, v):
        self.mu.mem_write(a, struct.pack('<I', v & 0xFFFFFFFF))

    def r(self, a):
        return struct.unpack('<I', self.mu.mem_read(a, 4))[0]

    def set(self, name, value):
        self.w(self.syms[name], value)

    def hook(self, name, nargs, fn):
        addr = self.syms[name] if isinstance(name, str) else name
        def stub(mu, pc, size, ud):
            sp = mu.reg_read(UC_X86_REG_ESP)
            args = [self.r(sp + 4 + 4 * i) for i in range(nargs)]
            result = fn(args)
            mu.reg_write(UC_X86_REG_EAX, result or 0)
            mu.reg_write(UC_X86_REG_ESP, sp + 4 + (4 * nargs if nargs else 0))
            mu.reg_write(UC_X86_REG_EIP, self.r(sp))
        self.mu.hook_add(UC_HOOK_CODE, stub, begin=addr, end=addr)

    def tsc(self, args):
        self.mu.reg_write(UC_X86_REG_EDX, 0)
        return self.counter.n * 2

    def valid(self, args):
        return int(any(lo <= args[0] <= hi for lo, hi, _ in self.mu.mem_regions()))

    def alloc(self, args):
        size = align(args[0])
        pos = self.ARENA
        for va, n in sorted(self.live.items()):
            if va - pos >= size:
                break
            pos = max(pos, va + n)
        if pos + size > self.ARENA + self.ARENA_SIZE:
            raise MemoryError('offline arena exhausted')
        self.live[pos] = size
        self.peak = max(self.peak, sum(self.live.values()))
        return pos

    def free(self, args):
        del self.live[args[0]]

    def call(self, name, *args):
        sp = self.STACK + 0xC000
        # GCC's local-function calling convention uses EAX/EDX/ECX (as
        # emu_gpu.call does); exported stdcall kernel hooks use the stack.
        for reg, arg in zip((UC_X86_REG_EAX, UC_X86_REG_EDX, UC_X86_REG_ECX), args):
            self.mu.reg_write(reg, arg)
        for arg in reversed(args[3:]):
            sp -= 4
            self.w(sp, arg)
        sp -= 4
        self.w(sp, self.RET)
        self.mu.reg_write(UC_X86_REG_ESP, sp)
        before = self.counter.n
        self.mu.emu_start(self.syms[name], self.RET, count=500_000_000)
        if self.mu.reg_read(UC_X86_REG_EIP) != self.RET:
            raise RuntimeError('%s did not return' % name)
        return self.mu.reg_read(UC_X86_REG_EAX), self.counter.n - before

    def load(self, m):
        self.call('sem_reset')
        if self.tag_region:
            self.mu.mem_unmap(*self.tag_region)
        payload = m.d[m.idx_off:]
        size = align(len(payload))
        if m.hdr_va + size > self.AUX:
            raise ValueError('tag image overlaps offline scratch')
        self.tag_region = (m.hdr_va, size)
        self.mu.mem_map(*self.tag_region)
        self.mu.mem_write(m.hdr_va, payload)
        self.w(0x39CE24, m.base)

    def bitmap(self, m, shader):
        """Make a type-4 base bitmap resident from its map bytes, as Halo's loader would.
        Only element zero is sampled by the current builder. No texture decoding here.
        """
        tid = m.u32(shader + 0xB0)
        tag = m.byid.get(tid)
        if not tag or not m.u32(tag['data'] + 0x60):
            return
        el = m.u32(tag['data'] + 0x64)
        off, n = struct.unpack('<II', m.rd(el + 0x18, 8))
        if not n or off + n > len(m.d) or n > 0xF00000:
            raise ValueError('base bitmap pixels unavailable: %08x' % tid)
        self.mu.mem_write(self.AUX + 0x10000, m.d[off:off + n])
        self.w(self.AUX + 0x1000, 0x100)
        self.w(self.AUX + 0x1004, (self.AUX + 0x10000) & 0x7FFFFFFF)
        flags = m.u16(el + 0xE) & ~0x80
        self.mu.mem_write(el + 0xE, struct.pack('<H', flags))
        self.w(el + 0x28, self.AUX + 0x1000)

    def part(self, m, mdl, part, shader, formats=False):
        self.call('sem_reset')
        self.set('sem_buildus', 0)
        self.peak = 0
        vb = m.u32(part + 0x64)
        data = m.u32(vb + 4) & 0x7FFFFFFF
        # File descriptors contain cached VAs; runtime Data is a physical offset.
        self.w(vb + 4, data)
        ty = m.u16(shader + 0x24)
        verdict, _ = self.call('sem_shk', shader, 4 if 5 <= ty <= 10 else 0, self.AM)
        if verdict:
            out = dict(status='shader_unavailable' if verdict == 3 else 'shader_skip', reason=verdict)
            if verdict == 3:
                tid = m.u32(shader + 0xB0)
                out['base_bitmap_id'] = tid
                out['base_bitmap_present'] = tid in m.byid
                out['refusal_note'] = ('base bitmap absent; current alpha eligibility rule refuses'
                                       if tid not in m.byid else 'current alpha eligibility rule refuses bitmap metadata')
            return out
        if ty == 4 and self.r(self.AM) not in (0, 0xFFFFFFFF):
            self.bitmap(m, shader)
        self.set('sem_bamap', self.r(self.AM))
        self.set('sem_bsh', shader)
        self.set('sem_bctx', mdl + 0x30)
        self.mu.mem_write(self.REC, struct.pack('<8I4f', part, vb, data, 32, 64, 0, 0, 0, 0, 0, 0, 1))
        _, instructions = self.call('sem_find', self.REC, 1)
        p = self.r(self.syms['sem_all'])
        if not p:
            raise RuntimeError('sem_find allocated no part')
        state = self.r(p + 40)
        if state != 1:
            return dict(status='table_refused', state=state, instructions=instructions)
        tb, _ = self.call('sem_pb', p)
        ne = self.r(p + 20)
        kind = self.mu.mem_read(p + 84, 1)[0]
        fn = 'semk_build' if kind else 'semh_build'
        ok, hi = self.call(fn, p) if ne else (0, 0)
        vbbytes = self.r(p + 100) & 0x7FFFFFFF if ok else 0
        hb = self.r(self.r(p + 88) - 8) - 8 if ok else 0
        out = dict(status='built' if ok or not ne else 'hybrid_refused', kind=kind,
                   edges=ne, table_bytes=tb, hybrid_vb_bytes=vbbytes,
                   hybrid_header_alloc_payload=hb, instructions=instructions + hi,
                   table_instructions=instructions, hybrid_instructions=hi,
                   peak_kernel_bytes=self.peak,
                   table_chunk_bytes=self.r(self.r(p + 24) - 8) if tb else 0,
                   hybrid_chunk_bytes=(self.r(self.r(p + 88) - 8) + self.r(self.r(p + 92) - 8)) if ok else 0)
        if not ok and ne:
            out['unbuilt_vb_64B_per_edge'] = ne * 64
            out['refusal_note'] = 'current F-S builder refused; 64 B/edge is an arithmetic projection, not a built VB'
            if kind:
                out['palette_nodes'] = (self.r(p + 56) | self.r(p + 60) << 32).bit_count()
                out['bind_sphere'] = list(struct.unpack('<4f', self.mu.mem_read(p + 88, 16)))
                out['palette_limit'] = 31
                out['refusal_note'] += '; F-S requires <=31 nodes and quantization radius class <5'
        if ok and not kind:
            nn = struct.unpack('<H', self.mu.mem_read(p + 82, 2))[0]
            hp = self.r(p + 88)
            out['nodes_by_format'] = dict(collections.Counter('F1' if self.mu.mem_read(hp + 48 * i + 46, 1)[0] else 'F2' for i in range(nn)))
        if formats and not kind and ne:
            out['alternatives'] = {}
            for name, mask in [('F1', 0x100), ('F2', 0x200)]:
                self.call('semh_drop', p)
                self.set('seam_hyf', mask)
                ok, count = self.call('semh_build', p)
                out['alternatives'][name] = dict(ok=ok, vb_bytes=self.r(p + 100) if ok else 0, instructions=count)
            self.set('seam_hyf', 0)
        return out


def enumerate_parts(m):
    """Union of the five geometry indexes of EVERY region permutation.

    Source: src/seam_pf.c sem_pfobj (retail render_model_parts walk). Deduplicate
    by part VA, not object instance or LOD slot. All mode tags include FP, sky,
    scripted/cinematic, and currently unspawned models: conservative map census.
    """
    models = [t for t in m.tags if t['cls'] == 'mode']
    parts, skipped = [], collections.Counter()
    for tag in models:
        mdl = tag['data']
        nr, rp = struct.unpack('<II', m.rd(mdl + 0xC4, 8))
        ng, gp = struct.unpack('<II', m.rd(mdl + 0xD0, 8))
        ns, sp = struct.unpack('<II', m.rd(mdl + 0xDC, 8))
        geos = collections.defaultdict(list)
        for ri in range(nr):
            nrp, pp = struct.unpack('<II', m.rd(rp + ri * 0x4C + 0x40, 8))
            for pi in range(nrp):
                for lod, gi in enumerate(struct.unpack('<5h', m.rd(pp + pi * 0x58 + 0x40, 10))):
                    if 0 <= gi < ng:
                        geos[gi].append([ri, pi, lod])
        seen = set()
        for gi, uses in sorted(geos.items()):
            np, pp = struct.unpack('<II', m.rd(gp + gi * 0x30 + 0x24, 8))
            for i in range(np):
                pa = pp + i * 0x68
                if pa in seen:
                    continue
                seen.add(pa)
                si = struct.unpack('<h', m.rd(pa + 4, 2))[0]
                if m.rd(pa, 1)[0] & 1:
                    skipped['not_drawn_flag'] += 1
                    continue
                if not 0 <= si < ns:
                    raise ValueError('bad shader index')
                sh = m.byid.get(m.u32(sp + si * 0x20 + 0xC))
                if not sh:
                    raise ValueError('missing shader tag')
                parts.append(dict(model=tag['name'], model_va=mdl, part_va=pa,
                                  geometry=gi, part_index=i, uses=uses, shader_va=sh['data'],
                                  vertex_format=m.u32(pa + 0x54)))
    return models, parts, dict(skipped)


def measure(emu, path, formats):
    m = HaloMap(str(path))
    emu.load(m)
    models, parts, skips = enumerate_parts(m)
    for p in parts:
        if p['vertex_format'] != 5:
            p.update(status='unsupported_vertex_format')
            skips['unsupported_vertex_format'] = skips.get('unsupported_vertex_format', 0) + 1
            continue
        try:
            p.update(emu.part(m, p['model_va'], p['part_va'], p['shader_va'], formats))
        except (ValueError, RuntimeError, MemoryError) as err:
            p.update(status='error', error=str(err))
    failures = [p for p in parts if p['status'] in ('error', 'table_refused', 'hybrid_refused', 'shader_unavailable')]
    sums = {k: sum(p.get(k, 0) for p in parts) for k in
            ('table_bytes', 'hybrid_vb_bytes', 'hybrid_header_alloc_payload', 'instructions',
             'unbuilt_vb_64B_per_edge', 'table_chunk_bytes', 'hybrid_chunk_bytes')}
    largest = max(parts, key=lambda p: p.get('table_bytes', 0) + p.get('hybrid_vb_bytes', 0), default=None)
    return dict(map=path.stem, sha256=digest(path), models=len(models), parts=len(parts), skipped=skips,
                status='incomplete' if failures or skips.get('unsupported_vertex_format') else 'measured',
                failures=len(failures), counts=dict(collections.Counter(p['status'] for p in parts)),
                **sums, estimated_ms_733mhz=sums['instructions'] * 2 / 733000,
                max_part_kernel_peak=max((p.get('peak_kernel_bytes', 0) for p in parts), default=0),
                largest_part=largest, part_results=parts)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('xbe', type=Path)
    ap.add_argument('maps', nargs='+', type=Path)
    ap.add_argument('--json', required=True, type=Path)
    ap.add_argument('--formats', action='store_true')
    args = ap.parse_args()
    paths = sorted({p for item in args.maps for p in (item.glob('*.map') if item.is_dir() else [item])})
    emu = Emu(args.xbe)
    report = dict(xbe=str(args.xbe), xbe_sha256=digest(args.xbe),
                  manifest=json.loads(args.xbe.with_suffix('.json').read_text()),
                  timing='Unicorn instructions x 2 cycles / 733 MHz; no cache/DRAM/GPU/IO costs', maps=[])
    for path in paths:
        print('measuring %s' % path, flush=True)
        try:
            report['maps'].append(measure(emu, path, args.formats))
        except (OSError, ValueError, struct.error) as err:
            report['maps'].append(dict(map=path.stem, status='load_error', error=str(err)))
        # Checkpoint after each map, including failures; do not silently drop one.
        args.json.write_text(json.dumps(report, indent=2) + '\n')
        row = report['maps'][-1]
        print('%s: %s%s' % (row['map'], row['status'],
              ' (%d parts, %d failures)' % (row['parts'], row['failures'])
              if 'parts' in row else ': ' + row['error']), flush=True)
    available = {r['map'] for r in report['maps'] if r['status'] != 'load_error'}
    report['missing_campaign'] = [n for n in CAMPAIGN if n not in available]
    report['missing_stock_mp'] = [n for n in MP if n not in available]
    report['complete_campaign'] = not report['missing_campaign']
    args.json.write_text(json.dumps(report, indent=2) + '\n')
    for row in report['maps']:
        if row['status'] == 'load_error':
            print('{map}: LOAD ERROR: {error}'.format(**row))
        else:
            print('{map}: {models} models, {parts} parts, tables {table_bytes} B, VBs {hybrid_vb_bytes} B, {instructions} instructions, {estimated_ms_733mhz:.3f} ms; {status}'.format(**row))
    return 2 if report['missing_campaign'] or any(r['status'] != 'measured' for r in report['maps']) else 0


if __name__ == '__main__':
    sys.exit(main())
