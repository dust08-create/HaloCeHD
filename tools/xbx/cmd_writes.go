package main

import (
	"encoding/binary"
	"flag"
	"fmt"
	"io"
	"os"
	"os/signal"
	"strings"
	"sync"
	"syscall"
)

// Seams of --for, so the tests can drive the panic and signal paths without killing the test process.
var (
	forRun     = func(args []string, out, errw io.Writer) int { return realMain(args, out, errw) }
	forExit    = os.Exit
	forSignals = func() (chan os.Signal, func()) {
		ch := make(chan os.Signal, 1)
		signal.Notify(ch, os.Interrupt, syscall.SIGTERM)
		return ch, func() { signal.Stop(ch) }
	}
)

// splitQuoted splits a command line on spaces, keeping "double" or 'single' quoted parts together (no escapes: a
// backslash is a path separator here).
func splitQuoted(s string) ([]string, error) {
	var out []string
	var cur strings.Builder
	var q rune
	has := false
	for _, r := range s {
		switch {
		case q != 0:
			if r == q {
				q = 0
			} else {
				cur.WriteRune(r)
			}
		case r == '"' || r == '\'':
			q, has = r, true
		case r == ' ' || r == '\t':
			if has || cur.Len() > 0 {
				out = append(out, cur.String())
				cur.Reset()
				has = false
			}
		default:
			cur.WriteRune(r)
		}
	}
	if q != 0 {
		return nil, fmt.Errorf("unclosed %c quote in %q", q, s)
	}
	if has || cur.Len() > 0 {
		out = append(out, cur.String())
	}
	return out, nil
}

// The kernel's disk stats block (OXOS H720_DISK_STATS, #825): ks_stats holds its address; the block starts
// with the magic "H7B1" and its own size; WritesOn is the byte at +0x158 (frozen offset).
const (
	statsMagic    = 0x31423748
	writesOnOff   = 0x158
	statsMinSize  = 0x161 // the frozen part of the block ends with the UdmaMode byte at 0x160
	writesHintMsg = "our kernel starts at write level 2 when the host proof passes (D-arch-336): peek H720HostProof (+7 = why: 1 started, 3 no proof, 4 nothing proven) " +
		"and the level with `xbx writes`; a kernel that stayed at 1 is a failed proof or a lowered level, not something to raise"
)

// resolveWritesOn finds WritesOn on the running kernel: ks_stats -> the block's address, the header read back
// and checked, then the level byte. It writes nothing. A refusal text (non-empty) means do not write.
func resolveWritesOn(s *Session) (addr uint32, level byte, refusal string, err error) {
	sym, err := s.symsFor("ks_stats")
	if err != nil {
		return 0, 0, "", fmt.Errorf("no symbols for the console's build, so ks_stats cannot be resolved: %w", err)
	}
	ka, err := parseAddr("ks_stats", sym)
	if err != nil {
		return 0, 0, err.Error(), nil
	}
	r, err := s.X.Peek([]PeekReq{{ka, 4}}, s.Deadline)
	if err != nil {
		return 0, 0, "", err
	}
	if r[0].Status != 0 || len(r[0].Data) != 4 {
		return 0, 0, fmt.Sprintf("ks_stats (%#x) is not readable: not a --det-ctr dev build?", ka), nil
	}
	blk := binary.LittleEndian.Uint32(r[0].Data)
	if blk == 0 {
		return 0, 0, "ks_stats is 0: this kernel has no stats block (stock, Cerbios or an older OXOS), so there is no write level to set", nil
	}
	h, err := s.X.Peek([]PeekReq{{blk, 8}}, s.Deadline)
	if err != nil {
		return 0, 0, "", err
	}
	if h[0].Status != 0 || len(h[0].Data) != 8 {
		return 0, 0, fmt.Sprintf("the stats block at %#x is not readable", blk), nil
	}
	magic, size := binary.LittleEndian.Uint32(h[0].Data), binary.LittleEndian.Uint32(h[0].Data[4:])
	if magic != statsMagic {
		return 0, 0, fmt.Sprintf("ks_stats points at %#x but the header there reads %#08x, not the stats magic %#08x: refusing to write", blk, magic, uint32(statsMagic)), nil
	}
	if size < statsMinSize {
		return 0, 0, fmt.Sprintf("the stats block at %#x says it is %#x bytes, too short to hold WritesOn (needs %#x): refusing to write", blk, size, statsMinSize), nil
	}
	addr = blk + writesOnOff
	l, err := s.X.Peek([]PeekReq{{addr, 1}}, s.Deadline)
	if err != nil {
		return 0, 0, "", err
	}
	if l[0].Status != 0 || len(l[0].Data) != 1 {
		return 0, 0, fmt.Sprintf("WritesOn (%#x) is not readable", addr), nil
	}
	return addr, l[0].Data[0], "", nil
}

// setWriteLevel resolves, checks, writes and reads back. old/new are the levels before and after.
func setWriteLevel(s *Session, want byte) (addr uint32, old, now byte, refusal string, err error) {
	addr, old, refusal, err = resolveWritesOn(s)
	if err != nil || refusal != "" {
		return
	}
	if old < 1 || old > 2 {
		refusal = fmt.Sprintf("the write level reads %d: only 1 and 2 are switched by this command", old)
		return
	}
	if old == want {
		now = old
		return
	}
	sts, err := s.X.Poke([]PokeReq{{addr, []byte{want}}}, s.Deadline)
	if err != nil {
		return
	}
	if sts[0] != 0 {
		err = fmt.Errorf("writing WritesOn (%#x): %s", addr, pokeStatusText(sts[0]))
		return
	}
	b, err := s.X.Peek([]PeekReq{{addr, 1}}, s.Deadline)
	if err != nil {
		return
	}
	if b[0].Status != 0 || len(b[0].Data) != 1 {
		err = fmt.Errorf("WritesOn (%#x) is not readable after the write", addr)
		return
	}
	now = b[0].Data[0]
	return
}

func init() {
	register(&Cmd{
		Name:    "writes",
		Short:   "show or set the kernel's disk write level (1 or 2)",
		Summary: "show or set the kernel's write level by symbol: 1 cache partitions only, 2 also the proven ones (game partition)",
		Usage:   "xbx --ticket N writes [1|2] [--for \"COMMAND ARGS\"]",
		Help: `
Shows (no argument) or sets the write level of our kernel's disk driver (WritesOn in the stats block H720Stats):
1 = writes to the cache partitions only, 2 = also the proven ones, which includes the game partition. Our kernel
starts at 2 by itself when the host's partitions are proven (D-arch-336, #908); at 1 it says why (H720HostProof byte
+7: 1 started, 2 build did not ask, 3 no proof ran, 4 nothing proven). Agents do not raise the level; this command is
for lowering it (writes 1) and for reading it.

The address is never a constant: it is resolved from the running kernel (the variable ks_stats = the block, +0x158).
It refuses (exit 2, nothing written) when ks_stats is 0 (no stats block: stock, Cerbios, older OXOS), when the header at
that address is not the stats magic "H7B1" or its size is too short, when the level now is not 1 or 2, or when the
console has no symbols for its build. After a write it reads the byte back and exits 1 if it is not what was written.
Needs a --det-ctr dev build and the seat.

Arguments:
  --for "CMD"   raise to the level, run the xbx command CMD (for example "put a.xbe h720dev/xbx/a.xbe"), and always
                set the level back to what it was; the exit code is the command's (or 1 if the restore failed).
                Quote parts with spaces ("put 'my dir/a.xbe' h720dev/xbx/a.xbe"). The level is restored on a panic and on
                Ctrl-C or SIGTERM too; only a hard kill of xbx leaves it raised (then run: xbx writes 1)

Example:
  xbx --ticket 858 writes
  xbx --ticket 858 writes 2
  xbx --ticket 858 writes 2 --for "put build/x.xbe h720dev/xbx/x.xbe"

Exit codes: 0 done (or already at that level); 1 the write did not read back, or the command failed; 2 refused (bad level, no stats block, bad header, no seat); 3 console down.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			bind := fs.String("bind", "", "PC adapter address")
			forCmd := fs.String("for", "", "command to run at the raised level")
			return func(c *Ctx, pos []string) int {
				var want byte
				switch {
				case len(pos) == 0 && *forCmd == "":
				case len(pos) == 1 && (pos[0] == "1" || pos[0] == "2"):
					want = pos[0][0] - '0'
				default:
					return c.Refuse("usage", "want: writes [1|2] [--for \"COMMAND\"] (see: xbx writes --help)", nil)
				}
				if *forCmd != "" && want == 0 {
					return c.Refuse("usage", "--for needs the level to run at: writes 2 --for \"put ...\"", nil)
				}
				var inner []string
				if *forCmd != "" {
					var qerr error
					inner, qerr = splitQuoted(*forCmd)
					if qerr != nil {
						return c.Refuse("usage", "--for: "+qerr.Error(), nil)
					}
					if len(inner) == 0 || inner[0] == "writes" {
						return c.Refuse("usage", "--for wants another xbx command, for example \"put a b\"", nil)
					}
				}
				if rc, ok := c.RequireSeat(); !ok {
					return rc
				}
				s, rc := c.Open(*bind)
				if s == nil {
					return rc
				}
				if want == 0 {
					defer s.Close()
					addr, lvl, why, err := resolveWritesOn(s)
					if err != nil {
						return c.Fatal(s, err)
					}
					if why != "" {
						return c.Refuse("no-write-level", why, nil)
					}
					c.Detail = fmt.Sprintf("level %d", lvl)
					c.Emit(map[string]any{"ok": true, "level": lvl, "addr": fmt.Sprintf("%#08x", addr), "build_tag": s.Hello.Tag}, fmt.Sprintf("write level %d (WritesOn at %#08x)\n", lvl, addr))
					return ExitOK
				}
				addr, old, now, why, err := setWriteLevel(s, want)
				tag := s.Hello.Tag
				if err != nil {
					defer s.Close()
					return c.Fatal(s, err)
				}
				s.Close()
				if why != "" {
					return c.Refuse("no-write-level", why, nil)
				}
				if now != want {
					c.Detail = fmt.Sprintf("wanted %d read %d", want, now)
					return c.Fail(fmt.Sprintf("writes: wrote %d to WritesOn (%#x) but it reads back %d (was %d)", want, addr, now, old))
				}
				c.Detail = fmt.Sprintf("%d -> %d", old, now)
				c.Emit(map[string]any{"ok": true, "old": old, "new": now, "addr": fmt.Sprintf("%#08x", addr), "build_tag": tag},
					fmt.Sprintf("write level %d -> %d (WritesOn at %#08x, read back)\n", old, now, addr))
				if inner == nil {
					return ExitOK
				}
				// run the command, then put the level back whatever it did
				args := []string{"--ticket", c.Ticket}
				if c.JSON {
					args = append(args, "--json")
				}
				if c.Timeout > 0 {
					args = append(args, "--timeout", c.Timeout.String())
				}
				if old == want {
					return forRun(append(args, inner...), c.Out, c.Err)
				}
				// The restore runs once, whichever comes first: the command ends, it panics, or Ctrl-C / SIGTERM arrives.
				var once sync.Once
				restoreFailed := false
				restore := func(why string) {
					once.Do(func() {
						s2, _ := c.Open(*bind)
						if s2 == nil {
							restoreFailed = true
							c.Errorf("xbx: writes: %s but the console could not be reopened to set the level back to %d: DO THIS NOW: xbx --ticket %s writes %d\n", why, old, c.Ticket, old)
							return
						}
						_, _, back, why2, err2 := setWriteLevel(s2, old)
						s2.Close()
						if err2 != nil || why2 != "" || back != old {
							restoreFailed = true
							c.Errorf("xbx: writes: %s but the level could NOT be set back to %d (%v %s read %d): run xbx --ticket %s writes %d\n", why, old, err2, why2, back, c.Ticket, old)
							return
						}
						c.Printf("write level %d -> %d (restored)\n", want, back)
					})
				}
				sigs, stop := forSignals()
				defer stop()
				go func() {
					if sg, ok := <-sigs; ok {
						restore("interrupted by " + sg.String())
						forExit(130)
					}
				}()
				defer func() {
					if r := recover(); r != nil {
						restore("the command panicked")
						panic(r)
					}
				}()
				code := forRun(append(args, inner...), c.Out, c.Err)
				restore(fmt.Sprintf("the command ended (exit %d)", code))
				if restoreFailed {
					return ExitFailed
				}
				return code
			}
		},
	})
}
