package main

const coldRebootRemovedMsg = "cold reboot removed from xbx: ask the user to cold-reset the Xbox directly"

func init() {
	for _, c := range [2][2]string{
		{"launch", "xbx --ticket N run LOCAL.xbe   (warm relaunch of a scratch build)"},
		{"reboot", "xbx --ticket N relaunch   (warm relaunch of the running build)"},
	} {
		register(&Cmd{
			Name: c[0], Short: "removed: cold reboot requires the user", Usage: "xbx " + c[0],
			Help: "UNAVAILABLE — " + coldRebootRemovedMsg + "\n\nExample:\n  " + c[1],
			Run:  func(ctx *Ctx, _ []string) int { return ctx.Refuse("unavailable", coldRebootRemovedMsg) },
		})
	}
}
