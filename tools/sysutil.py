"""Portable process and lock helpers for the tooling (#393, D-proc-119: tooling runs Windows-native, Linux still works).

  lock_nb(fd) / lock_wait(fd)    an exclusive advisory lock on an open file: fcntl.flock on Linux, msvcrt.locking (byte 0) on Windows
  note_path(p) / read_note(p) / write_note(fd, p, text)   who holds a lock: the file's own text on Linux, the sidecar `p.who` on
                                 Windows (a locked byte range cannot be read by other processes; this matches the gate's lock.rs)
  parent_of(pid) / alive(pid) / descendants(pid) / kill_tree(pid)   process facts without /proc or process groups on Windows
  new_group_kwargs()             Popen kwargs that start the child in its own group (setsid / CREATE_NEW_PROCESS_GROUP)
  kill_group(proc)               kill that child and everything below it
  python()                       the interpreter for a child Python: this one (sys.executable)
"""
import ctypes, os, signal, subprocess, sys, time

WIN = os.name == 'nt'
if WIN:
    import msvcrt
else:
    import fcntl


def lock_nb(fd):
    """take the exclusive lock on fd without waiting; OSError when another process holds it"""
    if WIN:
        os.lseek(fd, 0, os.SEEK_SET)
        try: msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError as e: raise BlockingIOError(*e.args) from None   # callers treat any OSError as 'busy'
    else:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def lock_wait(fd, poll=0.2):
    """take the exclusive lock on fd, waiting for the holder"""
    if not WIN:
        fcntl.flock(fd, fcntl.LOCK_EX); return
    while True:
        try: lock_nb(fd); return
        except OSError: time.sleep(poll)


def note_path(path): return path + '.who' if WIN else path


def read_note(path):
    try:
        with open(note_path(path)) as f: return f.read().strip()
    except OSError: return ''


def write_note(fd, path, text):
    """best effort: the holder's name for the next waiter (the lock, not this text, is the truth)"""
    try:
        if WIN:
            with open(note_path(path), 'w') as f: f.write(text)
        else:
            os.ftruncate(fd, 0); os.lseek(fd, 0, os.SEEK_SET); os.write(fd, text.encode())
    except OSError: pass


# ---- processes -------------------------------------------------------------------------------------------------------
def _table():
    """{pid: parent pid} of every process"""
    if not WIN:
        t = {}
        for n in os.listdir('/proc'):
            if n.isdigit():
                try:
                    with open('/proc/%s/stat' % n) as f: t[int(n)] = int(f.read().rsplit(')', 1)[1].split()[1])
                except (OSError, ValueError, IndexError): pass
        return t
    from ctypes import wintypes

    class PE(ctypes.Structure):
        _fields_ = [('dwSize', wintypes.DWORD), ('cntUsage', wintypes.DWORD), ('th32ProcessID', wintypes.DWORD),
                    ('th32DefaultHeapID', ctypes.c_size_t), ('th32ModuleID', wintypes.DWORD), ('cntThreads', wintypes.DWORD),
                    ('th32ParentProcessID', wintypes.DWORD), ('pcPriClassBase', ctypes.c_long), ('dwFlags', wintypes.DWORD),
                    ('szExeFile', ctypes.c_wchar * 260)]
    k = ctypes.WinDLL('kernel32', use_last_error=True)
    k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k.Process32FirstW.argtypes = k.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PE)]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    snap = k.CreateToolhelp32Snapshot(0x2, 0)                       # TH32CS_SNAPPROCESS
    t = {}
    if snap in (None, wintypes.HANDLE(-1).value): return t
    try:
        pe = PE(); pe.dwSize = ctypes.sizeof(PE)
        ok = k.Process32FirstW(snap, ctypes.byref(pe))
        while ok:
            t[pe.th32ProcessID] = pe.th32ParentProcessID
            ok = k.Process32NextW(snap, ctypes.byref(pe))
    finally: k.CloseHandle(snap)
    return t


def parent_of(pid):
    """parent pid, or 0 when the process is gone"""
    return _table().get(pid, 0)


def alive(pid):
    """whether process pid is running"""
    if not WIN:
        try: os.kill(pid, 0)
        except ProcessLookupError: return False
        except PermissionError: return True
        return True
    k = ctypes.WinDLL('kernel32', use_last_error=True)
    k.OpenProcess.restype = ctypes.c_void_p
    h = k.OpenProcess(0x1000, False, pid)                           # PROCESS_QUERY_LIMITED_INFORMATION
    if not h: return False
    try:
        code = ctypes.c_ulong()
        return bool(k.GetExitCodeProcess(ctypes.c_void_p(h), ctypes.byref(code))) and code.value == 259   # STILL_ACTIVE
    finally: k.CloseHandle(ctypes.c_void_p(h))


def ancestors(pid=None):
    """the pids above `pid` (default this process), nearest first"""
    t = _table(); cur = pid or os.getpid(); out = []
    for _ in range(4096):
        cur = t.get(cur, 0)
        if cur <= 0 or cur in out: break
        out.append(cur)
    return out


def descendants(pid):
    t = _table(); out = []; frontier = [pid]
    while frontier:
        q = frontier.pop()
        for p, pp in t.items():
            if pp == q and p != pid and p not in out: out.append(p); frontier.append(p)
    return out


def kill_tree(pid):
    """kill pid and everything below it (taskkill /T /F on Windows; the descendants then the pid on Linux)"""
    if WIN:
        subprocess.run(['taskkill', '/T', '/F', '/PID', str(pid)], capture_output=True, creationflags=0x08000000)
        return
    for p in descendants(pid) + [pid]:
        try: os.kill(p, signal.SIGKILL)
        except OSError: pass


def new_group_kwargs():
    """Popen kwargs: the child leads its own process group / console group"""
    return {'creationflags': 0x00000200 | 0x08000000} if WIN else {'start_new_session': True}   # NEW_PROCESS_GROUP | NO_WINDOW


def kill_group(proc):
    """kill a child started with new_group_kwargs, with its descendants and (Linux) the rest of its group"""
    if WIN:
        kill_tree(proc.pid); return
    try: os.killpg(proc.pid, signal.SIGKILL)
    except OSError: pass


def tool(kind):
    """the program for a build tool (cc ld objcopy nm ar objdump nasm), as gate/crates/build/src/proc.rs `tool` resolves it: the env var
    H720_<KIND>; on Windows the i686-elf-/i386-elf- cross tool in the nearest parent folder's toolchain/bin (or H720_TOOLCHAIN),
    nasm from PATH or the NASM install; else the bare name (gcc for cc)"""
    v = os.environ.get('H720_' + kind.upper(), '').strip()
    if v: return v
    bare = 'gcc' if kind == 'cc' else kind
    if not WIN: return bare
    import shutil
    if kind == 'nasm':
        if shutil.which('nasm'): return 'nasm'
        for p in (os.path.join(os.environ.get('LOCALAPPDATA', ''), 'bin', 'NASM', 'nasm.exe'), r'C:\Program Files\NASM\nasm.exe'):
            if os.path.isfile(p): return p
        return 'nasm'
    dirs = [os.environ['H720_TOOLCHAIN']] if os.environ.get('H720_TOOLCHAIN') else []
    d = os.path.dirname(os.path.abspath(__file__))
    while True:
        dirs.append(os.path.join(d, 'toolchain', 'bin')); up = os.path.dirname(d)
        if up == d: break
        d = up
    dirs.append(r'C:\h720\toolchain\bin')
    for d in dirs:
        for prefix in ('i686-elf-', 'i386-elf-'):
            f = os.path.join(d, prefix + bare + '.exe')
            if os.path.isfile(f): return f
    return bare


def link_file(src, dst):
    """dst -> src: a symlink; where that is not allowed (Windows without the privilege) a hard link, else a copy"""
    import shutil
    try: os.symlink(src, dst); return
    except OSError: pass
    try: os.link(src, dst)
    except OSError: shutil.copyfile(src, dst)


def python():
    """the interpreter for a child Python"""
    return sys.executable or ('python' if WIN else 'python3')


if __name__ == '__main__':       # python tools/sysutil.py trylock FILE: exit 0 when nobody holds the lock on FILE, 1 when someone does
    if sys.argv[1:2] == ['trylock'] and len(sys.argv) == 3:
        _fd = os.open(sys.argv[2], os.O_RDWR | os.O_CREAT | getattr(os, 'O_BINARY', 0))
        try: lock_nb(_fd)
        except OSError: sys.exit(1)
        sys.exit(0)
    sys.exit('usage: sysutil.py trylock FILE')
