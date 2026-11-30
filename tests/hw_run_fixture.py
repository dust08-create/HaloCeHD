#!/usr/bin/env python3
"""test fixture for `hw.py run` (tests/test_hw.py): writes / reads one dword through prof_run.agent like the
measure tools, then sleeps (SLEEP_S >= 0) or peeks in a loop until interrupted (SLEEP_S = loop, like ocs_ab's
sampling, so SIGINT lands mid-command), restores in `finally` (the SIGINT path), exits with the given code.
    python3 tools/hw.py run -- tests/hw_run_fixture.py ADDR [SLEEP_S|loop] [EXIT]"""
import os, signal, sys, time
signal.signal(signal.SIGINT, signal.default_int_handler)   # #73: under nohup / setsid SIGINT is inherited as ignored; the tests need KeyboardInterrupt
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'tools'))
import prof_run as PR
addr = int(sys.argv[1], 0); sleep = sys.argv[2] if len(sys.argv) > 2 else '0'; rc = int(sys.argv[3]) if len(sys.argv) > 3 else 0
try:
    PR.w32(addr, 0x1234); print('read %#x' % PR.r32(addr), flush=True)
    if sleep == 'loop':
        while True: PR.peek(addr, 64)
    time.sleep(float(sleep))
finally:
    PR.w32(addr, 0); print('restored', flush=True)
sys.exit(rc)
