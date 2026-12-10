package main

import (
	"encoding/binary"
	"flag"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"time"
)

// xbx bundle ls | pull | replay: the S13 crash bundle (#682). input.bin + snap.bin of a crash folder
// replay in a dev build from the snapshot to the crash frame.

// dwSym resolves console symbols once for a command.
type dwSym struct {
	s *Session
	t symLookup
}

func newDwSym(s *Session) (*dwSym, error) {
	t, err := s.symsFor("dwi_cmd")
	if err != nil {
		return nil, err
	}
	return &dwSym{s, t}, nil
}

func (d *dwSym) addr(name string) (uint32, error) { return d.t(name) }

func (d *dwSym) poke32(name string, v uint32) error {
	a, err := d.t(name)
	if err != nil {
		return err
	}
	var b [4]byte
	binary.LittleEndian.PutUint32(b[:], v)
	st, err := d.s.X.Poke([]PokeReq{{Addr: a, Data: b[:]}}, d.s.Soon())
	if err != nil {
		return err
	}
	if len(st) > 0 && st[0] != 0 {
		return fmt.Errorf("poke %s refused (status %d)", name, st[0])
	}
	return nil
}

func (d *dwSym) peekWords(name string, n int) ([]uint32, error) {
	a, err := d.t(name)
	if err != nil {
		return nil, err
	}
	r, err := d.s.X.Peek([]PeekReq{{Addr: a, Len: n * 4}}, d.s.Soon())
	if err != nil {
		return nil, err
	}
	if len(r) != 1 || r[0].Status != 0 || len(r[0].Data) < n*4 {
		return nil, fmt.Errorf("peek %s failed", name)
	}
	w := make([]uint32, n)
	for i := range w {
		w[i] = le32(r[0].Data, i*4)
	}
	return w, nil
}

// ReplayResult is what dwi_r says after a replay.
type ReplayResult struct {
	Mode, Frames, Checks, Mismatches, FirstMismatch, StartTick, ExpEnd, EndTick uint32
	SeedEq, PosEq                                                               bool
}

func parseReplay(r []uint32) ReplayResult {
	return ReplayResult{Mode: r[0], Frames: r[2], Checks: r[8], Mismatches: r[9], FirstMismatch: r[7], StartTick: r[10], ExpEnd: r[12], EndTick: r[13],
		SeedEq: r[14] == 1, PosEq: r[15] == 1}
}

// Exact: the replay reached the crash frame at the logged tick with the same seed and position hash and no trail mismatch.
func (r ReplayResult) Exact() bool {
	return r.Mode == 5 && r.Mismatches == 0 && r.SeedEq && r.PosEq && r.EndTick == r.ExpEnd
}

func (r ReplayResult) Text() string {
	var b strings.Builder
	fmt.Fprintf(&b, "replay frames %d, ticks %d -> %d (logged end %d)\n", r.Frames, r.StartTick, r.EndTick, r.ExpEnd)
	fmt.Fprintf(&b, "trail checks %d, mismatches %d", r.Checks, r.Mismatches)
	if r.FirstMismatch != dwiNone {
		fmt.Fprintf(&b, ", first at frame %d", r.FirstMismatch)
	}
	fmt.Fprintf(&b, "\nend state: seed %s, position %s\n", yn(r.SeedEq), yn(r.PosEq))
	return b.String()
}

func yn(b bool) string {
	if b {
		return "same"
	}
	return "DIFFERENT"
}

// bundleDir finds the local folder of a bundle argument: a directory holding input.bin, or a crash id
// pulled before (agent/crash/bundle/<id>).
func bundleDir(arg string) (string, error) {
	if st, err := os.Stat(filepath.Join(arg, "input.bin")); err == nil && !st.IsDir() {
		return arg, nil
	}
	a, err := agentDir()
	if err != nil {
		return "", err
	}
	d := filepath.Join(a, "crash", "bundle", arg)
	if _, err := os.Stat(filepath.Join(d, "input.bin")); err == nil {
		return d, nil
	}
	return "", fmt.Errorf("no input.bin in %q or %s (pull it first: xbx bundle pull ID)", arg, d)
}

func init() {
	register(&Cmd{
		Name:    "bundle ls",
		Short:   "list the crash bundles on the console",
		Summary: "list crash folders that hold an input log (input.bin) and a snapshot (snap.bin)",
		Usage:   "xbx bundle ls",
		Help: `
Lists D:\crashes\<id> folders and says which hold input.bin and snap.bin (a dev build writes them
the boot after a crash, S13 #682).

Exit codes: 0 listed; 3 console down.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			bind := fs.String("bind", "", "PC adapter address")
			return func(c *Ctx, pos []string) int {
				s, rc := c.Open(*bind)
				if s == nil {
					return rc
				}
				defer s.Close()
				files, err := s.crashList()
				if err != nil {
					return c.Fatal(s, err)
				}
				have := map[string]map[string]uint32{}
				for _, e := range files {
					if e.Dir {
						continue
					}
					d, f := filepath.ToSlash(filepath.Dir(e.Path)), filepath.Base(e.Path)
					if (f == "input.bin" || f == "snap.bin") && crashIDName.MatchString(strings.TrimPrefix(d, "crashes/")) {
						if have[d] == nil {
							have[d] = map[string]uint32{}
						}
						have[d][f] = e.Size
					}
				}
				var ids []string
				for d := range have {
					ids = append(ids, d)
				}
				sort.Strings(ids)
				var b strings.Builder
				var rows []map[string]any
				for _, d := range ids {
					id := strings.TrimPrefix(d, "crashes/")
					fmt.Fprintf(&b, "%s  input.bin %d B  snap.bin %d B\n", id, have[d]["input.bin"], have[d]["snap.bin"])
					rows = append(rows, map[string]any{"id": id, "input": have[d]["input.bin"], "snap": have[d]["snap.bin"]})
				}
				if len(ids) == 0 {
					b.WriteString("no crash bundles on the console\n")
				}
				c.Detail = fmt.Sprintf("%d bundles", len(ids))
				c.Emit(map[string]any{"ok": true, "bundles": rows}, b.String())
				return ExitOK
			}
		},
	})
	register(&Cmd{
		Name:    "bundle pull",
		Short:   "copy a crash bundle to the PC and check it",
		Summary: "pull input.bin + snap.bin of a crash id into agent/crash/bundle/<id> and validate both",
		Usage:   "xbx bundle pull ID",
		Help: `
Copies D:\crashes\ID\input.bin and snap.bin to agent/crash/bundle/ID (local only: the snapshot is game
state), then checks them: input.bin magic, sizes and stream crc, snap.bin header and payload crc, and
prints a summary (map, snapshot tick, frames, end tick, trail entries).

Exit codes: 0 pulled and valid; 1 failed or invalid; 2 refused; 3 console down.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			bind := fs.String("bind", "", "PC adapter address")
			return func(c *Ctx, pos []string) int {
				if len(pos) != 1 || !crashIDName.MatchString(pos[0]) {
					return c.Refuse("usage", "want: bundle pull ID (a crash id like C0031-17FB)", nil)
				}
				id := pos[0]
				a, err := agentDir()
				if err != nil {
					return c.Fail(err.Error())
				}
				dir := filepath.Join(a, "crash", "bundle", id)
				if err := os.MkdirAll(dir, 0o755); err != nil {
					return c.Fail(err.Error())
				}
				s, rc := c.Open(*bind)
				if s == nil {
					return rc
				}
				defer s.Close()
				names := []string{"crashes/" + id + "/input.bin", "crashes/" + id + "/snap.bin"}
				dest := map[string]string{names[0]: filepath.Join(dir, "input.bin"), names[1]: filepath.Join(dir, "snap.bin")}
				if _, err := s.GetFiles(names, dest, false); err != nil {
					return c.TransferFail(s, err, "get")
				}
				txt, err := summarizeBundle(dir)
				if err != nil {
					return c.Fail(err.Error())
				}
				c.Detail = id
				c.Emit(map[string]any{"ok": true, "dir": dir}, "pulled into "+dir+"\n"+txt)
				return ExitOK
			}
		},
	})
	register(&Cmd{
		Name:    "bundle replay",
		Short:   "replay a crash bundle to the crash frame (dev build)",
		Summary: "load the bundle's snapshot, feed its input log, stop at the crash frame, compare the state",
		Usage:   "xbx --ticket N bundle replay ID|DIR [--keep] [--dump]",
		Help: `
Replays a crash bundle in a dev build (S13 #682, design #659). Puts the snapshot payload as the scene
h720dev/scenes/<map>_dwb.bin and input.bin as D:\replay.dwb, loads the level, arms the replay (dwi_cmd 5) and
loads the scene again: the replay starts at that core_load, feeds the logged pad, frame time, tick
counts and seeds, and ends at the last logged frame (the crash frame). The trail (every 30 ticks: tick,
gameplay seed, player position hash) is compared on the way.

ID is a crash id pulled with bundle pull, or a directory with input.bin and snap.bin.
With --dump the replay ends by crashing the console at the crash frame (dw_drill 1): the next boot writes
the report and the S4 dump (dump.h7d) of that state. Without it the game just stands at the crash frame.
The scene and replay files are removed from the console afterwards unless --keep.

Known limit: an AI-heavy scene drifts over minutes (docs/modules/crash.md); the result says where.

Exit codes: 0 replayed exactly (same end tick, seed and position hash, no trail mismatch); 1 failed or drifted; 2 refused; 3 console down.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			keep := fs.Bool("keep", false, "leave the scene and replay files on the console")
			dump := fs.Bool("dump", false, "after an exact replay crash the console at the crash frame (drill 1): the next boot writes the report and the S4 dump of that state")
			bind := fs.String("bind", "", "PC adapter address")
			return func(c *Ctx, pos []string) int {
				if len(pos) != 1 {
					return c.Refuse("usage", "want: bundle replay ID|DIR", nil)
				}
				dir, err := bundleDir(pos[0])
				if err != nil {
					return c.Refuse("no-bundle", err.Error(), nil)
				}
				raw, err := os.ReadFile(filepath.Join(dir, "input.bin"))
				if err != nil {
					return c.Fail(err.Error())
				}
				ib, err := ParseInput(raw)
				if err != nil {
					return c.Refuse("bad-input", err.Error(), nil)
				}
				snap, err := os.ReadFile(filepath.Join(dir, "snap.bin"))
				if err != nil {
					return c.Fail(err.Error())
				}
				payload, err := SnapPayload(snap)
				if err != nil {
					return c.Refuse("bad-snap", err.Error(), nil)
				}
				level, err := levelOf(ib.Map)
				if err != nil {
					return c.Refuse("bad-map", err.Error(), nil)
				}
				frames, derr := DecodeStream(ib.Stream)
				if derr != nil {
					return c.Refuse("bad-stream", derr.Error(), nil)
				}
				tmp := filepath.Join(dir, "replay_tmp")
				if err := os.MkdirAll(tmp, 0o755); err != nil {
					return c.Fail(err.Error())
				}
				defer os.RemoveAll(tmp)
				scName := level + "_dwb"
				scLocal := filepath.Join(tmp, "scene.bin")
				if err := os.WriteFile(scLocal, payload, 0o644); err != nil {
					return c.Fail(err.Error())
				}
				var pf []PutFile
				for _, f := range []struct{ l, r string }{{scLocal, scName}, {filepath.Join(dir, "input.bin"), "replay.dwb"}} {
					sz, crc, err := crcFile(f.l)
					if err != nil {
						return c.Fail(err.Error())
					}
					pf = append(pf, PutFile{Local: f.l, Remote: f.r, Size: sz, CRC: crc})
				}
				pm, err := loadPads()
				if err != nil {
					return c.Fail(err.Error())
				}
				s, rc := c.Open(*bind)
				if s == nil {
					return rc
				}
				defer s.Close()
				sym, err := newDwSym(s)
				if err != nil {
					return c.Fatal(s, err)
				}
				pf[0].Remote = s.sceneFile(scName) // the folder the running build reads (NewLayout)
				var rotated []string
				if rc := c.makeRoomFor(s, pf, &rotated); rc != ExitOK {
					return rc
				}
				for _, r := range rotated {
					c.Errorf("xbx: removed %s (the oldest, over the folder's cap)\n", r)
				}
				if _, err := s.PutFiles(pf, false); err != nil {
					return c.TransferFail(s, err, "put")
				}
				cleaned := false
				cleanup := func() {
					if *keep || cleaned {
						return
					}
					cleaned = true
					for _, f := range pf {
						_ = s.Rm(f.Remote, false, s.Soon())
					}
				}
				defer cleanup()
				d, err := diffOf(fmt.Sprint(ib.Diff))
				if err != nil {
					return c.Refuse("bad-diff", err.Error(), nil)
				}
				if _, err := s.EnsureMenu(pm, c.Ticket); err != nil {
					return c.Fatal(s, err)
				}
				if err := sym.poke32("dwi_cmd", 3); err != nil { // no replay of an earlier run
					return c.Fatal(s, err)
				}
				if _, err := s.SceneLoad(scName, mapPathOf(level), d); err != nil { // the level first
					return c.Fatal(s, err)
				}
				if err := sym.poke32("dwi_cmd", 5); err != nil {
					return c.Fatal(s, err)
				}
				// dwi_cmd is consumed in the next dwi_frame: poll for the armed mode (3) for about 2 s
				var ar []uint32
				for t1 := time.Now(); ; {
					if ar, err = sym.peekWords("dwi_r", 16); err != nil {
						return c.Fatal(s, err)
					}
					if ar[0] == 3 || ar[0] == 0xEE || time.Since(t1) > 2*time.Second {
						break
					}
					time.Sleep(100 * time.Millisecond)
				}
				if ar[0] != 3 {
					why := "the build has no input log, or no frame ran"
					if ar[15]&0xFF00 == 0xE000 {
						why = fmt.Sprintf("the console refused replay.dwb: error %#x (%s)", ar[15], dwiLoadErr(ar[15]&0xFF))
					}
					return c.Fail(fmt.Sprintf("the console did not arm the replay (dwi_r[0]=%#x, dwi_r[15]=%#x): %s", ar[0], ar[15], why))
				}
				if _, err := s.SceneLoad(scName, mapPathOf(level), d); err != nil { // the core_load that starts the replay
					return c.Fatal(s, err)
				}
				limit := time.Duration(len(frames)/10+60) * time.Second
				t0 := time.Now()
				var r []uint32
				for {
					if r, err = sym.peekWords("dwi_r", 16); err != nil {
						return c.Fatal(s, err)
					}
					if r[0] == 5 {
						break
					}
					if time.Since(t0) > limit {
						return c.Fail(fmt.Sprintf("the replay did not reach the crash frame in %s (mode %d, %d of %d frames)", limit, r[0], r[2], len(frames)))
					}
					time.Sleep(500 * time.Millisecond)
				}
				res := parseReplay(r)
				var b strings.Builder
				fmt.Fprintf(&b, "bundle %s: map %s, snapshot tick %d, %d frames, %d ticks, end tick %d\n", filepath.Base(dir), level, ib.SnapTick, len(frames), TotalTicks(frames), ib.EndTick)
				b.WriteString(res.Text())
				if *dump {
					cleanup() // the console reboots next: the files go first
					if err := sym.poke32("dw_drill", 1); err != nil {
						return c.Fatal(s, err)
					}
					b.WriteString("S4 dump: the console was crashed at the crash frame (dw_drill 1); after the reboot the newest folder of xbx crash ls holds report.txt and dump.h7d of that state (crash pull --dumps)\n")
				} else {
					b.WriteString("S4 dump: not taken (--dump crashes the console at the crash frame so the next boot dumps that state); the game stands at the crash frame\n")
				}
				if res.Exact() {
					b.WriteString("result: EXACT\n")
				} else {
					b.WriteString("result: DRIFT\n")
				}
				c.Detail = fmt.Sprintf("%d frames exact=%v", res.Frames, res.Exact())
				out := map[string]any{"ok": res.Exact(), "frames": res.Frames, "checks": res.Checks, "mismatches": res.Mismatches,
					"end_tick": res.EndTick, "expected_end_tick": res.ExpEnd, "seed_equal": res.SeedEq, "pos_equal": res.PosEq, "exact": res.Exact()}
				if res.FirstMismatch != dwiNone {
					out["first_mismatch"] = res.FirstMismatch
				}
				c.Emit(out, b.String())
				if res.Exact() {
					return ExitOK
				}
				return 1
			}
		},
	})
}

func summarizeBundle(dir string) (string, error) {
	raw, err := os.ReadFile(filepath.Join(dir, "input.bin"))
	if err != nil {
		return "", err
	}
	ib, err := ParseInput(raw)
	if err != nil {
		return "", err
	}
	fr, derr := DecodeStream(ib.Stream)
	if derr != nil {
		return "", derr
	}
	snap, err := os.ReadFile(filepath.Join(dir, "snap.bin"))
	if err != nil {
		return "", err
	}
	if _, err := SnapPayload(snap); err != nil {
		return "", err
	}
	inc := ""
	if ib.Incomplete() {
		inc = " (INCOMPLETE: the log stops before the crash frame: frames lost, or an older snapshot cut at the newer one)"
	}
	if ib.TrailShort() {
		inc += " (trail full: no checks past its last entry)"
	}
	return fmt.Sprintf("map %s, snapshot seq %d tick %d, end tick %d, %d frames, %d ticks, stream %d B, trail %d entries%s\nsnap.bin: valid\n",
		ib.Map, ib.SnapSeq, ib.SnapTick, ib.EndTick, len(fr), TotalTicks(fr), len(ib.Stream), len(ib.Trail), inc), nil
}
