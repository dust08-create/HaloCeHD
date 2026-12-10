package main

import "flag"

func init() {
	register(&Cmd{
		Name:  "gate",
		Short: "merge verdict on committed HEAD; stamps builds/gate/<head>.json",
		Usage: "h7 gate [--base origin/main] [flags]",
		Help: `
Judges committed HEAD against --base (default origin/main): checks read the commits, never the working tree.
Refuses (exit 2) when a tracked file is modified, or the base does not resolve. Prints one verdict line, then
one line per failure with its fix. Writes the verdict to builds/gate/<head>.json (git-ignored): the merge step
wants a PASS stamp for the PR head.
Example: h7 gate --base origin/main`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			var o opts
			addCommon(fs, &o)
			return func(c *Ctx, pos []string) int { return runVerdict(c, ModeGate, o, pos) }
		},
	})
}
