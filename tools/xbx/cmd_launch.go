package main

const coldRebootRemovedMsg = "cold reboot removed from xbx: ask the user to cold-reset the Xbox directly"

func init() {
	for _, c := range [2][2]string{
		{"launch", "xbx --ticket N run LOCAL.xbe   (warm relaunch of a scratch build)"},
		{"reboot", "xbx --ticket N relaunch   (warm relaunch of the running build)"},
	} {
		regR(c[0], "removed: cold reboot requires the user", "xbx "+c[0], "UNAVAILABLE — "+coldRebootRemovedMsg+"\n\nExample:\n  "+c[1], func(ctx *Ctx, _ xss) int { return ctx.Refuse("unavailable", coldRebootRemovedMsg) })
	}
}
