package main

import "os"

// `xbx crash status` (#987 S1): peeks the recovery-shell cells by symbol (one batch), then the
// RB cell at rl_stk_adr if the carrier is ok, and decodes both. Read-only. No removed.go stub
// exists for it (the #733 stubs are crash ls/pull/decode/mem/bt/rings), so this is the wiring.

// crashSyms in decodeCrash word order; rl_stk_in is rbWords words, the rest one each.
var crashSyms = xsplit("rl_stk_in|rl_stk_st|rl_stk_adr|rl_stk_room|rl_shell_mode|rl_shell_ticks|kern_rb_settled|rl_st|rl_err", "|")

// liveSyms / liveRegs (#987): one batched Peek snapshot for `xbx crash status --live`.
var liveSyms = xsplit("ks_id|ks_idw|ks_stats|ts_state|uibake_state|svs_state|telem_presents|g_h7_crash_record", "|")
var liveRegs = []struct {
	n string
	a uint32
}{
	{"PFIFO_DMA_PUT", 0xFD003240},
	{"PFIFO_DMA_GET", 0xFD003244},
	{"PFIFO_INTR", 0xFD002100},
	{"PGRAPH_STATUS", 0xFD400700},
	{"PGRAPH_INTR", 0xFD400100},
}

func crashStatusRun(c *Ctx, pos xss) int { return crashStatus(c, pos, false) }

func crashStatus(c *Ctx, pos xss, live bool) int {
	if len(pos) > 0 {
		return c.Refuse("bad-args", "crash status takes no arguments (see: xbx crash status --help)")
	}
	if code, ok := c.RequireSeat(); !ok {
		return code
	}
	if live {
		return crashLive(c)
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
			for range n {
				addrs = append(addrs, va)
				va += 4
			}
		}
		w, bad, err := s.X.peekU32s(addrs, s.Deadline)
		if err != nil {
			return c.Fatal(s, err)
		}
		if w == nil {
			return c.Fail(xsp("crash status: %s unreadable on the console", crashSyms[max(0, bad-rbWords+1)]))
		}
		var liveRB *[rbWords]uint32
		code, liveErr := ExitOK, ""
		if w[4] == 4 && w[5] != 0 { // carrier ok: read the live block too
			d, ok, err := s.X.peek1(w[5], 4*rbWords, s.Deadline)
			if err != nil {
				return c.Fatal(s, err)
			}
			if !ok {
				code = ExitFailed
				liveErr = xsp("live recovery block at 0x%08x unreadable on the console", w[5])
			} else {
				var l [rbWords]uint32
				for i := range l {
					l[i] = le32(d, 4*i)
				}
				liveRB = &l
			}
		}
		rep := decodeCrash(w, liveRB)
		c.Detail = xsp("shell_mode=%d boot_fails=%d settled=%t", w[7], rep.Boot.Fails, rep.Settled)
		out := M{"ok": code == ExitOK, "build_tag": s.Hello.Tag, "crash": rep}
		txt := rep.text()
		if liveErr != "" {
			out["live_rb_error"] = liveErr
			txt += "now:     " + liveErr + "\n"
		}
		c.Emit(out, txt)
		return code
	})
}

func crashLive(c *Ctx) int {
	return c.withSession(func(s *Session) int {
		var sym func(string) (uint32, error)
		if t, err := s.Symbols(); err == nil {
			sym = tableLookup(t)
		}
		var reqs xpr
		var names xss
		var missing xss
		for _, n := range liveSyms {
			if sym == nil {
				missing = append(missing, n)
				continue
			}
			va, err := sym(n)
			if err != nil {
				missing = append(missing, n)
				continue
			}
			reqs = append(reqs, PeekReq{Addr: va, Len: 4})
			names = append(names, n)
		}
		for _, rg := range liveRegs {
			reqs = append(reqs, PeekReq{Addr: rg.a, Len: 4})
			names = append(names, rg.n)
		}
		res, err := s.X.Peek(reqs, s.Deadline)
		if err != nil {
			return c.Fatal(s, err)
		}
		code, txt := ExitOK, ""
		var rows []M
		for i, r := range res {
			m := M{"name": names[i], "addr": xsp("0x%08x", r.Addr)}
			if r.Status != 0 || len(r.Data) < 4 {
				code = ExitFailed
				m["error"] = "unreadable"
				txt += xsp("%-18s 0x%08x  unreadable\n", names[i], r.Addr)
			} else {
				v := le32(r.Data, 0)
				m["value"] = v
				txt += xsp("%-18s 0x%08x  0x%08x\n", names[i], r.Addr, v)
			}
			rows = append(rows, m)
		}
		for _, n := range missing {
			rows = append(rows, M{"name": n, "error": "no-sym"})
			txt += xsp("%-18s -           no-sym\n", n)
		}
		c.Detail = xsp("live=%d missing=%d tag=%s", len(res), len(missing), s.Hello.Tag)
		c.Emit(M{"ok": code == ExitOK, "build_tag": s.Hello.Tag, "live": rows}, txt)
		return code
	})
}

func init() {
	register(&Cmd{
		Name:  "crash status",
		Short: "show the recovery block and recovery-shell state",
		Usage: "xbx --ticket N crash status [--live]",
		Help: `
Decodes H7RB recovery block & shell state, or takes a batched --live health snapshot (dev globals + NV2A regs).
Example: xbx --ticket 628 crash status --live --json
Exit codes: 0 ok; 1 unreadable; 2 refused; 3 console down.`,
		Run: crashStatusRun,
		Setup: func(fs xfs) xrun {
			live := fs.Bool("live", false, "one batched Peek() health snapshot of dev globals and NV2A PFIFO/PGRAPH")
			return func(c *Ctx, pos xss) int { return crashStatus(c, pos, *live) }
		},
	})
	register(&Cmd{
		Name:  "crash dump",
		Short: "decode a saved H7CR crash record file (offline)",
		Usage: "xbx crash dump FILE",
		Help: `
Validates and prints a saved 1024-byte H7CR crash record locally (offline).
Example: xbx crash dump crash.bin --json
Exit codes: 0 decoded; 1 invalid/unreadable; 2 refused.`,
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
