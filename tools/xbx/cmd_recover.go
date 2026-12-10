package main

import (
	"encoding/binary"
	"errors"
	"flag"
	"fmt"
	"time"
)

// #678 (#659 S9): the dev shell's crash hold. A dev build (TELEM) with the hold armed (ini dwhold=SECONDS, or poke dw_hold_s=u32:SECONDS) keeps a Tier A crash alive instead of
// rebooting at once: the crashed game thread spins in dw_hold (src/dw/dw_fire.c) while the xl receive DPC keeps answering, so peek / poke / status work against the frozen state.
// `recover status|dump|resume` read and write the struct dw_hold_w; the hold ends by itself at its deadline, so none of this ever needs a power reset.

// dw_hold_w, in the order of struct dw_hold_w in dw_fire.c.
const (
	holdOffCmd = 4
	holdSize   = 32
)

const (
	holdIdle    = 0
	holdHolding = 1
	holdResume  = 2
	holdDump    = 3
	holdTimeout = 4
	holdRefused = 5
)

var holdStates = []string{"idle (no hold this boot)", "HOLDING", "ended by resume", "ended by dump", "ended by the deadline", "refused (not Tier A)"}
var holdWhy = []string{"", "interrupts were off", "IRQL above PASSIVE", "a mod file call was in flight", "no relaunch available (autorecover / launch page / kexec)", "the quick-reboot streak is spent"}

// holdInfo is one read of dw_hold_w and dw_hold_s.
type holdInfo struct {
	St, Cmd, Lim, Left, N, EIP, Cause, Why uint32
	Armed                                  uint32 // dw_hold_s
	Addr                                   uint32 // address of dw_hold_w
}

func holdText(i uint32, list []string) string {
	if int(i) < len(list) {
		return list[i]
	}
	return fmt.Sprintf("state %d", i)
}

func (h holdInfo) text() string {
	s := fmt.Sprintf("hold: %s", holdText(h.St, holdStates))
	if h.St == holdHolding {
		s += fmt.Sprintf(", %d s of %d s left", h.Left, h.Lim)
	}
	s += fmt.Sprintf("\narmed for %d s (ini dwhold=, poke dw_hold_s=u32:N; 0 = off), holds entered %d", h.Armed, h.N)
	if h.St != holdIdle {
		s += fmt.Sprintf("\ncrash: cause %d, eip %#08x", h.Cause, h.EIP)
	}
	if h.St == holdRefused {
		s += fmt.Sprintf("\nrefused because: %s", holdText(h.Why, holdWhy))
	}
	return s + "\n"
}

func (h holdInfo) json() map[string]any {
	return map[string]any{"state": h.St, "state_text": holdText(h.St, holdStates), "holding": h.St == holdHolding, "armed_s": h.Armed, "limit_s": h.Lim, "left_s": h.Left,
		"holds": h.N, "eip": fmt.Sprintf("%#08x", h.EIP), "cause": h.Cause, "why": h.Why, "why_text": holdText(h.Why, holdWhy)}
}

// readHold peeks dw_hold_w (32 bytes) and dw_hold_s (4) in one call.
func (s *Session) readHold() (holdInfo, error) {
	t, err := s.Symbols()
	if err != nil {
		return holdInfo{}, err
	}
	look := tableLookup(t)
	w, err := look("dw_hold_w")
	if err != nil {
		return holdInfo{}, fmt.Errorf("%w (the build has no crash hold: it is a TELEM build feature)", err)
	}
	a, err := look("dw_hold_s")
	if err != nil {
		return holdInfo{}, err
	}
	res, err := s.X.Peek([]PeekReq{{Addr: w, Len: holdSize}, {Addr: a, Len: 4}}, s.Soon())
	if err != nil {
		return holdInfo{}, err
	}
	if len(res) != 2 || res[0].Status != 0 || res[1].Status != 0 || len(res[0].Data) != holdSize || len(res[1].Data) != 4 {
		return holdInfo{}, errors.New("dw_hold_w is unreadable on the console")
	}
	u := func(i int) uint32 { return binary.LittleEndian.Uint32(res[0].Data[i*4:]) }
	return holdInfo{St: u(0), Cmd: u(1), Lim: u(2), Left: u(3), N: u(4), EIP: u(5), Cause: u(6), Why: u(7), Armed: binary.LittleEndian.Uint32(res[1].Data), Addr: w}, nil
}

func init() {
	register(&Cmd{
		Name:    "recover status",
		Short:   "the crash hold: is the console holding a crashed game",
		Summary: "show the crash hold state (armed seconds, holding, time left, how the last hold ended)",
		Usage:   "xbx --ticket N recover status",
		Help: `
The dev shell's crash hold (#678). A dev build (TELEM, ptagent) with the hold armed keeps a Tier A crash (the exception filter: interrupts on, IRQL 0, no mod file call in flight, the relaunch
available) ALIVE instead of rebooting at once: the crashed game thread spins while the console's receive handler keeps answering, so 'xbx peek' reads the frozen game state (the other threads
keep running; the held thread does not move). Any other crash (a bugcheck, a hang, interrupts off) goes straight to the normal recovery.

Arm it with the ini key dwhold=SECONDS (at the TOP of the ini) or at run time: xbx poke dw_hold_s=u32:60. 0 = off, the default. At most 300. A playtest or release build has no hold.
The hold ALWAYS ends by itself: when the seconds are up the console recovers as it always does (hash, quiesce, quick reboot into our own xbe). It never needs a power reset.

Commands:
  recover status    state, seconds left, crash cause and eip
  recover dump      end the hold and ask for a COMPLETE crash dump at the next boot (early mode)
  recover resume    end the hold now: the console relaunches into our xbe, the command waits for the new boot's hello

While HOLDING, 'xbx status' and 'peek' still answer; the Present counter is frozen only if the crash is the game thread's (it is).

Exit codes: 0 ok; 1 failed; 2 refused (no seat, no symbols, nothing held); 3 console down.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			bind := fs.String("bind", "", "PC adapter address")
			return func(c *Ctx, _ []string) int {
				s, rc := c.Open(*bind)
				if s == nil {
					return rc
				}
				defer s.Close()
				h, err := s.readHold()
				if err != nil {
					return c.Fatal(s, err)
				}
				c.Detail = fmt.Sprintf("hold=%d left=%d tag=%s", h.St, h.Left, s.Hello.Tag)
				m := h.json()
				m["ok"], m["build_tag"] = true, s.Hello.Tag
				c.Emit(m, h.text())
				return ExitOK
			}
		},
	})
	register(endHoldCmd("recover resume", 1, "end the crash hold now; the console relaunches into our xbe",
		"Ends the hold at once (the command word 1 of dw_hold_w): the console hashes its pages, quiesces the disk and quick-reboots into our own xbe, the same way out as without a hold.\nWaits for the new boot's hello (--wait, default the deploy boot limit) and reports the new boot id."))
	register(endHoldCmd("recover dump", 2, "end the crash hold, then take a full crash dump next boot",
		"Like resume, and asks the next boot to run this crash's COMPLETE dump (early mode, 128 MB to D:\\crashes) whatever the ini dwdump= says. Slow: the relaunch waits for the dump."))
}

func endHoldCmd(name string, cmd uint32, short, help string) *Cmd {
	return &Cmd{
		Name:    name,
		Short:   short,
		Summary: short,
		Usage:   "xbx --ticket N " + name + " [--wait D]",
		Help: `
` + help + `

Refused (exit 2, nothing sent) when the console is not holding. A hold that ends by itself needs no command: it recovers at its deadline.

Exit codes: 0 the console relaunched; 1 no new boot in time; 2 refused (not holding); 3 console down.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			bind := fs.String("bind", "", "PC adapter address")
			wait := fs.Duration("wait", 0, "how long to wait for the new boot (0 = the deploy boot limit)")
			return func(c *Ctx, _ []string) int {
				s, rc := c.Open(*bind)
				if s == nil {
					return rc
				}
				defer s.Close()
				h, err := s.readHold()
				if err != nil {
					return c.Fatal(s, err)
				}
				if h.St != holdHolding {
					return c.Refuse("not-holding", "the console is not holding a crash ("+holdText(h.St, holdStates)+"); see: xbx recover status", map[string]any{"state": h.St})
				}
				limit := *wait
				if limit == 0 {
					if limit, err = s.Timings.Seconds("deploy_boot_s"); err != nil {
						return c.Fail(err.Error())
					}
				}
				pause, err := s.Timings.Millis("deploy_hello_ms")
				if err != nil {
					return c.Fail(err.Error())
				}
				old := s.Hello.Boot
				t0 := time.Now()
				var d [4]byte
				binary.LittleEndian.PutUint32(d[:], cmd)
				sts, err := s.X.Poke([]PokeReq{{Addr: h.Addr + holdOffCmd, Data: d[:]}}, s.Soon())
				if err != nil {
					return c.Fatal(s, err)
				}
				if len(sts) != 1 {
					return c.Fail(fmt.Sprintf("the poke of the command word got %d answers, want 1", len(sts)))
				}
				if sts[0] != 0 {
					return c.Fail("the command word was not accepted: " + pokeStatusText(sts[0]))
				}
				writeBootLast(0) // deliberate: the next command must not report the new boot id as a fresh crash
				end := t0.Add(limit)
				for time.Now().Before(end) {
					try := time.Now().Add(2 * time.Second)
					if try.After(end) {
						try = end
					}
					nh, _, err := s.X.Hello(try)
					if err == nil && nh.Boot != old {
						s.Hello = nh
						writeBootLast(nh.Boot)
						took := time.Since(t0).Round(100 * time.Millisecond)
						c.Detail = fmt.Sprintf("%s boot %08x -> %08x tag=%s", name, old, nh.Boot, nh.Tag)
						c.Emit(map[string]any{"ok": true, "boot_was": old, "boot_id": nh.Boot, "build_tag": nh.Tag, "took_s": took.Seconds(), "command": cmd},
							fmt.Sprintf("%s: the console relaunched (boot id %08x -> %08x, build %q) after %v\n", name, old, nh.Boot, nh.Tag, took))
						return ExitOK
					}
					if err != nil && !errors.Is(err, errTimeout) {
						return c.Fail(err.Error())
					}
					time.Sleep(pause)
				}
				return c.Fail(fmt.Sprintf("%s: the command was accepted but no new boot said hello within %v; the hold ends by itself at its deadline, then the console recovers", name, limit))
			}
		},
	}
}
