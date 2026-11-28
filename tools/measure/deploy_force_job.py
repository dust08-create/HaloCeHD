#!/usr/bin/env python3
"""deploy_force_job.py TAG - deploy_net builds/TAG.xbe even when the console already runs TAG (e.g. it runs as good.xbe after a
boot-guard fallback and dev.xbe must become TAG again). Same agent path as ensure_build (test.xbe -> promote -> old dev.xbe kept)."""
import os, sys
MOD = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(MOD, 'tools'))
import hw
tag = sys.argv[1]
tok = hw.acquire('pm', task='deploy_force', ttl=1800); hw.OWNER, hw.TOKEN = 'pm', tok['token'] if isinstance(tok, dict) else hw.TOKEN
try: print(hw.agent('deploy_net', hw.DEPLOY_WAIT, resumable=True, xbe='mod/builds/%s.xbe' % tag), flush=True)
finally: print('release', hw.release('pm', hw.TOKEN), flush=True)
