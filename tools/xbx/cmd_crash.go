package main

import (
	"os"
	"strings"
)

// `xbx crash status` (#987 S1): peeks the recovery-shell cells by symbol (one batch), then the
// RB cell at rl_stk_adr if the carrier is ok, and decodes both. Read-only. No removed.go stub
// exists for it (the #733 stubs are crash ls/pull/decode/mem/bt/rings), so this is the wiring.

// crashSyms in decodeCrash word order; rl_stk_in is rbWords words, the rest one each.
var crashSyms = strings.Fields("rl_stk_in rl_stk_st rl_stk_adr rl_stk_room rl_shell_mode rl_shell_ticks kern_rb_settled rl_st rl_err")

func init() {
	register(&Cmd{
		Name:  "crash status",
		Short: "show the recovery block and recovery-shell state",
		Usage: "xbx --ticket N crash status",
		Help: `
Reads the #763 recovery block (H7RB) and recovery-shell cells by symbol and decodes them: carrier
state, the block read at kernel_init (previous boot's fail history), the live block in the STICKY
slack cell, shell armed/parked, settled, and the last rl request with its refusal reason.
Read-only peeks, answered in the receive handler; nothing is poked or relaunched. Needs a dev
build whose symbols carry rl_* / kern_rb_settled, resolved against the console's own tag.

Example: xbx --ticket 628 crash status [--json]
Exit codes: 0 read; 1 a cell or the live block unreadable; 2 refused (arguments, no seat, no
symbols); 3 console down.`,
		Run: func(c *Ctx, pos xss) int {
			if len(pos) > 0 {
				return c.Refuse("bad-args", "crash status takes no arguments (see: xbx crash status --help)")
			}
			if code, ok := c.RequireSeat(); !ok {
				return code
			}
			return c.withSession(func(s *Session) int {
				sym, rc := c.needSyms(s, crashSyms...)
				if rc != 0 {
					return rc
				}
				var addrs xus
				for i, name := range crashSyms {
					va, err := sym(name)
					if err != nil {
						return c.RefuseErr("no-symbols", err)
					}
					n := 1
					if i == 0 {
						n = rbWords
					}
					for j := range n {
						addrs = append(addrs, va+uint32(4*j))
					}
				}
				w, bad, err := s.X.peekU32s(addrs, s.Deadline)
				if err != nil {
					return c.Fatal(s, err)
				}
				if w == nil {
					return c.Fail(xsp("crash status: %s unreadable on the console", crashSyms[max(0, bad-rbWords+1)]))
				}
				var live *[rbWords]uint32
				code, liveErr := ExitOK, ""
				if w[4] == 4 && w[5] != 0 { // carrier ok: read the live block too
					d, ok, err := s.X.peek1(w[5], 4*rbWords, s.Deadline)
					if err != nil {
						return c.Fatal(s, err)
					}
					if !ok {
						code, liveErr = ExitFailed, xsp("live recovery block at 0x%08x unreadable on the console", w[5])
					} else {
						var l [rbWords]uint32
						for i := range l {
							l[i] = le32(d, 4*i)
						}
						live = &l
					}
				}
				rep := decodeCrash(w, live)
				c.Detail = xsp("shell_mode=%d boot_fails=%d settled=%t", w[7], rep.Boot.Fails, rep.Settled)
				out := M{"ok": code == ExitOK, "build_tag": s.Hello.Tag, "crash": rep}
				txt := rep.text()
				if liveErr != "" {
					out["live_rb_error"], txt = liveErr, txt+"now:     "+liveErr+"\n"
				}
				c.Emit(out, txt)
				return code
			})
		},
	})
	register(&Cmd{
		Name:  "crash dump",
		Short: "decode a saved H7CR crash record file (offline)",
		Usage: "xbx crash dump FILE",
		Help: `
Reads a 1024-byte H7CR crash record (#987) from a local file, validates magic, version, size and
CRC32, and prints it: trigger/vector, registers, telem slots, NV2A values, watchdog, crumbs and
valid stack words. Offline: no seat, no console. Symbolizing eip/stack needs the build's symbols
and is not done here. --json gives the same fields structured.

Example: xbx crash dump crash.bin [--json]
Exit codes: 0 decoded; 1 unreadable or invalid record; 2 refused (arguments).`,
		Run: func(c *Ctx, pos xss) int {
			if len(pos) != 1 {
				return c.Refuse("bad-args", "crash dump takes one FILE argument (see: xbx crash dump --help)")
			}
			b, err := os.ReadFile(pos[0])
			if err != nil {
				return c.Fail(xsp("crash dump: %v", err))
			}
			d, err := decodeCrashDump(b)
			if err != nil {
				return c.Fail(err.Error())
			}
			c.Detail = xsp("trigger=%d eip=0x%08x crumbs=%d", d.Trigger, d.Regs[8], len(d.Crumbs))
			c.Emit(M{"ok": true, "dump": d}, d.text())
			return ExitOK
		},
	})
}
