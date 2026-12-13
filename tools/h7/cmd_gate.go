package main

import "flag"

func init() {
	register(&Cmd{
		Name:  "gate",
		Short: "merge verdict on committed HEAD; stamps builds/gate/<head>.json",
		Usage: "h7 gate [--base origin/main] [flags]",
		Help: `
Judges committed HEAD against --base (default origin/main): checks read the commits, never the working tree.
Refuses (exit 2) when a tracked file is modified, the base does not resolve, or --base is not origin/main
(--allow-base lifts that; the stamp records base, base_sha and merge_base). Prints one verdict line, then
one line per failure with its fix. Writes the verdict to builds/gate/<head>.json (git-ignored): the merge step
wants a PASS stamp for the PR head.
A src/ change also builds the head in its three flavours (cached) and the release of the merge base (cached), and judges
what they made: build, cave, release (identical to main, or the asm and C module deltas), dev-cap, dpath, isa (objdump over
every asm instruction and the C module, P3 = MMX + SSE1), folders. The compilers and objdump are found by walking up to a
toolchain/bin from the current directory or h7.exe; a checkout outside the project folder (outside wt/) needs
H720_TOOLCHAIN=<directory with i686-elf-gcc.exe> (and nasm on PATH).
--merge judges the MERGE of HEAD into the base, which is what a merge lands: it makes the merge in a temporary worktree
(builds/merge/<head>-<pid>-<n>), runs every check there, removes it, and stamps the PR head with merge=true, merged=<the merge
commit>, base_sha (origin/main as judged) and merge_base (git merge-base origin/main HEAD). A conflict is a FAIL on
check "merge" naming the files. A stamp without merge=true judged the branch alone and does not allow a merge.
A merge worktree has no base/: the stock xbe is found by H7_BASE_XBE or in the project folder (see h7 help build).
The contract of the merge step (pm_merge): run h7 gate --merge on the PR head; accept builds/gate/<head>.json only when
verdict=PASS, base=origin/main, merge=true, head=<the PR head>, base_sha=<origin/main now> and merge_base=<git merge-base
origin/main head>; when origin/main moved, run it again.
--merge --self (#818) judges with the h7 built from the merge result: it builds tools/h7 from the merge worktree into a temporary directory
and runs it as gate --merge on this repository (its stamp replaces the installed h7's). The merge step runs both and needs a PASS
from each when the PR touches tools/h7. Under --merge the gotest check runs go test ./tools/... when any Go file changed.
Example: h7 gate --base origin/main      h7 gate --merge`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			var o opts
			addCommon(fs, &o)
			return func(c *Ctx, pos []string) int { return runVerdict(c, ModeGate, o, pos) }
		},
	})
}
