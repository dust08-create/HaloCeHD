"""Merging main into a branch never conflicts on the generated code map files and never loses a description row (#217).

Each test builds a throwaway git repo that carries the repo's real .gitattributes, changes the same files on two
branches the way two tickets do (sizes.tsv digest and rows, a card line, new and edited descriptions.tsv rows),
merges, and reads the result. The control test proves the scenario conflicts without the attributes.
"""
import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SIZES = "docs/codemap/sizes.tsv"
CARD = "docs/codemap/cards/tooling.md"
DESCR = "docs/codemap/descriptions.tsv"


def find_sh():
    """a POSIX shell: `sh` on PATH where there is one; on Windows Git for Windows' bash.exe (never System32's WSL launcher)"""
    if os.name != 'nt':
        return shutil.which('sh') or 'sh'
    cands = [os.environ.get('H720_BASH')]
    git = shutil.which('git')
    if git:
        root = os.path.dirname(os.path.dirname(os.path.realpath(git)))
        cands += [os.path.join(root, 'bin', 'bash.exe'), os.path.join(os.path.dirname(root), 'bin', 'bash.exe')]
    cands += [os.path.join(os.environ.get(v, ''), 'Git', 'bin', 'bash.exe') for v in ('ProgramFiles', 'ProgramW6432')]
    bad = os.path.normcase(os.path.join(os.environ.get('SystemRoot', 'C:/Windows'), 'System32'))   # System32/bash.exe is the WSL launcher
    for c in cands:
        if c and os.path.isfile(c) and not os.path.normcase(os.path.realpath(c)).startswith(bad + os.sep):
            return c
    raise unittest.SkipTest('no Git for Windows bash found (set H720_BASH)')


BASE_SIZES = "build\tsymbol\tstart\tbytes\tfile\tmodule\nmeta\tsource_sha256\t\t\taaaa\t\nrelease\t@used\t\t100\t\t\nrelease\tfoo\t1\t10\ta.c\tm\n"
BASE_CARD = "# tooling\n\nbytes: 100\nrows: 3\n"
BASE_DESCR = "id\tkind\towner_text\tagent_text\n" + "".join(f"function:f{i}\tfunction\towner {i}\tagent {i}\n" for i in range(1, 7))


def git(cwd, *args):
    env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "init.defaultBranch=main", *args],
        cwd=cwd, env=env, capture_output=True, text=True,
    )


def write(repo, rel, text):
    path = os.path.join(repo, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", newline="\n") as f:
        f.write(text)


def read(repo, rel):
    with open(os.path.join(repo, rel), newline="") as f:
        return f.read()


class CodemapMerge(unittest.TestCase):
    def setUp(self):
        self.repo = tempfile.mkdtemp(prefix="cm217-")
        self.addCleanup(shutil.rmtree, self.repo, True)
        git(self.repo, "init", "-q")
        shutil.copy(os.path.join(ROOT, ".gitattributes"), self.repo)
        write(self.repo, SIZES, BASE_SIZES)
        write(self.repo, CARD, BASE_CARD)
        write(self.repo, DESCR, BASE_DESCR)
        self.commit("base")
        git(self.repo, "branch", "feature")

    def commit(self, msg):
        git(self.repo, "add", "-A")
        r = git(self.repo, "commit", "-q", "-m", msg)
        self.assertEqual(r.returncode, 0, r.stderr)

    def diverge(self):
        """main (ticket B) and feature (ticket A) both change sizes, the card and descriptions."""
        write(self.repo, SIZES, BASE_SIZES.replace("aaaa", "bbbb").replace("\t100\t", "\t140\t") + "release\tbar\t2\t20\tb.c\tm\n")
        write(self.repo, CARD, BASE_CARD.replace("bytes: 100", "bytes: 140").replace("rows: 3", "rows: 4"))
        write(self.repo, DESCR, BASE_DESCR.replace("owner 2", "owner 2 (B)") + "function:from_main\tfunction\tmain owner\tmain agent\n")
        self.commit("main change")
        git(self.repo, "checkout", "-q", "feature")
        write(self.repo, SIZES, BASE_SIZES.replace("aaaa", "cccc").replace("\t100\t", "\t120\t") + "release\tbaz\t3\t30\tc.c\tm\n")
        write(self.repo, CARD, BASE_CARD.replace("bytes: 100", "bytes: 120").replace("rows: 3", "rows: 5"))
        write(self.repo, DESCR, BASE_DESCR.replace("owner 5", "owner 5 (A)") + "function:from_branch\tfunction\tbranch owner\tbranch agent\n")
        self.commit("feature change")

    def test_generated_files_and_descriptions_merge_without_conflict(self):
        self.diverge()
        r = git(self.repo, "merge", "--no-edit", "main")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(git(self.repo, "ls-files", "--unmerged").stdout, "")
        for rel in (SIZES, CARD, DESCR):
            for marker in ("<<<<<<<", ">>>>>>>"):
                self.assertNotIn(marker, read(self.repo, rel), rel)

    def test_no_description_row_is_lost(self):
        self.diverge()
        self.assertEqual(git(self.repo, "merge", "--no-edit", "main").returncode, 0)
        lines = read(self.repo, DESCR).splitlines()
        ids = [ln.split("\t")[0] for ln in lines]
        self.assertEqual(len(ids), len(set(ids)), "duplicate id after a merge of different rows")
        self.assertIn("function:from_main\tfunction\tmain owner\tmain agent", lines)
        self.assertIn("function:from_branch\tfunction\tbranch owner\tbranch agent", lines)
        self.assertIn("function:f2\tfunction\towner 2 (B)\tagent 2", lines)
        self.assertIn("function:f5\tfunction\towner 5 (A)\tagent 5", lines)
        self.assertEqual(len(ids), 1 + 6 + 2)

    def test_same_row_edited_on_both_sides_keeps_both_texts(self):
        write(self.repo, DESCR, BASE_DESCR.replace("owner 3", "owner 3 (main)"))
        self.commit("main edits f3")
        git(self.repo, "checkout", "-q", "feature")
        write(self.repo, DESCR, BASE_DESCR.replace("owner 3", "owner 3 (branch)"))
        self.commit("feature edits f3")
        self.assertEqual(git(self.repo, "merge", "--no-edit", "main").returncode, 0)
        text = read(self.repo, DESCR)
        self.assertIn("owner 3 (main)", text)
        self.assertIn("owner 3 (branch)", text)

    def test_control_without_attributes_conflicts(self):
        os.remove(os.path.join(self.repo, ".gitattributes"))
        self.commit("drop attributes")
        git(self.repo, "branch", "-f", "feature", "main")
        self.diverge()
        r = git(self.repo, "merge", "--no-edit", "main")
        self.assertNotEqual(r.returncode, 0, "the scenario must conflict without merge=union, or the test proves nothing")
        self.assertIn("CONFLICT", r.stdout)

    def test_sorted_descriptions_merge_cleanly_without_union(self):
        """#552: with the rows sorted by id, two branches adding different ids merge with no merge=union (GitHub ignores it).

        git merge-tree with an empty --attr-source ignores .gitattributes, as GitHub's merge does. Rows added in
        append order collide at the end of the file; rows at their sorted place do not.
        """
        empty_tree = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
        probe = git(self.repo, "--attr-source=" + empty_tree, "merge-tree", "--write-tree", "HEAD", "HEAD")
        if probe.returncode != 0:
            self.skipTest("git without merge-tree --write-tree / --attr-source: " + probe.stderr.strip())

        def merge(a_rows, b_rows):
            git(self.repo, "checkout", "-q", "-B", "a", "main")
            write(self.repo, DESCR, a_rows)
            self.commit("a adds a row")
            git(self.repo, "checkout", "-q", "-B", "b", "main")
            write(self.repo, DESCR, b_rows)
            self.commit("b adds a row")
            return git(self.repo, "--attr-source=" + empty_tree, "merge-tree", "--write-tree", "--name-only", "--no-messages", "a", "b")

        lines = BASE_DESCR.splitlines(keepends=True)
        row_a, row_b = "function:f1a\tfunction\tA owner\tA agent\n", "function:f5a\tfunction\tB owner\tB agent\n"
        sorted_a = "".join(lines[:2]) + row_a + "".join(lines[2:])
        sorted_b = "".join(lines[:6]) + row_b + "".join(lines[6:])
        r = merge(sorted_a, sorted_b)
        self.assertEqual(r.returncode, 0, "sorted rows at different places must merge without union: " + r.stdout + r.stderr)
        merged = git(self.repo, "show", r.stdout.split()[0] + ":" + DESCR).stdout.splitlines()
        ids = [ln.split("\t")[0] for ln in merged]
        self.assertEqual(ids[1:], sorted(ids[1:]), "the merged file stays sorted")
        self.assertIn(row_a.strip(), merged)
        self.assertIn(row_b.strip(), merged)
        # control: both rows appended at the end (the old append order) conflict without union
        r = merge(BASE_DESCR + row_a, BASE_DESCR + row_b)
        self.assertEqual(r.returncode, 1, "appended rows must conflict without union, or the test proves nothing: " + r.stdout)
        self.assertIn(DESCR, r.stdout)

    def test_old_order_branch_merging_resorted_main_with_union_leaves_exact_duplicates_only(self):
        """#552 round 2: a branch still in the old append order merges main's re-sorted file with union (merge_main.sh).

        The union keeps both orders, so exact duplicate lines remain and nothing is lost; `codemap --fix-drift` drops
        the exact duplicates and sorts (rust test `fix_drift_sorts_and_drops_exact_duplicate_description_rows`).
        """
        old = "".join(f"function:f{i}\tfunction\towner {i}\tagent {i}\n" for i in (4, 2, 6, 1, 5, 3))
        head = "id\tkind\towner_text\tagent_text\n"
        write(self.repo, DESCR, head + old)
        self.commit("old append order")
        git(self.repo, "branch", "-f", "feature", "main")
        resorted = "".join(f"function:f{i}\tfunction\towner {i}\tagent {i}\n" for i in range(1, 7))
        write(self.repo, DESCR, head + resorted + "function:main_new\tfunction\tmain owner\tmain agent\n")
        self.commit("main re-sorts and adds a row")
        git(self.repo, "checkout", "-q", "feature")
        write(self.repo, DESCR, head + old + "function:branch_new\tfunction\tbranch owner\tbranch agent\n")
        self.commit("feature appends a row")
        self.assertEqual(git(self.repo, "merge", "--no-edit", "main").returncode, 0)
        lines = read(self.repo, DESCR).splitlines()[1:]
        ids = [ln.split("\t")[0] for ln in lines]
        # the union may leave both orders (it did on the real file); whatever it leaves is exact duplicate lines only
        self.assertEqual(len(set(lines)), len(set(ids)), "every duplicated id is an exact duplicate line")
        for i in range(1, 7):
            self.assertIn(f"function:f{i}\tfunction\towner {i}\tagent {i}", lines)
        self.assertIn("function:branch_new\tfunction\tbranch owner\tbranch agent", lines)
        self.assertIn("function:main_new\tfunction\tmain owner\tmain agent", lines)

    def test_every_generated_file_is_listed(self):
        """The attributes cover what `gate codemap --write` generates (reports, hooks, cards) and sizes.tsv."""
        with open(os.path.join(ROOT, ".gitattributes")) as f:
            attrs = f.read()
        for rel in ("sizes.tsv", "hooks.tsv", "cards/*.md", "SYMBOLS.tsv", "CALLS.tsv", "FILES.md", "MODULES.md",
                    "RESOURCES.md", "HELPERS.md", "PIPELINE.md", "descriptions.tsv"):
            self.assertIn(f"docs/codemap/{rel} merge=union", attrs)
        r = git(ROOT, "check-attr", "merge", "--", SIZES, CARD, DESCR)
        if r.returncode == 0:
            self.assertEqual(r.stdout.count("merge: union"), 3, r.stdout)


STUB = """#!/usr/bin/env bash
# stub gate: --fix-codemap exits 1 (citations moved) but rewrites sizes; --fix-drift rewrites the card and exits 1;
# --check passes once the card is rewritten (never, when STUB_NEVER_OK is set).
echo "$@" >> "$STUB_LOG"
case "$1" in
  --fix-codemap) echo "regenerated sizes" > docs/codemap/sizes.tsv; exit 1;;
  codemap)
    case "$2" in
      --fix-drift) echo "regenerated card" > docs/codemap/cards/tooling.md; exit 1;;
      --check) [ -z "${STUB_NEVER_OK:-}" ] && grep -q regenerated docs/codemap/cards/tooling.md && exit 0; exit 1;;
    esac;;
esac
exit 0
"""


class MergeMainScript(unittest.TestCase):
    """tools/merge_main.sh run for real against a real git repo; only the gate command is a stub."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="mm217-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = os.path.join(self.tmp, "repo")
        os.makedirs(os.path.join(self.repo, "tools"))
        git(self.repo, "init", "-q")
        shutil.copy(os.path.join(ROOT, ".gitattributes"), self.repo)
        shutil.copy(os.path.join(ROOT, "tools", "merge_main.sh"), os.path.join(self.repo, "tools"))
        write(self.repo, SIZES, BASE_SIZES)
        write(self.repo, CARD, BASE_CARD)
        write(self.repo, DESCR, BASE_DESCR)
        self.commit("base")
        git(self.repo, "branch", "feature")
        write(self.repo, SIZES, BASE_SIZES.replace("aaaa", "bbbb"))
        write(self.repo, CARD, BASE_CARD.replace("rows: 3", "rows: 4"))
        self.commit("main")
        git(self.repo, "checkout", "-q", "feature")
        write(self.repo, SIZES, BASE_SIZES.replace("aaaa", "cccc"))
        write(self.repo, CARD, BASE_CARD.replace("rows: 3", "rows: 5"))
        self.commit("feature")
        self.stub = os.path.join(self.tmp, "stubgate")
        with open(self.stub, "w", newline="\n") as f:
            f.write(STUB)
        os.chmod(self.stub, 0o755)
        self.log = os.path.join(self.tmp, "calls.log")

    def commit(self, msg):
        git(self.repo, "add", "-A")
        self.assertEqual(git(self.repo, "commit", "-q", "-m", msg).returncode, 0)

    def run_script(self, *args, never_ok=False):
        env = dict(os.environ, GATE_CMD=self.stub, STUB_LOG=self.log, GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_CONFIG_SYSTEM=os.devnull, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
                   GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
        if never_ok:
            env["STUB_NEVER_OK"] = "1"
        return subprocess.run([find_sh(), "tools/merge_main.sh", *args], cwd=self.repo, env=env, capture_output=True, text=True)

    def test_fix_steps_exiting_1_do_not_stop_the_script(self):
        r = self.run_script("main")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with open(self.log) as f:
            calls = f.read().split("\n")
        self.assertIn("--fix-codemap", calls)
        self.assertIn("codemap --fix-drift", calls)
        self.assertEqual(git(self.repo, "status", "--porcelain", "--untracked-files=no").stdout, "")
        self.assertEqual(read(self.repo, CARD), "regenerated card\n")
        self.assertIn("Regenerate code map after merging main", git(self.repo, "log", "-1", "--format=%s").stdout)
        self.assertNotIn("Claude", git(self.repo, "log", "-1", "--format=%B").stdout)

    def test_descriptions_are_sorted_before_fix_codemap_runs(self):
        """#552: `codemap --fix-drift` (sort + drop exact duplicate rows) runs before the five-build `--fix-codemap`,
        whose regeneration cannot read a descriptions.tsv with duplicate ids."""
        r = self.run_script("main")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with open(self.log) as f:
            calls = [c for c in f.read().split("\n") if c]
        self.assertIn("--fix-codemap", calls)
        self.assertIn("codemap --fix-drift", calls)
        self.assertLess(calls.index("codemap --fix-drift"), calls.index("--fix-codemap"), calls)
        self.assertEqual(calls[-1], "codemap --check", calls)

    def test_failing_final_check_exits_1_with_recovery_steps_and_staged_files(self):
        r = self.run_script("main", never_ok=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn("then: gate codemap --fix-drift", r.stderr)
        self.assertIn("docs/codemap/", git(self.repo, "diff", "--cached", "--name-only").stdout)

    def test_ref_starting_with_dash_is_refused(self):
        r = self.run_script("--abort")
        self.assertEqual(r.returncode, 2)
        self.assertIn("must not start with '-'", r.stderr)


if __name__ == "__main__":
    unittest.main()
