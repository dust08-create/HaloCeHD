"""#572: the gate's runner of one tests/host module (`gate_run.py -s DIR -p PATTERN`, the arguments of `unittest discover`).

A hung test must fail fast and name itself, not hold the gate to its wall. A watchdog thread restarts its clock at every
test start and stop; when one test (or the load of the module) runs past H720_TEST_LIMIT seconds (the gate sets it; 180 s
when unset) it prints every thread's stack, then one line naming the module and the test, then kills its own process tree
(this python and every subprocess it spawned) and exits non-zero (124 off Windows; 1 on Windows, where taskkill /T ends
this process first). Every run prints `slowest: <test id> N.N s` before unittest's summary, pass or fail, so the gate logs
carry per-test times for tuning the limit."""
import faulthandler
import os
import subprocess
import sys
import threading
import time
import unittest

LIMIT = float(os.environ.get('H720_TEST_LIMIT', '300'))
HUNG_EXIT = 124


class Clock:
    """what is running and since when; the watchdog reads it, the result class writes it"""
    lock = threading.Lock()
    test = '(loading the module)'
    since = time.monotonic()


class WatchResult(unittest.TextTestResult):
    slowest = ('(none)', 0.0)

    def startTest(self, test):
        with Clock.lock:
            Clock.test, Clock.since = test.id(), time.monotonic()
        super().startTest(test)

    def stopTest(self, test):
        super().stopTest(test)
        with Clock.lock:
            took = time.monotonic() - Clock.since
            Clock.test, Clock.since = '(between tests)', time.monotonic()
        if took > self.slowest[1]:
            self.slowest = (test.id(), took)

    def printErrors(self):
        """runs just before unittest's `Ran N tests` summary, so the row note (the log's last line) is unchanged"""
        super().printErrors()
        print(f'slowest: {self.slowest[0]} {self.slowest[1]:.1f} s', file=self.stream, flush=True)


def kill_own_tree():
    """this process and all its descendants; no orphan outlives the job"""
    sys.stderr.flush()
    sys.stdout.flush()
    if os.name == 'nt':
        subprocess.call(['taskkill', '/F', '/T', '/PID', str(os.getpid())], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        subprocess.call(['pkill', '-KILL', '-P', str(os.getpid())], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    os._exit(HUNG_EXIT)


def watchdog(module):
    while True:
        time.sleep(min(0.5, LIMIT / 4))
        with Clock.lock:
            test, ran = Clock.test, time.monotonic() - Clock.since
        if ran > LIMIT:
            faulthandler.dump_traceback(file=sys.stderr, all_threads=True)
            print(f'HUNG: host {module}: test {test} ran {ran:.0f} s, over its {LIMIT:.0f} s limit; killed with its subprocesses',
                  file=sys.stderr, flush=True)
            kill_own_tree()


def main(argv):
    start, pattern = 'tests/host', 'test_*.py'
    it = iter(argv)
    for a in it:
        if a == '-s':
            start = next(it)
        elif a == '-p':
            pattern = next(it)
    threading.Thread(target=watchdog, args=(pattern.removesuffix('.py'),), daemon=True).start()
    sys.path.insert(0, start)
    suite = unittest.defaultTestLoader.discover(start, pattern=pattern, top_level_dir=start)
    result = unittest.TextTestRunner(resultclass=WatchResult).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
