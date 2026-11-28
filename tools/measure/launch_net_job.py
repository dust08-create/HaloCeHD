#!/usr/bin/env python3
"""launch_net_job.py [NAME] - relaunch D:\\NAME via the console's kexec ('X': LaunchDataPage = "<dir of the running xbe>;NAME").
A kernel launch maps D: to that dir, so this also fixes D: after a direct boot (owner 11-14). Lease owner pm."""
import os, sys, json
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import hw
tok = hw.acquire('pm', task='launch', ttl=300); hw.OWNER, hw.TOKEN = 'pm', tok['token'] if isinstance(tok, dict) else hw.TOKEN
try: print(json.dumps(hw.agent('launch_net', 30, name=sys.argv[1] if len(sys.argv) > 1 else 'dev.xbe')))
finally: print('release', hw.release('pm', hw.TOKEN))
