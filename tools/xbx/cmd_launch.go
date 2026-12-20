package main

import (
	"flag"
)

func init() {
	register(&Cmd{
		Name:  "launch",
		Short: "cold boot the console and wait for its hello",
		Usage: "xbx --ticket N launch [--file NAME] [--tag TAG] [--no-wait]",
		Help: `
Sends the reboot request (xl op reboot, mode 0: the game thread's SMC cold boot; the modchip then
boots dev.xbe, or good.xbe if the boot guard falls back; then the dashboard: rescue.xbe is W2, not built) and waits for the hello of
the new boot (a new boot id), up to data/timings.tsv deploy_boot_s. It reports done only after the
relaunched console has said hello, and prints how long that took.
With --file NAME the console's launch op boots D:NAME instead (test.xbe, dev.xbe or good.xbe).
60 s RULE: if the console says nothing for 60 s after a launch or reboot it is locked (a build that
dies early, before the boot guard can act, is not recovered by itself: the drills of 12-08 left the
console silent until a power cycle) and needs a power cycle; dev.xbe boots again after it.
A launch or reboot is refused while a put or get holds the console's job slot (one job at a time).
Needs the game thread to be alive: a hung game thread does not reboot (power cycle needed).
"Console down" is ambiguous here: exit 3 after the request means the console went down and did not
come back in time (a crash loop, a slow boot, a lost link: check the screen, then try xbx status);
exit 3 before any reply means the request itself was never answered, and the console may not have
rebooted.
Nothing in xbx launches or reboots by itself; a seat release never does.

Arguments:
  --tag TAG    also demand that the new boot reports this build tag (exit 1 if it comes up as another build)
  --file NAME  boot this file with the launch op (needs a build with it)
  --no-wait    return when the console accepted the request (what 'xbx reboot' does)

Example:
  xbx --ticket 630 launch
  xbx --ticket 630 launch --tag t630pta1

Exit codes: 0 the new boot said hello; 1 the console refused or came back as another build; 2 refused (no seat); 3 no reply (never said hello).`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			tag := fs.String("tag", "", "demand this build tag")
			file := fs.String("file", "", "boot this file with the launch op")
			nowait := fs.Bool("no-wait", false, "do not wait for the new boot")
			return func(c *Ctx, pos []string) int {
				if len(pos) > 0 {
					return c.Refuse("usage", "launch takes no file argument (it cold-boots the console); use 'xbx run LOCAL.xbe' to upload and launch a build")
				}
				if *file != "" {
					return c.Refuse("unavailable", "--file: "+removedMsg)
				}
				return c.withSession(func(s *Session) int {
					if *nowait {
						if err := s.requireSlotFree(); err != nil {
							return c.FailErr(err)
						}
						if err := s.X.Reboot(s.Soon()); err != nil {
							return c.Fatal(s, err)
						}
						c.Emit(M{"ok": true, "waited": false}, "reboot requested; not waiting\n")
						return ExitOK
					}
					was := s.Hello.Tag
					r, err := s.Launch(*tag, *file)
					if err != nil {
						return c.Fatal(s, err)
					}
					c.Detail = xsp("boot=%08x tag=%s %.1fs", r.Hello.Boot, r.Hello.Tag, r.Took.Seconds())
					c.Emit(M{"ok": true, "was": was, "build_tag": r.Hello.Tag, "boot_id": xsp("%08x", r.Hello.Boot), "seconds": r.Took.Seconds()},
						xsp("launched: the console said hello as build %q (boot id %08x) %.1f s after the request\n", r.Hello.Tag, r.Hello.Boot, r.Took.Seconds()))
					return ExitOK
				})
			}
		},
	})
}
