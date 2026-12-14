package main

import (
	"encoding/binary"
	"flag"
	"fmt"
)

func init() {
	register(&Cmd{
		Name:    "saves",
		Short:   "list the saves found on every partition",
		Summary: "list the saves of every partition (E:, C:, F: .. N:) as the dev build's menu scanner found them",
		Usage:   "xbx --ticket N saves [--min-state N]",
		Help: `
Reads the result of the dev build's save scanner (#857, S2 of #772) and prints it: per drive (E: partition 1, C: partition 2, F: .. N: partitions 6 .. 14) the
profiles, game types, damaged folders, campaign saves, folders already seen under an earlier drive (a Cerbios redirect shows one folder twice; it is listed once),
the TDATA entry count and the newest save date (flagged when the console clock is not set), then one line per save folder. The scanner is read-only: it never
opens a save for write.

It runs by itself, only in the main menu (never in a level), in slices of at most 8 ms a frame. If the console is not in the main menu yet the state says "idle"; get
to the main menu (xbx menu, or leave the level) and ask again. To scan again after it is done: xbx poke svs_req=1.
To import the saves of one drive into <game folder>\saves (#867, staged: copied, read back, a marker written last, swapped in at the next start before Halo opens a save):
xbx poke svs_imp_drv=N (the drive index above: E: 0, C: 1, F: 2 .. N: 10), then xbx poke svs_imp_req=1, in the main menu once the scan is done. xbx peek svi_state: 5 = done
(restart: xbx relaunch), 6 = failed (svi_err says why, sv_imp.h SVI_E_*); svi_bytes / svi_total show the progress; after the restart svi_bres 1 = swapped.
NICKNAME.XBN is imported too when the game folder has none. The read-back may be served by the kernel's cache (it proves what went through the file layer).
A leftover saves\old\<name> blocks the swap of that save (svi_bres 3, the marker stays, a new import says BUSY) until you delete it by hand.
The block lives in the unused tail of the menu block and moves when the menu is rebuilt (after a level): the command reads its address every time (symbol svs_ptr).
The layout is src/sv_scan.h; the decoder is tools/xbx/saves_decode.go.

Arguments:
  --min-state N   exit 1 unless the scan state is at least N (1 running, 2 done; default 2)

Example:
  xbx --ticket 857 saves
  xbx --ticket 857 --json saves

Exit codes: 0 scan done and read; 1 not done (idle, running, refused) or a range unreadable; 2 refused (no seat, a build without the scanner); 3 console down.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			minState := fs.Int("min-state", 2, "exit 1 unless the scan state is at least this")
			bind := fs.String("bind", "", "PC adapter address")
			return func(c *Ctx, pos []string) int {
				if len(pos) != 0 {
					return c.Refuse("usage", "no arguments (see: xbx saves --help)", nil)
				}
				if code, ok := c.RequireSeat(); !ok {
					return code
				}
				s, rc := c.Open(*bind)
				if s == nil {
					return rc
				}
				defer s.Close()
				t, err := s.Symbols()
				if err != nil {
					return c.Refuse("no-symbols", err.Error(), nil)
				}
				sym := tableLookup(t)
				var reqs []PeekReq
				for _, n := range []string{"svs_ptr", "svs_state", "svs_free"} {
					va, e := sym(n)
					if e != nil {
						return c.Refuse("no-scanner", "this build has no save scanner ("+n+" is not a symbol of build "+s.Hello.Tag+"; it is in dev builds from #857)", nil)
					}
					reqs = append(reqs, PeekReq{Addr: va, Len: 4})
				}
				res, err := s.X.Peek(reqs, s.Deadline)
				if err != nil {
					return c.Fatal(s, err)
				}
				var v [3]uint32
				for i, r := range res {
					if r.Status != 0 || len(r.Data) != 4 {
						return c.Fail("the scanner variables are unreadable on the console")
					}
					v[i] = binary.LittleEndian.Uint32(r.Data)
				}
				ptr, state, free := v[0], v[1], v[2]
				c.Detail = fmt.Sprintf("tag=%s state=%d", s.Hello.Tag, state)
				if ptr == 0 {
					msg := fmt.Sprintf("scan state %d: %s; no result block yet", state, svsStates[state])
					if state == 3 {
						msg += fmt.Sprintf(" (the tail was %d bytes)", free)
					}
					c.Emit(map[string]any{"ok": false, "state": svsStates[state], "free_tail": free}, msg+"\n")
					return ExitFailed
				}
				// the header first (it says how many records), then the drive table and the records in pieces a datagram carries
				hres, err := s.X.Peek([]PeekReq{{Addr: ptr, Len: svsHdrSize}}, s.Deadline)
				if err != nil {
					return c.Fatal(s, err)
				}
				if hres[0].Status != 0 {
					return c.Fail("the result block is unreadable at " + fmt.Sprintf("%#x", ptr))
				}
				h, err := decodeSvsHeader(hres[0].Data)
				if err != nil {
					return c.Fail(err.Error())
				}
				n := int(h.NRec)
				if n > svsNRec {
					n = svsNRec
				}
				body := svsHdrSize + svsNPart*svsDrvSize + n*svsRecSize
				var parts []PeekReq
				for off := svsHdrSize; off < body; off += 1024 {
					l := 1024
					if off+l > body {
						l = body - off
					}
					parts = append(parts, PeekReq{Addr: ptr + uint32(off), Len: l})
				}
				pres, err := s.X.Peek(parts, s.Deadline)
				if err != nil {
					return c.Fatal(s, err)
				}
				buf := append([]byte(nil), hres[0].Data...)
				for _, r := range pres {
					if r.Status != 0 {
						return c.Fail("part of the result block is unreadable")
					}
					buf = append(buf, r.Data...)
				}
				r, err := decodeSvsBlock(buf[:svsHdrSize], buf[svsHdrSize:svsHdrSize+svsNPart*svsDrvSize], buf[svsHdrSize+svsNPart*svsDrvSize:])
				if err != nil {
					return c.Fail(err.Error())
				}
				code := ExitOK
				if int(r.Hdr.State) < *minState {
					code = ExitFailed
				}
				js := r.json()
				js["ok"] = code == ExitOK
				js["build_tag"] = s.Hello.Tag
				c.Emit(js, r.text())
				return code
			}
		},
	})
}
