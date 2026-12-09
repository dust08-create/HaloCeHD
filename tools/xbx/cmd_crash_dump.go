package main

import (
	"flag"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"strconv"
	"strings"

	"halo720/tools/h7dump"
)

// The full RAM dump readers (#659 S4 #673): crash mem, crash bt, crash rings read a dump.h7d that crash pull --dumps brought to the PC.
// Pure PC commands (no console, no seat): the dump is a file.

// findDump resolves --dump: a file, a folder (the newest dump.h7d below it), or "" (the newest below agent/crash).
func findDump(arg string) (string, error) {
	root := arg
	if root == "" {
		a, err := agentDir()
		if err != nil {
			return "", err
		}
		root = filepath.Join(a, "crash")
	}
	fi, err := os.Stat(root)
	if err != nil {
		if arg == "" {
			return "", fmt.Errorf("no dump pulled yet (agent/crash is empty): run `xbx --ticket N crash pull --dumps`, or give --dump FILE")
		}
		return "", err
	}
	if !fi.IsDir() {
		return root, nil
	}
	var best string
	var bestT int64
	_ = filepath.WalkDir(root, func(p string, e fs.DirEntry, err error) error {
		if err != nil || e.IsDir() || !strings.HasSuffix(strings.ToLower(e.Name()), ".h7d") {
			return nil
		}
		if info, err := e.Info(); err == nil && info.ModTime().UnixNano() >= bestT {
			best, bestT = p, info.ModTime().UnixNano()
		}
		return nil
	})
	if best == "" {
		return "", fmt.Errorf("no *.h7d under %s: run `xbx --ticket N crash pull --dumps`", root)
	}
	return best, nil
}

func openDump(c *Ctx, arg string) (*h7dump.Dump, string, int) {
	p, err := findDump(arg)
	if err != nil {
		return nil, "", c.Refuse("no-dump", err.Error(), nil)
	}
	d, err := h7dump.OpenFile(p)
	if err != nil {
		return nil, p, c.Fail(fmt.Sprintf("%s: %v", p, err))
	}
	return d, p, ExitOK
}

// dumpSyms loads the symbols of the build that crashed (the tag is in the dump), nil when its files are not here.
func dumpSyms(d *h7dump.Dump, tag string) (*SymTab, string) {
	if tag == "" {
		tag = d.Hdr.Tag
	}
	if tag == "" || !validTag.MatchString(tag) {
		return nil, "no build tag in the dump"
	}
	t, err := loadSymTab(tag)
	if err != nil {
		return nil, fmt.Sprintf("symbols of %s not available (%v): addresses are raw", tag, err)
	}
	return t, ""
}

func parseDumpAddr(s string, t *SymTab) (uint32, string, error) {
	if v, err := strconv.ParseUint(strings.TrimPrefix(strings.ToLower(s), "0x"), 16, 32); err == nil && (strings.HasPrefix(strings.ToLower(s), "0x") || strings.ContainsAny(strings.ToLower(s), "abcdef")) {
		return uint32(v), "", nil
	}
	if v, err := strconv.ParseUint(s, 10, 32); err == nil {
		return uint32(v), "", nil
	}
	if t != nil {
		if m := t.Lookup(s, true); len(m) > 0 {
			return m[0].Addr, m[0].Name, nil
		}
	}
	return 0, "", fmt.Errorf("%q is not an address (hex 0x..., decimal) or a symbol of the crashed build", s)
}

func init() {
	register(&Cmd{
		Name:    "crash mem",
		Short:   "read the game's memory out of a full crash dump",
		Summary: "read memory at a virtual (or physical) address of the crashed game out of a pulled dump.h7d",
		Usage:   "xbx crash mem [--dump FILE] [--phys] [--tag TAG] ADDR|SYMBOL [LEN]",
		Help: `
Reads LEN bytes (default 64, at most 1 MiB) at ADDR out of the full RAM dump of a crash (dump.h7d,
written on the boot after the crash into D:\crashes\<id>\; fetch it with crash pull --dumps). ADDR is a virtual
address of the crashed game (translated through the page tables the fatal path copied: the image's globals,
heaps) or above 0x80000000 a kernel identity address; with --phys a physical address. A SYMBOL of the crashed
build (builds/<tag>.nm) works too. Bytes the dump has no data for (a page that was free at the crash, or
that changed after it and was not stashed) print as ??. Pure PC command: no console, no seat.

Arguments:
  --dump FILE   the dump (or a folder holding one); default the newest under agent/crash
  --phys        ADDR is physical
  --tag TAG     symbols of this build (default: the tag in the dump)

Example:
  xbx --ticket 673 crash pull --dumps
  xbx crash mem 0x2E36B0 32

Exit codes: 0 read (the dump may still hold no data for some bytes: ??); 1 the dump is unreadable; 2 refused (no dump, bad address).`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			dump := fs.String("dump", "", "the dump file or folder")
			phys := fs.Bool("phys", false, "ADDR is physical")
			tag := fs.String("tag", "", "symbols of this build")
			return func(c *Ctx, pos []string) int {
				if len(pos) < 1 || len(pos) > 2 {
					return c.Refuse("usage", "crash mem takes ADDR and an optional LEN", nil)
				}
				d, path, rc := openDump(c, *dump)
				if d == nil {
					return rc
				}
				defer d.Close()
				t, _ := dumpSyms(d, *tag)
				addr, name, err := parseDumpAddr(pos[0], t)
				if err != nil {
					return c.Refuse("bad-address", err.Error(), nil)
				}
				n := 64
				if len(pos) == 2 {
					v, err := strconv.ParseUint(strings.TrimPrefix(strings.ToLower(pos[1]), "0x"), map[bool]int{true: 16, false: 10}[strings.HasPrefix(strings.ToLower(pos[1]), "0x")], 32)
					if err != nil || v == 0 || v > 1<<20 {
						return c.Refuse("bad-length", "LEN is 1 .. 1048576", nil)
					}
					n = int(v)
				}
				var b []byte
				var ok []bool
				if *phys {
					b, ok = d.ReadPhys(addr, n)
				} else {
					b, ok = d.ReadVirt(addr, n)
				}
				have := 0
				for _, g := range ok {
					if g {
						have++
					}
				}
				var s strings.Builder
				fmt.Fprintf(&s, "%s  crash %s build %s\n", filepath.Base(filepath.Dir(path)), d.Hdr.ID, d.Hdr.Tag)
				kind := "virtual"
				pa := addr
				if *phys {
					kind = "physical"
				} else if p, good := d.Phys(addr); good {
					pa = p
					fmt.Fprintf(&s, "%s %#x = physical %#x (page class %s)\n", kind, addr, p, h7dump.ClassNames[d.Class(p>>12)])
				} else {
					fmt.Fprintf(&s, "%s %#x: no page table entry in the dump (not mapped at the crash)\n", kind, addr)
				}
				if *phys {
					fmt.Fprintf(&s, "physical %#x (page class %s)\n", addr, h7dump.ClassNames[d.Class(addr>>12)])
				}
				if name != "" {
					fmt.Fprintf(&s, "symbol %s\n", name)
				}
				s.WriteString(h7dump.HexDump(addr, b, ok))
				if have < n {
					fmt.Fprintf(&s, "%d of %d bytes have data (?? = the dump has none: free, changed after the crash, or unmapped)\n", have, n)
				}
				c.Detail = fmt.Sprintf("%#x %d bytes, %d with data", addr, n, have)
				c.Emit(map[string]any{"ok": true, "dump": path, "crash_id": d.Hdr.ID, "addr": addr, "phys": pa, "len": n, "bytes_with_data": have, "hex": fmt.Sprintf("%x", b), "mask": maskString(ok)}, s.String())
				return ExitOK
			}
		},
	})

	register(&Cmd{
		Name:    "crash bt",
		Short:   "the crashed game's call stack out of a full crash dump",
		Summary: "backtrace of the crashed thread from a pulled dump.h7d: registers, the ebp chain and the code addresses on the stack, symbolized",
		Usage:   "xbx crash bt [--dump FILE] [--tag TAG] [--words N]",
		Help: `
Reads the sealed record (registers at the crash) and the stack memory of the dump and prints: the registers, the
ebp chain (frame 0 = eip, then each saved return address, while ebp stays inside the dump), and every stack word from
ESP that lands in code, as symbol+offset against builds/<tag>.nm and .map and re/names.tsv of the build that crashed.
Deeper than the record's 256 words because the dump holds the stack pages. Pure PC command: no console, no seat.

Arguments:
  --dump FILE   the dump (or a folder holding one); default the newest under agent/crash
  --tag TAG     symbols of this build (default: the tag in the dump)
  --words N     stack words to scan from ESP (default 512)

Example:
  xbx crash bt

Exit codes: 0 printed; 1 the dump is unreadable; 2 refused (no dump).`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			dump := fs.String("dump", "", "the dump file or folder")
			tag := fs.String("tag", "", "symbols of this build")
			words := fs.Int("words", 512, "stack words to scan")
			return func(c *Ctx, pos []string) int {
				if len(pos) != 0 {
					return c.Refuse("usage", "crash bt takes no arguments", nil)
				}
				d, path, rc := openDump(c, *dump)
				if d == nil {
					return rc
				}
				defer d.Close()
				t, note := dumpSyms(d, *tag)
				sym := func(a uint32) string {
					if s := codeSym(t, a); s != "" {
						return s
					}
					return ""
				}
				r := d.Rec
				var s strings.Builder
				fmt.Fprintf(&s, "crash %s build %s: cause %d code %#x presents %d irql %d (%s)\n", d.Hdr.ID, d.Hdr.Tag, r.Cause, r.P[0], r.Presents, r.IRQL, filepath.Base(path))
				if note != "" {
					fmt.Fprintf(&s, "%s\n", note)
				}
				if r.Have == 0 {
					s.WriteString("no registers were recorded (regs_valid=0): eip below is only the caller hint, there is no ebp chain\n")
				}
				for i, n := range h7dump.RegNames {
					fmt.Fprintf(&s, "%s=%08x ", n, r.Regs[i])
					if i%6 == 5 {
						s.WriteString("\n")
					}
				}
				frames := d.Frames(32)
				res := map[string]any{"ok": true, "dump": path, "crash_id": d.Hdr.ID, "tag": d.Hdr.Tag, "regs": r.Regs, "frames": frames}
				if len(frames) > 0 {
					s.WriteString("frames (ebp chain):\n")
					for i, a := range frames {
						fmt.Fprintf(&s, "  #%-2d %08x  %s\n", i, a, sym(a))
					}
				}
				st := d.StackWords(*words)
				var hits []string
				for i, v := range st {
					if m := sym(v); m != "" {
						hits = append(hits, fmt.Sprintf("  [%3d] %08x  %s", i, v, m))
					}
				}
				fmt.Fprintf(&s, "stack words that land in code (%d of %d from esp %#x):\n", len(hits), len(st), r.Regs[10])
				if len(hits) > 60 {
					hits = append(hits[:60], fmt.Sprintf("  ... %d more", len(hits)-60))
				}
				s.WriteString(strings.Join(hits, "\n"))
				s.WriteString("\n")
				res["stack_hits"] = hits
				c.Detail = fmt.Sprintf("%d frames, %d stack hits", len(frames), len(hits))
				c.Emit(res, s.String())
				return ExitOK
			}
		},
	})

	register(&Cmd{
		Name:    "crash rings",
		Short:   "the trace rings at the crash out of a full crash dump",
		Summary: "print the newest records of the six dw trace rings as they were at the crash, from a pulled dump.h7d",
		Usage:   "xbx crash rings [--dump FILE] [--ring NAME] [--last N]",
		Help: `
Prints the control block summary and the newest N records (default 16) of each ring (scope gpu wait crumb frame fop)
as they were at the crash (the fatal path snapshots them: the next boot keeps writing the live ones). Pure PC
command: no console, no seat.

Arguments:
  --dump FILE   the dump (or a folder holding one); default the newest under agent/crash
  --ring NAME   only this ring
  --last N      records per ring

Example:
  xbx crash rings --ring crumb --last 32

Exit codes: 0 printed; 1 the dump is unreadable; 2 refused (no dump).`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			dump := fs.String("dump", "", "the dump file or folder")
			ring := fs.String("ring", "", "only this ring")
			last := fs.Int("last", 16, "records per ring")
			return func(c *Ctx, pos []string) int {
				if len(pos) != 0 {
					return c.Refuse("usage", "crash rings takes no arguments", nil)
				}
				d, path, rc := openDump(c, *dump)
				if d == nil {
					return rc
				}
				defer d.Close()
				var s strings.Builder
				s.WriteString(d.Summary())
				s.WriteString(d.Arena.Summary(1400))
				rings := map[string][]string{}
				for r := 0; r < h7dump.NRing; r++ {
					if *ring != "" && *ring != h7dump.RingNames[r] {
						continue
					}
					rec := d.Arena.Records(r)
					if len(rec) > *last {
						rec = rec[len(rec)-*last:]
					}
					fmt.Fprintf(&s, "-- %s (newest %d)\n", h7dump.RingNames[r], len(rec))
					for _, w := range rec {
						line := h7dump.Format(r, w)
						rings[h7dump.RingNames[r]] = append(rings[h7dump.RingNames[r]], line)
						s.WriteString(line + "\n")
					}
				}
				c.Detail = fmt.Sprintf("%d rings", len(rings))
				c.Emit(map[string]any{"ok": true, "dump": path, "crash_id": d.Hdr.ID, "rings": rings}, s.String())
				return ExitOK
			}
		},
	})
}

func maskString(ok []bool) string {
	b := make([]byte, len(ok))
	for i, g := range ok {
		b[i] = '0'
		if g {
			b[i] = '1'
		}
	}
	return string(b)
}
