"""Task 053 flight recorder disk envelope: <u64 receive UTC ns, u32 bytes>, HTLMR v1 packet.
Each write reaches the OS immediately. Files append across agent restarts; 256 MiB hard rotation.
"""
from datetime import datetime, timezone
from pathlib import Path
import struct
import time

HEADER = struct.Struct('<QI')
LIMIT = 256 * 1024 * 1024
SIZES = {ord('H'): 148, ord('D'): 116, ord('L'): 296, ord('A'): 124}


def valid(data):
    return (len(data) >= 8 and data[:6] == b'HTLMR\x01' and
            data[6] in SIZES and len(data) == SIZES[data[6]])


class Recorder:
    def __init__(self, root, limit=LIMIT):
        self.root, self.limit = Path(root), limit
        self.file = None
        self.day = None
        self.path = None

    def append(self, data, ns=None):
        if not valid(data):
            return False
        ns = time.time_ns() if ns is None else ns
        day = datetime.fromtimestamp(ns / 1e9, timezone.utc).strftime('%Y%m%d')
        record = HEADER.pack(ns, len(data)) + data
        if self.file is None or day != self.day or self.file.tell() + len(record) > self.limit:
            self.close()
            self.root.mkdir(parents=True, exist_ok=True)
            part = 0
            while True:
                path = self.root / ('fr_%s_%04d.bin' % (day, part))
                if not path.exists() or path.stat().st_size + len(record) <= self.limit:
                    break
                part += 1
            self.file = path.open('ab', buffering=0)
            self.path, self.day = path, day
        self.file.write(record)
        return True

    def close(self):
        if self.file:
            self.file.close()
        self.file = None


def records(paths):
    """Stream bounded records. An interrupted final write is a recoverable tail."""
    for path in sorted(map(Path, paths)):
        with path.open('rb') as f:
            while True:
                hdr = f.read(HEADER.size)
                if len(hdr) != HEADER.size:
                    break
                ns, n = HEADER.unpack(hdr)
                if n not in SIZES.values():
                    raise ValueError('%s: invalid record length %d' % (path, n))
                data = f.read(n)
                if len(data) != n:
                    break
                if not valid(data):
                    raise ValueError('%s: invalid recorder packet' % path)
                yield ns / 1e9, data
