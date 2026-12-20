package main

func init() {
	register(&Cmd{
		Name:  "reboot",
		Short: "removed: cold reboot requires the user",
		Usage: "xbx reboot",
		Help:  "UNAVAILABLE — " + coldRebootRemovedMsg + "\n\nExample:\n  xbx --ticket N relaunch   (warm relaunch of the running build)",
		Run: func(c *Ctx, _ []string) int {
			return c.Refuse("unavailable", coldRebootRemovedMsg)
		},
	})
}
