package main

import "flag"

// Commands whose whole implementation read or drove console code that #733 removed (the crash
// reports and dumps, the crash bundles, the crash hold). They stay in the command list so a caller
// gets the same refusal as for deploy and good (see removedCmds in registry.go), not "unknown command".
func init() {
	for _, s := range []struct{ name, what string }{
		{"crash ls", "list crash reports and the boot guard counters"},
		{"crash pull", "download the crash logs from the console, optionally decode"},
		{"crash decode", "decode crash reports and name the crash site"},
		{"crash mem", "read the game's memory out of a full crash dump"},
		{"crash bt", "the crashed game's call stack out of a full crash dump"},
		{"crash rings", "the trace rings at the crash out of a full crash dump"},
		{"bundle ls", "list the crash bundles on the console"},
		{"bundle pull", "copy a crash bundle to the PC and check it"},
		{"bundle replay", "replay a crash bundle to the crash frame (dev build)"},
		{"recover status", "the crash hold: is the console holding a crashed game"},
		{"recover resume", "end the crash hold now; the console relaunches into our xbe"},
		{"recover dump", "end the crash hold, then take a full crash dump next boot"},
	} {
		register(&Cmd{
			Name:    s.name,
			Short:   s.what,
			Summary: s.what,
			Usage:   "xbx --ticket N " + s.name,
			Help:    "Its console side and its code were removed in #733.",
			Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
				return func(c *Ctx, _ []string) int { return c.Refuse("unavailable", removedMsg, nil) }
			},
		})
	}
}
