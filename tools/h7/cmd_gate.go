package main

import (
	"cmp"
	"context"
	"flag"
	"fmt"
	"os"
)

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
The builds run first and finish before the other checks start. No check has a time limit; the whole run has one of 600 s,
and passing it is TOOL (exit 4). Each row of the report and the stamp has wall_s and cpu_s (CPU seconds of the process
trees the check started), and the gate appends one line per row to H7_STATE/gate.tsv (default %LOCALAPPDATA%/h7/state).
Example: h7 gate --base origin/main      h7 gate --merge`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			var o opts
			addCommon(fs, &o)
			bench := fs.Bool("bench", false, "print the CPU milliseconds of every check on HEAD, best of 3 (the bench row; no verdict, no stamp)")
			return func(c *Ctx, pos []string) int {
				if *bench {
					exe, _ := os.Executable()
					ms, err := benchOf(context.Background(), cmp.Or(o.dir, "."), exe)
					if err != nil {
						fmt.Fprintln(c.Err, "h7 gate --bench:", err)
						return ExitTool
					}
					fmt.Fprintf(c.Out, "bench cpu_ms=%d\n", ms)
					return ExitPass
				}
				return runVerdict(c, ModeGate, o, pos)
			}
		},
	})
}
