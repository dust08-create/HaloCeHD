#!/usr/bin/env python3
"""Lease-aware BUG-040 soak. Dry run uses one persistent hw.Sim and skips poll sleeps.

python tools/soak.py --arms off,off,on --minutes 10 --map a10 --diff easy \
    --via menu --task 050 [--set sym=hex ...] [--owner NAME]
    [--scene NAME] [--pattern idle|pause|toggle|crawl|getloop] [--k 2] [--crop 640x360]

Patterns (task 076, BUG-040 arms), each run for --minutes per cycle after the load (and the optional scene-load):
  idle    the game runs, one state poll per minute (the original soak)
  pause   game_speed 0 held, one state poll per minute
  toggle  pause / resume every 10 s (game_speed transitions only)
  crawl   the 073 sweep's crawl step, looped: resume, look, pause, burst arm (src hook) + trigger, fetch, rm
  getloop paused; ONE burst, then its files fetched again and again (large file serving while paused, no capture)
A failing step is followed by a state read, so a dead console ends the run as CONSOLE DOWN (exit 3) like the idle poll.
"""
import argparse
import json
import math
from pathlib import Path
import re
import shutil
import sys
import time

import hw
import fr_view
REFCHECK_FIXTURES = {'soak.md'}  # the run report this tool writes into its output folder


def parser():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument('--arms', default='off,off,on')                  # off / on = SEAM forced; none = no seam calls (pre-SEAM builds)
    p.add_argument('--build', help='ensure_build TAG before the first cycle (a builds/TAG.* set)')
    p.add_argument('--minutes', type=float, default=10)
    p.add_argument('--map', default='a10')
    p.add_argument('--diff', choices=('easy', 'normal', 'heroic', 'legendary'), default='easy')
    p.add_argument('--via', choices=('menu', 'pc'), default='menu')
    p.add_argument('--task', required=True)
    p.add_argument('--set', action='append', default=[])
    p.add_argument('--post-set', action='append', default=[], help='sym=hex poked after the load / scene-load (e.g. 0x2FAB50=01 deathless)')
    p.add_argument('--owner', default=hw.OWNER or 'soak')
    p.add_argument('--scene', help='hw scene-load NAME after the load (e.g. b30_beach)')
    p.add_argument('--scene-tol', default='0.6')
    p.add_argument('--pattern', choices=('idle', 'pause', 'toggle', 'crawl', 'getloop'), default='idle')
    p.add_argument('--k', type=int, default=2)
    p.add_argument('--crop', default='640x360')
    p.add_argument('--dry-run', action='store_true')
    p.add_argument('--assume')
    return p


class Runner:
    def __init__(self, args):
        self.args = args
        self.root = Path(hw.MOD) / 'telemetry' / args.task
        self.root.mkdir(parents=True, exist_ok=True)
        self.rows = []
        self.elapsed = 0.0
        self.last_ticks = None
        self.unpaused = False

    def event(self, event, **data):
        with (self.root / 'soak.jsonl').open('a', encoding='utf-8') as f:
            f.write(json.dumps(dict(time=time.time(), event=event, **data), default=str) + '\n')

    def call(self, *argv):
        # Each primitive gets its own budget; the entire soak outlives a shell call.
        hw.DEADLINE = time.time() + hw.BUDGET
        sub, a, flags = hw.parse(list(argv))
        hw.START_PAUSE = flags.get('--start-pause', False)
        try:
            out = hw.run(sub, a, flags)
            logged = {k: v for k, v in out.items() if k != 'token'} if isinstance(out, dict) else out
            self.event('hw', args=argv, result=logged)
            return out
        except Exception as e:
            self.event('hw_error', args=argv, error=str(e))
            raise

    def resume_once(self):
        if self.unpaused:
            raise hw.HwError('paused or flat ticks again after the one resume attempt')
        self.unpaused = True
        self.call('resume', '--start-pause')

    def read_state(self):
        v = self.call('state')
        if v.get('console_down'):
            raise hw.ConsoleDown(str(v['console_down']))
        if v.get('stale') or v.get('screen') == 'offline':
            # state is a snapshot: use hw's health diagnosis to establish the
            # down latch rather than treating a hard lock as an ordinary error.
            health = self.call('health')
            if health.get('console_down'):
                raise hw.ConsoleDown(str(health['console_down']))
            if health.get('health') == 'hung':
                hw.set_latch('hung during soak: game thread stuck; only a reset clears it', health=health)
            raise hw.HwError('soak state stale/offline: %s' % health)
        return v

    def check_state(self, previous=None, paused_ok=False):
        v = self.read_state()
        self.last_ticks = v.get('ticks')
        if v.get('screen') != 'game' or hw.short(v.get('map')) != self.args.map:
            raise hw.HwError('soak left the requested game: %s' % v)
        if paused_ok:
            return v
        if v.get('paused') or (previous is not None and self.last_ticks == previous):
            self.resume_once()
        return v

    def step(self, *argv):
        """one pattern command; a failure is diagnosed with a state read (raises ConsoleDown on a dead console)"""
        try:
            return self.call(*argv)
        except hw.ConsoleDown:
            raise
        except hw.HwError:
            self.read_state()
            raise

    def nap(self, sec):
        if not self.args.dry_run:
            time.sleep(sec)
        self.elapsed = self.elapsed + sec if self.args.dry_run else time.monotonic() - self.t0

    def burst_once(self):
        self.step('burst', 'arm', 'k=%d' % self.args.k, 'crop=' + self.args.crop, 'stride=1', 'src=hook')
        st = self.step('burst', 'trigger', 'wait=true')
        return st.get('dir') if isinstance(st, dict) else None

    def fetch(self, n):
        """every file again (burst fetch skips files already here with the right size: remove the local copy first)"""
        local = hw.MODREL + '/telemetry/%s/burst' % self.args.task
        shutil.rmtree(hw._local(local)[1], ignore_errors=True)
        self.step('burst', 'fetch', 'n=%d' % n, 'local=' + local)

    def hold(self, duration):
        """run the pattern for `duration` seconds of this cycle (self.elapsed counts it)"""
        pat, polled = self.args.pattern, 0.0
        if pat == 'idle':
            while self.elapsed < duration:
                wait = min(60, duration - self.elapsed)
                previous = self.last_ticks
                self.nap(wait)
                self.call('lease', 'renew', 'ttl=900')
                self.check_state(previous)
                self.event('poll', minutes=self.elapsed / 60, ticks=self.last_ticks)
            return
        burst_dir = None
        if pat != 'toggle':
            self.step('pause')
        if pat == 'getloop':
            burst_dir = self.burst_once()
        steps = 0
        try:
            while self.elapsed < duration:
                if pat == 'pause':
                    self.nap(min(60, duration - self.elapsed))
                elif pat == 'toggle':
                    self.step('pause'); self.nap(5); self.step('resume'); self.nap(5)
                elif pat == 'crawl':
                    self.step('resume'); self.step('look', '1200', '0', '6'); self.step('pause'); self.nap(1)
                    n = self.burst_once()
                    if n is not None:
                        self.fetch(n); self.step('burst', 'rm', 'n=%d' % n)
                    self.nap(1)
                elif pat == 'getloop':
                    if burst_dir is not None:
                        self.fetch(burst_dir)
                    self.nap(1)
                steps += 1
                if self.elapsed - polled >= 60 or self.elapsed >= duration:
                    polled = self.elapsed
                    self.call('lease', 'renew', 'ttl=900')
                    self.check_state(paused_ok=pat != 'toggle')
                    self.event('poll', minutes=self.elapsed / 60, ticks=self.last_ticks, pattern=pat, steps=steps)
        finally:
            self.event('pattern_end', pattern=pat, steps=steps)
        if burst_dir is not None:
            self.step('burst', 'rm', 'n=%d' % burst_dir)
        self.step('resume')

    def load(self, via):
        try:
            return self.call('to_game', self.args.map, self.args.diff, 'fresh=true', 'via=' + via)
        except hw.ConsoleDown:
            raise
        except hw.HwError:
            self.read_state()
            raise

    def cycle(self, arm):
        self.call('lease', 'acquire', 'task=' + self.args.task, 'ttl=900')
        try:
            if self.args.build and not getattr(self, 'built', False):
                for attempt in range(8):                      # ensure_build resumes an in-flight deploy: re-run it
                    try:
                        self.event('ensure_build', build=self.args.build, attempt=attempt + 1)
                        self.call('ensure_build', self.args.build); break
                    except (hw.Unknown, hw.Pending):
                        if attempt == 7: raise
                self.built = True
            if arm != 'none':
                self.call('seam', arm)
            for setting in self.args.set:
                sym, hx = setting.split('=', 1)
                self.call('poke', sym, hx)
            try:
                self.load(self.args.via)
            except hw.ConsoleDown:
                raise
            except hw.HwError as e:
                # Known to_menu bug can reload the level despite reporting failure.
                # Inspect first; never blindly replay a command with an unknown outcome.
                if isinstance(e, (hw.Unknown, hw.Pending)) or ('to_menu' not in str(e) and 'pause menu' not in str(e)):
                    raise
                self.resume_once()
                self.load('pc')
            if self.args.scene:
                self.step('scene-load', self.args.scene, 'tol=' + self.args.scene_tol)
            for setting in self.args.post_set:
                sym, hx = setting.split('=', 1)
                self.call('poke', sym, hx)
            seam = self.call('seam', 'status') if arm != 'none' else None
            if seam is not None and seam['on'] != (1 if arm == 'on' else 0):
                raise hw.HwError('SEAM arm mismatch: requested %s, got %s' % (arm, seam['on']))
            self.check_state()
            self.t0 = time.monotonic()
            self.hold(self.args.minutes * 60)
        finally:
            # Release does not clear the console-down latch.
            try:
                self.call('lease', 'release')
            except hw.HwError as e:
                self.event('release_error', error=str(e))

    def run(self):
        rc = 0
        for i, arm in enumerate(self.args.arms.split(','), 1):
            self.elapsed, self.last_ticks, self.unpaused = 0.0, None, False
            result = 'done'
            self.event('cycle_start', cycle=i, arm=arm)
            try:
                self.cycle(arm)
            except hw.ConsoleDown as e:
                rc, result = 3, 'CONSOLE DOWN: ' + str(e)
            except (hw.HwError, OSError, ValueError) as e:
                rc, result = 1, str(e)
            except KeyboardInterrupt:
                rc, result = 130, 'interrupted'
            except Exception as e:                      # a tool bug must still end the cycle with a row, not a traceback
                rc, result = 1, 'tool error %s: %s' % (type(e).__name__, e)
            self.rows.append((i, arm, result.replace('|', '/').replace('\n', ' '), round(self.elapsed / 60, 3), self.last_ticks))
            self.event('cycle_end', cycle=i, arm=arm, result=result, rc=rc, minutes=self.elapsed / 60, ticks=self.last_ticks)
            with (self.root / 'soak.md').open('w', encoding='utf-8') as f:
                f.write('| cycle | arm | result | minutes survived | last ticks |\n|---|---|---|---|---|\n')
                for row in self.rows:
                    f.write('| ' + ' | '.join(map(str, row)) + ' |\n')
            if rc == 3:
                # PC disk only: the console is down, so never issue another console request.
                with (self.root / 'soak.md').open('a', encoding='utf-8') as f:
                    for command in ('last', 'loads'):
                        f.write('\nFlight recorder '+command+':\n\n```text\n')
                        try:
                            output = fr_view.report(command)
                        except (OSError, ValueError) as e:
                            output = 'Flight recorder unavailable: %s\n' % e
                        f.write(output + '```\n')
                        self.event('flight_recorder', command=command, output=output)
            if rc:
                break
        return rc


def main(argv=None):
    p = parser()
    a = p.parse_args(argv)
    if not re.fullmatch(r'[A-Za-z0-9_-]+', a.task):
        p.error('--task must be a simple name')
    if not math.isfinite(a.minutes) or a.minutes <= 0:
        p.error('--minutes must be positive and finite')
    if any(arm not in ('off', 'on', 'none') for arm in a.arms.split(',')):
        p.error('--arms must be comma-separated off/on/none')
    if a.assume and not a.dry_run:
        p.error('--assume requires --dry-run')
    for setting in a.set + a.post_set:
        sym, eq, hx = setting.partition('=')
        try:
            if not eq or not sym or not bytes.fromhex(hx):
                raise ValueError()
        except ValueError:
            p.error('--set requires sym=hex with nonempty hex bytes')
    hw.OWNER, hw.TOKEN, hw.BUDGET = a.owner, None, 150
    if a.dry_run:
        hw.TS = 0.01
        hw.DRY = hw.sim_from(a.assume)
    return Runner(a).run()


if __name__ == '__main__':
    sys.exit(main())
