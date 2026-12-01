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


if __name__ == "__main__":
    unittest.main()
