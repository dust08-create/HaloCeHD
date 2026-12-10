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
what they made: build, cave, release (identical to main or +N B), dev-cap, dpath, isa (objdump, P3 = MMX + SSE1), folders.
Example: h7 gate --base origin/main`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			var o opts
			addCommon(fs, &o)
			return func(c *Ctx, pos []string) int { return runVerdict(c, ModeGate, o, pos) }
		},
	})
}
