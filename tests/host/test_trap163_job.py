#!/usr/bin/env python3
"""#167: the gate runs only tests/host/test_*.py (gate main.rs host_jobs), never the 330 s tests/test_hw.py, so #161 (#151) broke
Trap163Job unseen. This module hands the gate that one class (3 tests, a few seconds): trap163_job.py against a fake hw.py,
asserting every spawn passes creationflags=hw.DS.win_flags()."""
import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.argv = [a for a in sys.argv if a != '--quick']
from test_hw import Trap163Job

if __name__ == '__main__':
    unittest.main()
