"""gpu_only.py - #212: the EMU_GPU_ONLY section selector of tests/emu_gpu.py (a comma list of section names; empty / unset = every
section). Kept apart from emu_gpu.py so a host test can run it without booting the emulator."""


def parse_only(raw, known):
    """The set of section names in `raw` (comma list, blanks ignored); empty set = run everything. An unknown name raises ValueError."""
    names = [n.strip() for n in (raw or '').split(',') if n.strip()]
    bad = [n for n in names if n not in known]
    if bad:
        raise ValueError('EMU_GPU_ONLY: unknown section %s; one or more of %s' % (', '.join(repr(n) for n in bad), ', '.join(sorted(known))))
    return set(names)
