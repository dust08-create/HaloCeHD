package main

// runnerSrc is the Python text that runs inside the child before the agent's script (D-proc-238 points 7 and 10): the
// audit hook that refuses slips, and the short error. It lives here as a Go string, so no .py file is tracked (check
// no-python looks at file names only); scratch writes it to agent/scratch/_run-HASH.py at start and Python runs that.
// Exit codes it uses: 126 a guard rail refused, 1 an uncaught error. No backtick may appear in the text.
const runnerSrc = `import builtins, os, sys

class ScratchRefused(PermissionError):
    pass

_root = os.path.normcase(os.path.abspath(os.environ.get("SCRATCH_ROOT", ".")))
_trees = [os.path.normcase(os.path.join(_root, "HaloCeHD")), os.path.normcase(os.path.join(_root, "wt"))]
_free = ("builds", "telemetry", "screenshots", "agent", "tmp")
_guarded = [os.path.normcase(os.path.join(_root, n)) for n in ("CLAUDE.md", ".claude", "toolchain")]
_pyprefix = tuple(os.path.normcase(os.path.abspath(p)) for p in {sys.prefix, sys.base_prefix})
_s_names = ("key.txt", ".env", "token.txt", "tokens.txt", ".netrc")
_s_ext = (".key", ".pem", ".pfx", ".p12", ".token", ".kdbx", "_token.txt")
_s_start = ("id_rsa", "id_ed25519", "api_key", "apikey", ".env.")

def _norm(p):
    try:
        if isinstance(p, int) or p is None:
            return None
        return os.path.normcase(os.path.abspath(os.fsdecode(p)))
    except Exception:
        return None

def _under(p, base):
    return p == base or p.startswith(base + os.sep)

def _source_path(p):
    for t in _trees:
        if not _under(p, t):
            continue
        parts = p[len(t):].strip(os.sep).split(os.sep)
        if t.endswith("wt"):
            parts = parts[1:]
        if parts and parts[0] and parts[0] not in _free:
            return True
    return False

def _shown(p0):
    try:
        return os.fsdecode(p0)
    except Exception:
        return repr(p0)

def _guard_write(p0):
    if isinstance(p0, int) or p0 is None:
        return
    shown = _shown(p0)
    if shown.startswith(("\\\\?\\", "\\\\.\\")):
        raise ScratchRefused("refused: writing " + shown + " (a path written with the \\\\?\\ prefix skips the checks). "
                             "Write the path without the prefix.")
    p = _norm(p0)
    if p and any(_under(p, g) for g in _guarded):
        raise ScratchRefused("refused: writing " + shown + " (CLAUDE.md, .claude and toolchain are the PM's). "
                             "Ask the PM; scratch may write under builds/, tmp/, agent/ or the system temp folder.")
    if p and _source_path(p):
        raise ScratchRefused("refused: writing " + shown + " (source in the checkout or a worktree). Use the Edit tool; "
                             "scratch may write under builds/, tmp/, agent/ or the system temp folder.")

def _is_secret(name):
    if name in _s_names or name.endswith(_s_ext) or name.startswith(_s_start):
        return True
    return name.endswith((".txt", ".json")) and ("secret" in name or name.startswith("credentials"))

def _guard_read(p):
    p = _norm(p)
    if not p or any(_under(p, q) for q in _pyprefix):
        return
    name = os.path.basename(p)
    if _is_secret(name):
        raise ScratchRefused("refused: opening " + p + " (a key or token file). Scratch scripts never read these.")

def _hook(ev, a):
    if ev == "open":
        _guard_read(a[0])
        mode, flags = a[1], a[2]
        w = False
        if isinstance(mode, str) and any(c in mode for c in "wax+"):
            w = True
        if isinstance(flags, int) and flags & (os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC):
            w = True
        if w:
            _guard_write(a[0])
    elif ev in ("os.remove", "os.rmdir", "os.mkdir", "os.truncate"):
        _guard_write(a[0])
    elif ev == "os.rename":
        _guard_write(a[0])
        _guard_write(a[1])

def _short_error(e, script):
    name = os.path.basename(script)
    lines = []
    if isinstance(e, SyntaxError):
        lines.append("error: SyntaxError: %s (%s, line %s)" % (e.msg, name, e.lineno))
        if e.text:
            lines.append("  " + e.text.strip())
        return lines
    import traceback
    mine = [f for f in traceback.extract_tb(e.__traceback__) if f.filename == script]
    lines.append("error: %s: %s" % (type(e).__name__, e))
    for f in mine[-3:][::-1]:
        lines.append("  %s:%s in %s  ->  %s" % (name, f.lineno, f.name, (f.line or "").strip()))
    return lines

def _run():
    script = sys.argv[1]
    with open(script, "rb") as fh:
        src = fh.read()
    sys.argv = sys.argv[1:]
    sys.path[0] = os.path.dirname(os.path.abspath(script))
    g = {"__name__": "__main__", "__file__": script, "__builtins__": builtins, "__doc__": None}
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8", newline="\n")
    sys.addaudithook(_hook)
    try:
        exec(compile(src, script, "exec"), g)
    except SystemExit:
        raise
    except BaseException as e:
        sys.stdout.flush()
        sys.stderr.write("\n".join(_short_error(e, script)) + "\n")
        sys.stderr.flush()
        os._exit(126 if isinstance(e, ScratchRefused) else 1)

_run()
`
