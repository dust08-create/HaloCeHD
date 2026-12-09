package main

import (
	"errors"
	"flag"
	"fmt"
)

func init() {
	register(&Cmd{
		Name:    "reboot",
		Short:   "ask the console for a cold boot",
		Summary: "ask the console for a cold boot (mode 0: the game thread's SMC request; the only mode the console takes)",
		Usage:   "xbx --ticket N reboot",
		Help: `
Sends the reboot request ("BOOT", mode 0). The console's game thread performs the SMC cold boot;
the 0xCF9 reset from the receive handler (mode 1) locked the console on hardware (12-08) and the
console refuses it, so xbx has no way to ask for it. Needs the game thread to be alive: a hung
game thread does not reboot (the console then needs a power cycle).

60 s RULE: if the console says nothing for 60 s after a reboot or launch it is locked (a build that
dies early, before the boot guard can act, is not recovered by itself: the drills of 12-08 left the
console silent) and needs a power cycle; dev.xbe boots again after it. A reboot is refused while a
put or get holds the console's job slot (one job at a time).
The console replies before it goes down; the command exits 0 on that reply. It does not wait for
the boot (8-15 s): follow it with 'xbx wait' on a fresh hello, or 'xbx link hello' once it is up
(a new boot has a new boot id). Nothing in xbx reboots by itself, and a seat release never does.
"Console down" (exit 3) is ambiguous: it means no reply to the request, which can be a console that
never heard it (it did not reboot) or one that rebooted before its reply got out. Check with
'xbx link hello': a new boot id says it did reboot.

Example:
  xbx --ticket 628 reboot

Exit codes: 0 the console accepted the request; 1 it refused or the reply was malformed; 2 refused (no seat); 3 no reply.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			bind := fs.String("bind", "", "PC adapter address")
			return func(c *Ctx, _ []string) int {
				s, rc := c.Open(*bind)
				if s == nil {
					return rc
				}
				defer s.Close()
				old := s.Hello.Boot
				if err := s.requireSlotFree(); err != nil {
					return c.Fail(err.Error())
				}
				if err := s.X.Reboot(s.Deadline); err != nil {
					var xe *xlError
					if errors.As(err, &xe) {
						return c.Fail(err.Error())
					}
					return c.Fatal(s, err)
				}
				writeBootLast(0) // a deliberate reboot: the next command must not report the new boot id as a crash (launch does the same)
				c.Detail = fmt.Sprintf("boot_id=%08x tag=%s", old, s.Hello.Tag)
				c.Emit(map[string]any{"ok": true, "boot_id": old, "build_tag": s.Hello.Tag}, fmt.Sprintf("reboot requested; the console (build %q, boot id %08x) answered and will cold boot\n", s.Hello.Tag, old))
				return ExitOK
			}
		},
	})
}
