#!/usr/bin/env python3
"""phase_table.py [--agent DIR] [--job ID[,ID...]] [--ticket N] [--legacy ID[,ID...]] - #526 (#487 S1): where a console job's wall time goes.
Reads agent/step_wall.tsv (one row per step and per release, written by hw_cmds_job.py through StepLog below) and prints the phases ranked by wall time:
deploy, release, level load, screenshot, sleep, game work, other. --job / --ticket bound the rows; with none, every row is read.
--legacy ID[,ID...]: jobs from before step_wall.tsv, rebuilt from their slice of hw_log.jsonl (hw.job_log: send / result pairs, the job's own start and end; the gap
between the job's wall and the paired commands is `other`); a bounded list of ids is required, the 400 MB log is never scanned for all jobs.
step_wall.tsv columns (tab separated, no header): job, ticket, step, word, args digest, rc, wall s, start (UTC, ISO). Step numbers count from 1; the release row is step n+1,
a --restore row n+2. The same module writes <job>.progress.json (StepLog.progress): the running job's step i/n, command, ETA and used_s, which the bridge merges into status.json."""
import argparse, hashlib, json, os, sys, time, uuid
from datetime import datetime, timezone

PHASES = ('deploy', 'release', 'level load', 'screenshot', 'sleep', 'game work', 'other')
WORD_PHASE = {'ensure_build': 'deploy', 'set_good': 'deploy', 'restore': 'deploy', 'deploy': 'deploy', 'release': 'release',
              'to_game': 'level load', 'scene-load': 'level load', 'scene-prepare': 'level load', 'wait-map': 'level load', 'menu_ready': 'level load', 'menu_path': 'level load',
              'screenshot': 'screenshot', 'sleep': 'sleep',
              'peek': 'game work', 'menu_value': 'game work', 'poke': 'game work', 'buttons': 'game work', 'press': 'game work', 'health': 'game work', 'profile': 'game work', 'get': 'game work', 'put': 'game work'}
STEP_FILE = 'step_wall.tsv'
LEGACY_MAX = 10                  # #534: --legacy ids, each a full pass over the ~418 MB hw_log.jsonl


def phase_of(word):
    """the phase a command word belongs to (anything unlisted is `other`)"""
    return WORD_PHASE.get(word, 'other')


def args_digest(args):
    """8 hex characters of the command's arguments (the row names what ran, not its values: a poke hex or a path stays out of a log everyone reads)"""
    return hashlib.sha1('\x1f'.join(args).encode('utf-8', 'replace')).hexdigest()[:8]


def utc_iso(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime('%Y-%m-%dT%H:%M:%S')


def step_row(job, ticket, step, word, digest, rc, wall_s, start):
    """one step_wall.tsv line (no newline): job, ticket, step, word, args digest, rc, wall s (1 decimal), start (epoch s -> UTC ISO)"""
    return '\t'.join((str(job), '' if ticket is None else str(ticket), str(int(step)), word, digest, '' if rc is None else str(rc), '%.1f' % wall_s, utc_iso(start)))


def parse_row(line):
    """a step_wall.tsv line -> dict(job, ticket, step, word, rc, wall), or None for a short, headed or unreadable line"""
    p = line.rstrip('\r\n').split('\t')
    if len(p) < 8: return None
    try: return dict(job=p[0], ticket=p[1], step=int(p[2]), word=p[3], digest=p[4], rc=p[5], wall=float(p[6]), start=p[7])
    except ValueError: return None


def write_atomic(path, doc):
    """json document written beside the target and renamed over it: a reader sees the old file or the whole new one, never a half"""
    tmp = '%s.%s.tmp' % (path, uuid.uuid4().hex)
    with open(tmp, 'w', encoding='utf-8') as f: json.dump(doc, f)
    os.replace(tmp, path)


class StepLog:
    """the clock of one job: begin(i, c) / end(rc) around each step appends a step_wall.tsv row and rewrites <job>.progress.json.
    agent: the agent dir (hw.AG: where the job's other files live); price(c) -> seconds or raises (the fit price, for the ETA); word(c) -> the command word.
    clock / wall are injectable for tests. Never raises into the job: a row or progress that cannot be written is dropped (the console run matters more)."""
    def __init__(self, agent, job, ticket, cmds, price=None, word=lambda c: c[0], clock=time.monotonic, wall=time.time):
        self.agent, self.job, self.ticket, self.cmds, self.word, self.clock, self.wall = agent, job, ticket, cmds, word, clock, wall
        self.n = len(cmds); self.t_job = clock(); self.cur = None
        self.prices = []
        for c in cmds:
            try: self.prices.append(float(price(c)) if price else None)
            except Exception: self.prices.append(None)

    def eta(self, i):
        """s left after step i began: the current step's price less what it has run, plus the later steps' prices; None when any is unpriced"""
        rest = self.prices[i - 1:]
        if not rest or any(p is None for p in rest): return None
        ran = self.clock() - self.cur[2] if self.cur else 0.0
        return round(max(0.0, rest[0] - ran) + sum(rest[1:]), 1)

    def progress(self, phase, i, command, eta):
        doc = dict(job=self.job, phase=phase, step=i, n=self.n, command=command, eta_s=eta, used_s=round(self.clock() - self.t_job, 1), updated=utc_iso(self.wall()))
        try: write_atomic(os.path.join(self.agent, 'jobs', self.job + '.progress.json'), doc)
        except OSError: pass
        return doc

    def begin(self, i, c):
        """step i (1-based) of the plan starts"""
        self.cur = (i, c, self.clock(), self.wall())
        return self.progress('commands', i, ' '.join(c), self.eta(i))

    def end(self, rc):
        """the current step ended with rc; returns its wall in s. An extra row (release, restore) is begun with begin_extra"""
        i, c, t0, w0 = self.cur; self.cur = None
        wall = self.clock() - t0
        self.append(step_row(self.job, self.ticket, i, self.word(c), args_digest(c), rc, wall, w0))
        return wall

    def begin_extra(self, i, word, phase):
        """the release / restore that follows the plan: row `word` as step i"""
        self.cur = (i, [word], self.clock(), self.wall())
        return self.progress(phase, i, word, None)

    def append(self, line):
        try:
            with open(os.path.join(self.agent, STEP_FILE), 'a', encoding='utf-8', newline='\n') as f: f.write(line + '\n')
        except OSError: pass


def rows_from_tsv(path, jobs=None, ticket=None):
    """parsed step rows of step_wall.tsv; jobs: a set of ids, ticket: a number (both optional bounds)"""
    out = []
    try: f = open(path, encoding='utf-8', errors='replace')
    except OSError: return out
    with f:
        for line in f:
            r = parse_row(line)
            if not r or (jobs and r['job'] not in jobs) or (ticket is not None and r['ticket'] != str(ticket)): continue
            out.append(r)
    return out


def rows_from_log(jobs, log_path=None, hw=None):
    """rows for old jobs (no step_wall.tsv): hw.job_log's slice per id, each send paired with the next result of the same command (wall = their time apart), plus
    one `other` row of the job's wall not covered by a pair (sleeps, the lease release, link gaps). A job with no log slice gives no row."""
    if hw is None:
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
        import hw
    def ts(s): return datetime.strptime(s[:19], '%Y-%m-%dT%H:%M:%S').replace(tzinfo=timezone.utc).timestamp() + (float(s[19:-1]) if len(s) > 20 else 0.0)
    out = []
    for job in jobs:
        try: sl = hw.job_log(job, limit=200000, path=log_path)
        except Exception: continue
        if not sl.get('found') or not sl.get('start_utc'): continue
        pend = {}; covered = 0.0; n = 0
        for e in sl['lines']:
            if e.get('kind') == 'send': pend[e.get('cmd')] = e.get('utc')
            elif e.get('kind') in ('result', 'hw') and e.get('cmd') in pend and e.get('utc'):
                w = max(0.0, ts(e['utc']) - ts(pend.pop(e['cmd']))); covered += w; n += 1
                out.append(dict(job=job, ticket='', step=n, word=e['cmd'], digest='', rc='', wall=w, start=''))
        if sl.get('end_utc'):
            out.append(dict(job=job, ticket='', step=n + 1, word='other', digest='', rc='', wall=max(0.0, ts(sl['end_utc']) - ts(sl['start_utc']) - covered), start=''))
    return out


def phase_table(rows):
    """[(phase, wall s, share, steps)] ranked by wall, the empty phases dropped, and the total wall"""
    tot = {p: [0.0, 0] for p in PHASES}
    for r in rows:
        t = tot[phase_of(r['word'])]; t[0] += r['wall']; t[1] += 1
    all_s = sum(t[0] for t in tot.values())
    ranked = sorted(((p, t[0], (t[0] / all_s if all_s else 0.0), t[1]) for p, t in tot.items() if t[1]), key=lambda x: -x[1])
    return ranked, all_s


def render(rows, out=print):
    ranked, total = phase_table(rows)
    jobs = len({r['job'] for r in rows})
    out('%d jobs, %d steps, %.1f s of step wall' % (jobs, len(rows), total))
    out('%-12s %9s %6s %6s' % ('phase', 'wall s', 'share', 'steps'))
    for p, s, share, n in ranked: out('%-12s %9.1f %5.1f%% %6d' % (p, s, share * 100, n))
    return ranked, total


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--agent', help='the agent dir (default: hw.AG, HW_AGENT_DIR as everywhere)')
    ap.add_argument('--job', default='', help='comma list of job ids to count (step_wall.tsv)')
    ap.add_argument('--ticket', type=int, help='count the jobs of this ticket')
    ap.add_argument('--legacy', default='', help='comma list of older job ids, read from hw_log.jsonl (bounded: ids are required)')
    a = ap.parse_args(argv)
    agent = a.agent or os.environ.get('HW_AGENT_DIR') or os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))), 'agent')
    jobs = {x for x in a.job.split(',') if x}
    rows = rows_from_tsv(os.path.join(agent, STEP_FILE), jobs or None, a.ticket)
    legacy = [x for x in a.legacy.split(',') if x]
    if len(legacy) > LEGACY_MAX:
        print('phase_table: --legacy takes at most %d job ids (%d given): each id is a full pass over the hw_log.jsonl (~418 MB); run it again for the rest' % (LEGACY_MAX, len(legacy)), file=sys.stderr); return 2
    if legacy: rows += rows_from_log(legacy, os.path.join(agent, 'hw_log.jsonl'))
    if not rows: print('phase_table: no rows (%s, job / ticket bounds given: %s)' % (os.path.join(agent, STEP_FILE), bool(jobs or a.ticket is not None or legacy)), file=sys.stderr); return 1
    render(rows); return 0


if __name__ == '__main__': sys.exit(main())
