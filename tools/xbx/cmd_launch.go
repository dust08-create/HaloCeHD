package main

import (
	"flag"
	"fmt"
)

func init() {
	register(&Cmd{
		Name:    "launch",
		Summary: "cold boot the console (dev.xbe) and wait for the new boot's hello",
		Usage:   "xbx --ticket N launch [--tag TAG] [--no-wait]",
		Help: `
Sends the reboot request (xl op reboot, mode 0: the game thread's SMC cold boot; the modchip then
boots dev.xbe, or good.xbe / rescue.xbe if the boot guard falls back) and waits for the hello of
the new boot (a new boot id), up to data/timings.tsv deploy_boot_s. It reports done only after the
relaunched console has said hello, and prints how long that took.
Needs the game thread to be alive: a hung game thread does not reboot (power cycle needed).
Nothing in xbx launches or reboots by itself; a seat release never does.

Arguments:
  --tag TAG    also demand that the new boot reports this build tag (exit 1 if it comes up as another build)
  --no-wait    return when the console accepted the request (what 'xbx reboot' does)

Example:
  xbx --ticket 630 launch
  xbx --ticket 630 launch --tag t630pta1

Exit codes: 0 the new boot said hello; 1 the console refused or came back as another build; 2 refused (no seat); 3 no reply (never said hello).`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			tag := fs.String("tag", "", "demand this build tag")
			nowait := fs.Bool("no-wait", false, "do not wait for the new boot")
			bind := fs.String("bind", "", "PC adapter address")
			return func(c *Ctx, _ []string) int {
				s, rc := c.Open(*bind)
				if s == nil {
					return rc
				}
				defer s.Close()
				if *nowait {
					if err := s.X.Reboot(s.Soon()); err != nil {
						return c.Fatal(s, err)
					}
					c.Emit(map[string]any{"ok": true, "waited": false}, "reboot requested; not waiting\n")
					return ExitOK
				}
				was := s.Hello.Tag
				r, err := s.Launch(*tag)
				if err != nil {
					return c.Fatal(s, err)
				}
				c.Detail = fmt.Sprintf("boot=%08x tag=%s %.1fs", r.Hello.Boot, r.Hello.Tag, r.Took.Seconds())
				c.Emit(map[string]any{"ok": true, "was": was, "build_tag": r.Hello.Tag, "boot_id": fmt.Sprintf("%08x", r.Hello.Boot), "seconds": r.Took.Seconds()},
					fmt.Sprintf("launched: the console said hello as build %q (boot id %08x) %.1f s after the request\n", r.Hello.Tag, r.Hello.Boot, r.Took.Seconds()))
				return ExitOK
			}
		},
	})
}
