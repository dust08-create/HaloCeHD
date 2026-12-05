"""pf_ids.py - the quantity ids of src/pf_q.h for one build (the emulator tests index pf_cyc / pf_cnt / pf_us by them; #339).
Ids are dense per flavour: the rows at or below the build's tier (REL 0, PLAY 1, DEV 2, STUDY 3), counted from 1 in list order."""
import os, re
_Q = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'src', 'pf_q.h')


def level(S):
    """the tier of a build from its symbols (S: the map's symbol table)"""
    return 3 if 'tt_tab' in S else 2 if 'tl_ipout' in S else 1 if 'dev_boot' in S else 0


def qid(S, name):
    ids, n, lvl = {}, 0, level(S)
    for m in re.finditer(r'^\s*X\((\w+),\s*(\w+),', open(_Q).read(), re.M):
        if {'REL': 0, 'PLAY': 1, 'DEV': 2, 'STUDY': 3}[m.group(2)] <= lvl:
            n += 1
            ids[m.group(1)] = n
    return ids[name]
