"""deploy_safety.py - what is left of the old PC-side deploy checks (#72): `win_flags`, the creationflags every PC-side subprocess spawn
under tools/ passes (#151, tests/host/test_no_window.py). The deploy checks, the boot-record parser and the build guard went with the
Python console path (#634 S9; full copy in archive/s9_20261208/tools/deploy_safety.py): the console path is tools/xbx (Go). Pure, no state."""
import os


def win_flags(extra=0):
    """#151: subprocess creationflags for a PC-side spawn: CREATE_NO_WINDOW (0x08000000) on Windows, so no console window pops up on the
    owner's screen while jobs run; `extra` (e.g. CREATE_NEW_PROCESS_GROUP) is OR'ed in. 0 elsewhere (POSIX Popen takes creationflags=0)."""
    return (extra | 0x08000000) if os.name == 'nt' else 0
