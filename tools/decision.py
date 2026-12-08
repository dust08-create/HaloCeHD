"""Prints the issue and comment lines that state one owner decision (#498), for reviewers.

  python tools/decision.py D-arch-160 [--repo dust08-create/HaloCeHD] [--json FILE]

Exact ID match (D-arch-16 never matches D-arch-160 or D-arch-16-b) over the body and every comment of every issue,
open and closed, read with `gh issue list --json` (or from a saved gh JSON file with --json: how the host test runs, no
network). One line per match: `#N <title> (body|comment <url>): <the line>`. Exit 0 with matches, 1 with none.
"""
import json, os, re, subprocess, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import deploy_safety as DS                                    # win_flags(): no console window on Windows (#151)

REPO = 'dust08-create/HaloCeHD'


def pattern(decision_id):
    return re.compile(r'(?<![A-Za-z0-9-])' + re.escape(decision_id) + r'(?![A-Za-z0-9]|-[A-Za-z0-9])')


def find(issues, decision_id):
    """Matches of `decision_id` in a list of gh issue dicts (number, title, url, body, comments[{body, url}])."""
    pat = pattern(decision_id)
    out = []
    for it in issues:
        parts = [('body', it.get('url', ''), it.get('body') or '')]
        parts += [('comment', c.get('url', ''), c.get('body') or '') for c in it.get('comments') or []]
        for kind, url, text in parts:
            for line in text.splitlines():
                if pat.search(line):
                    out.append('#%s %s (%s %s): %s' % (it.get('number'), it.get('title', ''), kind, url, line.strip()))
    return out


def fetch(repo):
    r = subprocess.run(['gh', 'issue', 'list', '-R', repo, '--state', 'all', '--limit', '2000',
                        '--json', 'number,title,url,body,comments'], capture_output=True, text=True, encoding='utf-8', creationflags=DS.win_flags())
    if r.returncode != 0:
        sys.exit('decision.py: gh failed: ' + r.stderr.strip())
    return json.loads(r.stdout)


def main(argv):
    ids = [a for a in argv if not a.startswith('--') and argv[argv.index(a) - 1] not in ('--repo', '--json')]
    if len(ids) != 1 or not re.fullmatch(r'D-[A-Za-z0-9]+(-[A-Za-z0-9]+)*', ids[0]):
        sys.exit(__doc__)
    repo = argv[argv.index('--repo') + 1] if '--repo' in argv else REPO
    if '--json' in argv:
        with open(argv[argv.index('--json') + 1], encoding='utf-8') as f:
            issues = json.load(f)
    else:
        issues = fetch(repo)
    lines = find(issues, ids[0])
    print('\n'.join(lines) if lines else 'decision.py: no issue or comment states %s' % ids[0])
    return 0 if lines else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
