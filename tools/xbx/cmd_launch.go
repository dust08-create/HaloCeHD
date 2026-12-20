package main

const coldRebootRemovedMsg = "cold reboot removed from xbx: ask the user to cold-reset the Xbox directly"

func init() {
	register(&Cmd{
		Name:  "launch",
		Short: "removed: cold reboot requires the user",
		Usage: "xbx launch",
		Help:  "UNAVAILABLE — " + coldRebootRemovedMsg + "\n\nExample:\n  xbx --ticket N run LOCAL.xbe   (warm relaunch of a scratch build)",
		Run: func(c *Ctx, _ []string) int {
			return c.Refuse("unavailable", coldRebootRemovedMsg)
		},
	})
}
