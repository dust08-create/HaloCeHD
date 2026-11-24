#!/usr/bin/env python3
"""Flight recorder: fr_view.py last|loads|asserts [file or directory ...]. Default telemetry/fr.
Times are PC receipt times. UDP loss / stopped NIC cannot distinguish CPU death from transport loss.
"""
import argparse
from collections import deque
from pathlib import Path
import struct
from fr_log import records

ROOT = Path(__file__).resolve().parents[1] / 'telemetry' / 'fr'
FIELDS = 'seq presents ticks tsc_lo tsc_hi where where_p current depth ring_i'.split()


def decode(data):
    p = dict(zip(FIELDS, struct.unpack_from('<10I', data, 8)))
    p['kind'] = chr(data[6])
    p['ids'] = struct.unpack_from('<16I', data, 48)
    if p['kind'] == 'L': p['map'] = data[264:296].split(b'\0')[0].decode('latin-1')
    p['extra'] = struct.unpack_from('<%dI' % ((len(data) - 112) // 4), data, 112)
    return p


def report(command, paths=None):
    paths = [Path(p) for p in paths] if paths else [ROOT]
    files = [f for p in paths for f in (sorted(p.glob('fr_*.bin')) if p.is_dir() else [p]) if f.exists()]
    if not files:
        return 'No flight-recorder data found.\n'
    lines, tail, end = [], deque(), None
    previous_load = None
    last_seen = {}
    gpu = {}
    previous = None
    for t, data in records(files):
        p = decode(data)
        # Sequence / presents reset means a new boot. Do not mix liveness from old boots.
        if previous and p['seq'] < previous['seq'] and p['presents'] < previous['presents']:
            tail.clear(); last_seen.clear(); gpu.clear(); previous_load = None
        previous = p
        if command == 'last':
            end = t
            last_seen[p['kind']] = (t, p)
            if p['kind'] == 'H':
                for i in (0,1,2):
                    value = p['extra'][i]
                    old = gpu.get(i)
                    gpu[i] = (value, t if old and value != old[0] else old[1] if old else None)

            tail.append((t, p))
            while tail and t - tail[0][0] > 2:
                tail.popleft()
        elif command == 'asserts' and p['kind'] == 'A':
            ident, addr, value = p['extra']
            lines.append('%.6f ASSERT id=%08x address=%08x value=%08x presents=%d current=%08x' %
                         (t, ident, addr, value, p['presents'], p['current']))
        elif command == 'loads' and p['kind'] == 'L':
            x = p['extra']
            if not lines:
                lines.append('time load reason map bsp | MM: Length TotalPhysicalPages AvailablePages VirtualMemoryBytesCommitted VirtualMemoryBytesReserved CachePagesCommitted PoolPagesCommitted StackPagesCommitted ImagePagesCommitted | mod pool used/peak, contig used/peak, fb used/peak, ui used/peak, seam used/peak, scratch used/peak, pbc used/peak, gsurf_perm, allocations, overflow, object high/max, handles, mode used/peak/count, recorder core bytes')
            mm, metrics = x[5:14], x[14:38]
            vals = mm + metrics
            deltas = tuple(a-b for a,b in zip(vals,previous_load)) if previous_load else None
            lines.append('%.6f %d %s %s %d mm_status=%08x | %s | %s' %
                         (t,x[1],'map' if x[0]==1 else 'bsp',p['map'],x[3],x[4],
                          ' '.join(map(str,mm)), ' '.join('n/a' if v==0xffffffff else str(v) for v in metrics)))
            if deltas:
                lines.append('  delta | '+' '.join('%+d'%v for v in deltas[:9])+' | '+
                             ' '.join('n/a' if a==0xffffffff or b==0xffffffff else '%+d'%(a-b) for a,b in zip(metrics,previous_load[9:])))
            previous_load = vals
    if command == 'last':
        lines.append('Final 2 s before silence (PC receive time; UDP/transport loss remains possible):')
        for kind, label in [('H', 'frames'), ('D', 'beacon')]:
            if kind in last_seen:
                t, p = last_seen[kind]
                lines.append('%s last=%.6f age=%.3fs seq=%d presents=%d ticks=%d current=%08x depth=%d where=%x/%d' %
                             (label, t, end-t, p['seq'], p['presents'], p['ticks'], p['current'], p['depth'], p['where'], p['where_p']))
            else:
                lines.append('%s: absent (unknown)' % label)
        h = [(t,p) for t,p in tail if p['kind']=='H']
        if h:
            for i, label in enumerate(('GPU GET', 'GPU PUT', 'D3D write', 'completed report slot')):
                changes = [(t,p['extra'][i]) for (t,p),(_,before) in zip(h[1:],h) if p['extra'][i] != before['extra'][i]]
                lines.append('%s %08x -> %08x; %s' % (label,h[0][1]['extra'][i],h[-1][1]['extra'][i],
                             ('changed, last differing sample %.6f' % changes[-1][0]) if changes else 'unchanged in window'))
        if 'H' in last_seen:
            x=last_seen['H'][1]['extra']
            lines.append('last completed report: slot=%03x GPU timestamp=%d count=%d status=%08x; recorder TX drops=%d' %
                         (x[3], x[4] | x[5]<<32, x[6], x[7], x[8]))
        for i,label in enumerate(('GPU GET','GPU PUT','D3D write')):
            if i in gpu:
                value, changed = gpu[i]
                lines.append('%s last observed=%08x; '%(label,value) + ('last change %.6f, %.3fs before silence'%(changed,end-changed) if changed else 'no change observed in this boot'))
        if 'D' in last_seen or 'H' in last_seen:
            p = max((last_seen[k] for k in ('D','H') if k in last_seen),key=lambda item:item[0])[1]
            ids=p['ids']; i=p['ring_i']; n=min(i,16)
            lines.append('breadcrumbs oldest->newest: '+' '.join('%08x'%ids[(i-n+j)&15] for j in range(n)))
        if 'H' in last_seen and 'D' in last_seen:
            delta = last_seen['D'][0] - last_seen['H'][0]
            lines.append('Order: '+('frames stopped first; beacon continued %.3fs'%delta if delta > .25 else
                                    'beacon stopped first; frames continued %.3fs'%-delta if delta < -.25 else
                                    'frames/beacon stopped together within 250ms (order unresolved)'))
    return '\n'.join(lines or ['No %s records.' % command])+'\n'


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('command',choices=('last','loads','asserts'));p.add_argument('paths',nargs='*')
    a=p.parse_args();print(report(a.command,a.paths),end='')

if __name__=='__main__': main()
