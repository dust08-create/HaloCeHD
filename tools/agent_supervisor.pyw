"""agent_supervisor.pyw - keeps xbox_agent.py and hw_bridge.py running (Windows: pythonw).
Started by start_agent.cmd, which also registers a per-user Task Scheduler task ("Halo720 Agent") that starts
this every minute and at logon - a second copy exits at once (lock) - so the agent is always up with nobody
at the keyboard.
  - runs `pythonw xbox_agent.py --quiet` (env HALO720_SUPERVISED=1), restarts it whenever it exits
    (the agent's `restart` command exits with code 3 after its .py changed: the new code is what starts);
  - agent\\stop.flag present -> stops the agent and itself (delete the flag to allow starting again);
  - agent\\restart.flag -> kill the agent (even a hung one) and start it again (Claude: after updating the .py);
  - watchdog (tools\\watchdog_rule.py, #453): agent\\status.json not rewritten for 45 s, or a command whose transfer loop reports progress
    with the counter unchanged for 180 s -> kill + restart (the log line names the command);
  - its own .pyw changed -> stops the agent and exits; the minute task starts the new code (agent\\task_heartbeat.txt
    is rewritten by every scheduled start that finds a supervisor running: proof the task is alive);
  - one supervisor only (agent\\supervisor.lock holds 'pid token' while alive; its mtime is a heartbeat every 15 s, stale after 180 s; only the owner removes it: tools\\sup_lock.py, #444); log: agent\\supervisor.log;
  - capture caps (task #60): mod\\telemetry and mod\\screenshots are pruned oldest-first to 90 % of their cap, at start-up, every
    10 min and after each job finishes (tools\\capture_cap.py, which documents the protected set); one line per prune in agent\\agent.log.
    The caps are the setting "capture_caps": {"telemetry_gb": 2, "screenshots_gb": 1} in agent\\settings.json (or bridge.json).
"""
import os, sys, time, subprocess, datetime, threading, json
MOD = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); AG = os.path.join(os.path.dirname(MOD), 'agent')
os.makedirs(AG, exist_ok=True)
def log(*a):
    with open(os.path.join(AG, 'supervisor.log'), 'a') as f: f.write('%s %s\n' % (datetime.datetime.now().isoformat(timespec='seconds'), ' '.join(map(str, a))))
LOCK = os.path.join(AG, 'supervisor.lock')
sys.path.insert(0, os.path.join(MOD, 'tools')); import sup_lock, watchdog_rule
TOKEN = sup_lock.new_token()
if not sup_lock.acquire(LOCK, TOKEN, log=log):                             # already supervised (the minute task)
    hb = os.path.join(AG, 'task_heartbeat.txt')
    open(hb, 'w').write(datetime.datetime.now().isoformat(timespec='seconds') + ' scheduled start: supervisor already running\n')
    sys.exit(0)
beat = sup_lock.Beat(LOCK, TOKEN, log=log); lost = False
py = sys.executable
if os.path.basename(py).lower() == 'python.exe' and os.path.exists(os.path.join(os.path.dirname(py), 'pythonw.exe')):
    py = os.path.join(os.path.dirname(py), 'pythonw.exe')
env = dict(os.environ, HALO720_SUPERVISED='1')
log('supervisor up, pid', os.getpid(), 'python', py)
fails = 0
ME = os.path.abspath(__file__); ME_T = os.path.getmtime(ME)
WR = os.path.join(MOD, 'tools', 'watchdog_rule.py')                      # imported once: an edit to it needs a new supervisor (#453)
try: WR_T = os.path.getmtime(WR)
except OSError: WR_T = None
def self_changed():
    try: return os.path.getmtime(ME) != ME_T or os.path.getmtime(WR) != WR_T
    except OSError: return False
bridge_stop = threading.Event()
def bridge_loop():
    failures = 0
    while not bridge_stop.is_set() and not os.path.exists(os.path.join(AG, 'stop.flag')) and not self_changed():
        t0 = time.time()
        child = None
        try:
            child = subprocess.Popen([py, os.path.join(MOD, 'tools', 'hw_bridge.py')], cwd=MOD, env=env, creationflags=0x08000000)
            log('bridge started, pid', child.pid)
            while child.poll() is None:
                if bridge_stop.wait(1) or os.path.exists(os.path.join(AG, 'stop.flag')) or self_changed(): break
            if child.poll() is None:
                # Let the bridge observe stop.flag / supervisor replacement and close its jobs.
                try: child.wait(timeout=10)
                except subprocess.TimeoutExpired: child.terminate()
                try: child.wait(timeout=5)
                except subprocess.TimeoutExpired: child.kill(); child.wait()
            log('bridge exited, code', child.returncode)
        except OSError as e: log('bridge start failed', e)
        failures = failures + 1 if time.time() - t0 < 10 else 0
        bridge_stop.wait(min(60, 2 * (1 + failures)))
bridge_thread = threading.Thread(target=bridge_loop, daemon=True)
bridge_thread.start()
def capture_cap_loop():
    """task #60: telemetry / screenshots size caps (tools/capture_cap.py; caps in agent\\settings.json or bridge.json "capture_caps").
    At start-up, every 10 minutes and after each job finishes. Any error is logged; this thread never stops the supervisor."""
    try:
        sys.path.insert(0, os.path.join(MOD, 'tools')); import capture_cap
        alog = capture_cap.agent_log_writer(AG); running = capture_cap.running_jobs(AG); last = 0.0
    except Exception as e:
        log('capture_cap unavailable:', repr(e)); return
    while not bridge_stop.is_set():
        try:
            now = capture_cap.running_jobs(AG); finished = bool(running - now); running = now
            if finished or time.time() - last >= 600:
                capture_cap.enforce(MOD, AG, alog); last = time.time()
        except Exception as e:
            log('capture_cap failed:', repr(e)); last = time.time()
        bridge_stop.wait(15)
cap_thread = threading.Thread(target=capture_cap_loop, daemon=True)
cap_thread.start()
while not os.path.exists(os.path.join(AG, 'stop.flag')) and not self_changed() and not lost:
    t0 = time.time()
    p = subprocess.Popen([py, os.path.join(MOD, 'tools', 'xbox_agent.py'), '--quiet'], cwd=MOD, env=env, creationflags=0x08000000)
    log('agent started, pid', p.pid); wd = watchdog_rule.Watch()
    while p.poll() is None:
        if os.path.exists(os.path.join(AG, 'stop.flag')) or self_changed(): p.terminate(); break
        rf = os.path.join(AG, 'restart.flag')
        if os.path.exists(rf):
            log('restart.flag'); p.kill()
            try: os.remove(rf)
            except OSError: pass
            break
        sf = os.path.join(AG, 'status.json')
        def mt(f):
            try: return os.path.getmtime(f)
            except OSError: return None
        age = watchdog_rule.beat_age(time.time(), mt(sf), mt(os.path.join(AG, 'heartbeat.txt')))      # #494: a held status.json must not look like a dead agent
        try:
            with open(sf) as f: busy = json.load(f).get('busy')
        except (OSError, ValueError, AttributeError): busy = None            # (a half-written or stale file: the age rule still applies)
        why = wd.decide(time.monotonic(), age, busy) if time.time() - t0 > 60 else None
        if why: log('watchdog: %s -> kill' % why); p.kill(); break
        if beat.tick() == 'lost': lost = True; p.terminate(); break      # our own child only: the new owner manages its agent
        time.sleep(1)
    rc = p.poll(); log('agent exited, code', rc)
    rc = p.wait(); fails = fails + 1 if time.time() - t0 < 10 and rc != 3 else 0
    time.sleep(min(60, 2 * (1 + fails)))                                      # back off if it keeps crashing at start
    if beat.tick() == 'lost': lost = True
bridge_stop.set(); bridge_thread.join(20); cap_thread.join(5)
log('supervisor exiting (%s)' % ('own code changed: the scheduled task restarts it' if self_changed() else 'lost lock' if lost else 'stop.flag'))
sup_lock.release(LOCK, TOKEN)                                             # only if the lock still names us
