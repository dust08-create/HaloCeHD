#!/usr/bin/env python3
"""check_alloc.py - task 044a (issue #44 rule 1): a direct contiguous-memory allocation lives in the memory module only.

Scans src/ (.c .h .asm .inc; src/gen is generated and skipped) for a use of
  - a name: MmAllocateContiguousMemory / MmAllocateContiguousMemoryEx (also the asm pointer ptr_MmAllocateContiguous),
    XPhysicalAlloc, D3D_AllocContiguousMemory, and the contiguous wrappers of this tree: se_kalloc, GS_KALLOC,
    gsurf_perm_alloc, gsurf_fbp_alloc, gsurf_mode_alloc, fr_contig_alloc, fb_pool_alloc;
  - a numeric literal (any spelling: 0x1D6728, 0x001D6728, 1926952, 1D6728h) equal to a stock import slot:
    0x1D6728 (MmAllocateContiguousMemoryEx) or 0x1D66D4 (MmAllocateContiguousMemory), or the call encoding
    slot << 8 | 0x15 (0x1D672815, FF 15 imm32 read as a dword in the patch tables);
  - a kernel export ordinal through kx_export(...) equal to 165 or 166 (any spelling).
Comments and string / char literals are blanked first, so a mention in a comment does not count.
The memory module (the "memory" entry of docs/design/live/modules.json) is exempt. Any other site must be listed in
tests/alloc_baseline.txt as `path:function reason`, function = the innermost enclosing C function (a prototype or a
definition header counts as its own function; file scope: '<top>') or the nearest asm label. One line covers every site
in that function. A baseline line that matches no site is reported as stale (a note, not a failure), as check_hotpath does.
Out of scope (known holes): D3D CreateTexture / CreateSurface / CreateVertexBuffer, XMemAlloc, names pasted together by
the preprocessor, and an indirect call through a register loaded with a slot value elsewhere.

usage: python3 tests/check_alloc.py     exit 1 on any site outside the memory module that is not baselined, or on a
                                        baseline line without a reason
"""
import glob, json, os, re, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASELINE = os.path.join(ROOT, 'tests', 'alloc_baseline.txt')
MODULES = os.path.join(ROOT, 'docs', 'design', 'live', 'modules.json')
EXTS = ('.c', '.h', '.asm', '.inc')
ALLOC_NAME = re.compile(
    r'(?:(?<=ptr_)|(?<!\w))(?:MmAllocateContiguous(?:Memory(?:Ex)?)?|XPhysicalAlloc|D3D_AllocContiguousMemory'
    r'|se_kalloc|GS_KALLOC|gsurf_perm_alloc|gsurf_fbp_alloc|gsurf_mode_alloc|fr_contig_alloc|fb_pool_alloc)(?!\w)')
NUM = re.compile(r'(?<![\w.])(0[xX][0-9A-Fa-f]+|[0-9][0-9A-Fa-f]*[hH]|[0-9]+)(?![\w.])')
ORD = re.compile(r'kx_export\(\s*([0-9A-Za-z_]+)\s*\)')
SLOTS = {0x1D6728, 0x1D66D4}                 # stock kernel import slots of the two contiguous allocators
ORDINALS = {165, 166}                        # MmAllocateContiguousMemory, MmAllocateContiguousMemoryEx
C_KEYWORDS = {'if', 'while', 'for', 'switch', 'sizeof', 'return', '__attribute__', 'defined'}
C_TYPES = re.compile(r'[us]\d+|void|int|char|float|double|long|short|unsigned|signed|struct|const|static|inline')


def numval(tok):
    """the int of a NASM / C numeric spelling; ValueError if it is not one"""
    if tok[:2].lower() == '0x': return int(tok[2:], 16)
    if tok[-1:] in ('h', 'H'): return int(tok[:-1], 16)
    return int(tok, 10)


def strip(text, asm):
    """text with comments and string / char literals blanked to spaces (newlines kept, so offsets map to lines)"""
    out, i, n = [], 0, len(text)
    while i < n:
        c = text[i]
        if not asm and text.startswith('/*', i):
            j = text.find('*/', i + 2)
            j = n if j < 0 else j + 2
            out.append(''.join('\n' if ch == '\n' else ' ' for ch in text[i:j])); i = j; continue
        if (not asm and text.startswith('//', i)) or (asm and c == ';'):
            j = text.find('\n', i)
            j = n if j < 0 else j
            out.append(' ' * (j - i)); i = j; continue
        if c in '"\'':
            j = i + 1
            while j < n and text[j] not in (c, '\n'):
                j += 2 if (not asm and text[j] == '\\') else 1
            end = j + 1 if j < n and text[j] == c else j
            out.append(c + ' ' * (j - i - 1) + (c if end > j else ''))
            i = end; continue
        out.append(c); i += 1
    return ''.join(out)


def c_func_name(pending):
    """the function a file-scope '{' opens: the first `name(` in the header text that is not a keyword or type"""
    for m in re.finditer(r'\b([A-Za-z_]\w*)\s*\(', pending):
        name = m.group(1)
        if name not in C_KEYWORDS and not C_TYPES.fullmatch(name): return name
    return None


def c_enclosing(text, positions):
    """{position: enclosing C function, '<top>' at file scope} for each position. A position in a function header
    (before its '{') belongs to that function; in a prototype (ended by ';') it belongs to '<top>'."""
    res, todo, k = {}, sorted(positions), 0
    depth, name, pend, pend_pos = 0, '<top>', [], []
    for i, ch in enumerate(text):
        while k < len(todo) and todo[k] == i:
            if depth == 0: pend_pos.append(i)
            else: res[i] = name
            k += 1
        if ch == '{':
            if depth == 0:
                fn = c_func_name(''.join(pend)) or '<top>'
                for p in pend_pos: res[p] = fn
                name = fn; pend = []; pend_pos = []
            depth += 1
        elif ch == '}':
            depth = max(0, depth - 1)
            if depth == 0: name = '<top>'; pend = []; pend_pos = []
        elif depth == 0:
            if ch == ';':
                for p in pend_pos: res[p] = '<top>'
                pend = []; pend_pos = []
            else: pend.append(ch)
    for p in pend_pos: res[p] = '<top>'
    return res


def asm_enclosing(text, positions):
    """{position: nearest preceding non-local asm label, '<top>' before any} for each position"""
    labels = [(m.start(), m.group(1)) for m in re.finditer(r'^([A-Za-z_]\w*)\s*:', text, re.M)]
    res = {}
    for p in positions:
        name = '<top>'
        for start, lab in labels:
            if start > p: break
            name = lab
        res[p] = name
    return res


def hits(text):
    """[(offset, kind, token)]: names, numeric slot values (normalised), kernel ordinals"""
    out = [(m.start(), 'name', m.group(0)) for m in ALLOC_NAME.finditer(text)]
    for m in NUM.finditer(text):
        try: v = numval(m.group(1))
        except ValueError: continue
        if v in SLOTS: out.append((m.start(), 'slot', m.group(1)))
        elif (v >> 8) in SLOTS and (v & 0xFF) == 0x15: out.append((m.start(), 'slot-call', m.group(1)))
    for m in ORD.finditer(text):
        try: v = numval(m.group(1))
        except ValueError: continue
        if v in ORDINALS: out.append((m.start(), 'ordinal', m.group(0)))
    return sorted(out)


def sites_in(src_text, asm):
    """[(line, function, kind, token)] for one file's source text"""
    text = strip(src_text, asm)
    found = hits(text)
    enc = (asm_enclosing if asm else c_enclosing)(text, [h[0] for h in found])
    return [(text.count('\n', 0, p) + 1, enc[p], kind, tok) for p, kind, tok in found]


def rel_of(path, root=ROOT):
    return os.path.relpath(path, root).replace(os.sep, '/')


def scan(root=ROOT):
    """every site under src/ as dicts {path, line, func, kind, token}"""
    out = []
    for dp, dns, fns in os.walk(os.path.join(root, 'src')):
        dns[:] = sorted(d for d in dns if d != 'gen')
        for fn in sorted(fns):
            if not fn.endswith(EXTS): continue
            path = os.path.join(dp, fn)
            with open(path, encoding='utf-8', errors='replace') as fh: src = fh.read()
            for line, func, kind, tok in sites_in(src, fn.endswith(('.asm', '.inc'))):
                out.append(dict(path=rel_of(path, root), line=line, func=func, kind=kind, token=tok))
    return out


def memory_files(root=ROOT):
    """the files of the 'memory' module (docs/design/live/modules.json), as repo-relative paths"""
    with open(os.path.join(root, 'docs', 'design', 'live', 'modules.json'), encoding='utf-8') as fh:
        mods = json.load(fh)
    out = set()
    for pat in mods.get('memory', []):
        for p in glob.glob(os.path.join(root, pat), recursive=True): out.add(rel_of(p, root))
    return out


def load_allow(path):
    """(dict 'file:function' -> reason, [(line_no, text)] of lines without a reason)"""
    allow, bad = {}, []
    if not os.path.exists(path): return allow, bad
    with open(path, encoding='utf-8') as fh:
        for n, line in enumerate(fh, 1):
            s = line.strip()
            if not s or s.startswith('#'): continue
            key, _, reason = s.partition(' ')
            if ':' not in key or not reason.strip(): bad.append((n, s))
            else: allow[key] = reason.strip()
    return allow, bad


def judge(sites, allow, exempt):
    """(new offenders, allowlisted count, stale allowlist keys)"""
    offenders, used, allowed = [], set(), 0
    for s in sites:
        if s['path'] in exempt: continue
        key = '%s:%s' % (s['path'], s['func'])
        if key in allow: used.add(key); allowed += 1
        else: offenders.append(s)
    return offenders, allowed, sorted(set(allow) - used)


def main():
    allow, bad = load_allow(BASELINE)
    sites = scan(ROOT)
    exempt = memory_files(ROOT)
    offenders, allowed, stale = judge(sites, allow, exempt)
    for n, s in bad:
        print('FAIL tests/alloc_baseline.txt:%d needs `path:function reason`: %s' % (n, s))
    for s in offenders:
        print('FAIL %s:%d in %s: direct contiguous allocation (%s %s) outside the memory module' %
              (s['path'], s['line'], s['func'], s['kind'], s['token']))
        print('     fix: go through the memory module (src/mem64.c), or allowlist `%s:%s <reason>` in tests/alloc_baseline.txt' %
              (s['path'], s['func']))
    for k in stale: print('note: tests/alloc_baseline.txt entry %s matches no site (remove it)' % k)
    if bad or offenders:
        print('alloc: FAILED (%d new site(s))' % len(offenders)); sys.exit(1)
    print('alloc: %d site(s) in %d file(s), %d baselined, 0 new (memory module exempt: %d file(s))' %
          (len(sites), len(set(s['path'] for s in sites)), allowed, len(exempt)))


if __name__ == '__main__':
    main()
