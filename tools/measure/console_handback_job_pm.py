"""console_handback_job_pm.py - PM tool (11-21): after a job aborted with "console down" although the console was
alive (the PC agent had stalled), its release skipped the hand-back ("vpad skipped: agent status.json is stale").
This job takes the pm lease, turns the virtual pads off, and releases (the normal release: vpad / deathless
hand-back). Runs as a hw-bridge job (agent/jobs/NAME.json), never by hand. Prints no token. Changes nothing else:
the game stays where it is (paused scene)."""
import os, sys

MOD = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(MOD, 'tools'))
import hw


def main():
    tok = hw.acquire('pm', task='console hand-back', ttl=300)
    t = tok['token'] if isinstance(tok, dict) else hw.TOKEN
    os.environ['HW_OWNER'], os.environ['HW_TOKEN'] = 'pm', t
    hw.OWNER, hw.TOKEN = 'pm', t
    rc = 0
    try:
        try: print('pads before', hw.pads(), flush=True)
        except Exception as e: print('pads before failed', e, flush=True)
        try: print('vpad_off', hw.vpad_off(), flush=True)
        except Exception as e: print('vpad_off failed', e, flush=True); rc = 1
        try: print('pads after', hw.pads(), flush=True)
        except Exception as e: print('pads after failed', e, flush=True); rc = 1
    finally:
        try: print('release', hw.release('pm', t), flush=True)
        except Exception as e: print('release failed', e, flush=True); rc = 1
    return rc


if __name__ == '__main__':
    sys.exit(main())
