package main

import "strings"

// Commands whose whole implementation read or drove console code that #733 removed (deploy and good with
// the boot guard, the crash reports and dumps, the crash bundles, the crash hold). Their code is gone (#803);
// they stay in the command list so a caller gets the refusal (see removedCmds below), not "unknown command".
// removedStubs is name|what per line: what the command did, for its Short.
const removedStubs = `deploy|trial-boot a build, hold it healthy, promote it to dev.xbe
good show|show the boot files and which builds they are
good set|make a build the good.xbe fallback
crash ls|list crash reports and the boot guard counters
crash pull|download the crash logs from the console, optionally decode
crash decode|decode crash reports and name the crash site
crash mem|read the game's memory out of a full crash dump
crash bt|the crashed game's call stack out of a full crash dump
crash rings|the trace rings at the crash out of a full crash dump
bundle ls|list the crash bundles on the console
bundle pull|copy a crash bundle to the PC and check it
bundle replay|replay a crash bundle to the crash frame (dev build)
recover status|the crash hold: is the console holding a crashed game
recover resume|end the crash hold now; the console relaunches into our xbe
recover dump|end the crash hold, then take a full crash dump next boot`

// removedCmds is the stub name set register() marks Removed, filled from the table above so
// the names live in one place. Only the stubs below are in it, and each is added just before
// it registers, so init order against other command files does not matter.
var removedCmds = map[string]bool{}

func init() {
	for _, line := range strings.Split(removedStubs, "\n") {
		name, what, _ := strings.Cut(line, "|")
		removedCmds[name] = true
		register(&Cmd{
			Name:  name,
			Short: what,
			Usage: "xbx --ticket N " + name,
			Help:  "Its console side and its code were removed in #733.",
			Run:   func(c *Ctx, _ []string) int { return c.Refuse("unavailable", removedMsg) },
		})
	}
}
