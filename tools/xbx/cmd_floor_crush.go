package main

// xbx floor-crush (#1490, P204): with the 64 MB RAM simulation on, wait for several periodic
// mem_frame_tick() sim64 reclaims (every 32 frames) and read the real mem_sl[] back: every live
// non-FIXED slot must have been forced down to its min_b floor (#1380 zero-veto, no client can refuse).
// The mem_sl layout is src/memory.c `struct mem_slot` (pinned there by _Static_asserts).

const (
	fcSlotStride = 40 // sizeof(struct mem_slot)
	fcMaxSlots   = 48 // MEM_MAX_SLOTS
	fcOffID      = 0  // u32 id
	fcOffSize    = 8  // u32 size
	fcOffMin     = 12 // u32 min_b
	fcOffProfile = 32 // u8 profile (MEM_PROFILE_FIXED == 0)
	fcMinFrames  = 128
)

type floorCrushFail struct {
	Slot    int    `json:"slot"`
	ID      uint32 `json:"id"`
	Profile uint8  `json:"profile"`
	Size    uint32 `json:"size"`
	Min     uint32 `json:"min"`
}

// floorCrushScan returns every live non-FIXED slot of a raw mem_sl[] image still above its floor.
func floorCrushScan(raw xbs) (bad []floorCrushFail) {
	for i := 0; i < fcMaxSlots && (i+1)*fcSlotStride <= len(raw); i++ {
		o := i * fcSlotStride
		id, sz, mn, prof := le32(raw, o+fcOffID), le32(raw, o+fcOffSize), le32(raw, o+fcOffMin), raw[o+fcOffProfile]
		if id != 0 && prof != 0 && sz > mn {
			bad = append(bad, floorCrushFail{i, id, prof, sz, mn})
		}
	}
	return
}

func init() {
	regS("floor-crush", "check every elastic mem slot is forced to its floor under sim64", "xbx --ticket N floor-crush", `
Turns the 64 MB RAM simulation (set_sim64) on, waits for at least 128 frames (several 32-frame sim64
reclaim ticks, g_sim64_reclaim_calls must advance) and reads mem_sl[] back: every live non-FIXED slot
must sit at or below min_b. set_sim64 is restored on exit. Needs a build whose symbol table has mem_sl.
Exit codes: 0 all floors reached; 1 a slot above its floor or no reclaim ran; 2 refused; 3 console down.`, func(fs xfs) xrun {
		return func(c *Ctx, pos xss) int {
			if len(pos) != 0 {
				return c.use("floor-crush takes no arguments")
			}
			if code, ok := c.RequireSeat(); !ok {
				return code
			}
			return c.withSession(func(s *Session) int {
				sym, rc := c.needSyms(s, "set_sim64", "occ_frame_no", "g_sim64_reclaim_calls", "g_sim64_est_rel_kb", "mem_sl")
				if rc != 0 {
					return rc
				}
				var a [5]uint32
				for i, n := range xfields("set_sim64 occ_frame_no g_sim64_reclaim_calls g_sim64_est_rel_kb mem_sl") {
					a[i] = must(lookupOCC(sym, n))
				}
				r32 := func(addr uint32) uint32 {
					b, ok, err := s.peek1(addr, 4)
					mustSOK(err)
					v, vok := leValue(b)
					if !ok || !vok {
						panic(bailFail{xef("peek %#x unreadable", addr)})
					}
					return v
				}
				b, ok, err := s.peek1(a[0], 1)
				mustSOK(err)
				if !ok || len(b) != 1 {
					return c.Fail("floor-crush: set_sim64 unreadable")
				}
				saved := b[0]
				mustSOK(s.poke1(a[0], xbs{1}, "set_sim64=1"))
				defer s.poke1(a[0], xbs{saved}, "set_sim64 restore")
				f0, rc0 := r32(a[1]), r32(a[2])
				var df, drc uint32
				for i := 0; i < 150; i++ { // 15 s
					xslp(100 * xms)
					if df = r32(a[1]) - f0; df >= fcMinFrames {
						break
					}
				}
				drc = r32(a[2]) - rc0
				raw, ok, err := s.peek1(a[4], fcSlotStride*fcMaxSlots)
				mustSOK(err)
				if !ok || len(raw) != fcSlotStride*fcMaxSlots {
					return c.Fail("floor-crush: mem_sl unreadable")
				}
				bad := floorCrushScan(raw)
				good := df >= fcMinFrames && drc > 0 && len(bad) == 0
				m := M{"ok": good, "frame_delta": df, "reclaim_calls": drc, "est_rel_kb": r32(a[3]), "violations": bad}
				text := xsp("floor-crush: %d frames, %d sim64 reclaims, %d slot(s) above floor\n", df, drc, len(bad))
				for _, v := range bad {
					text += xsp("  slot %d id %d profile %d size %d > min %d\n", v.Slot, v.ID, v.Profile, v.Size, v.Min)
				}
				c.Detail = xsp("df=%d reclaim=%d bad=%d", df, drc, len(bad))
				if !good {
					return c.errOut(ExitFailed, m, text)
				}
				return c.okE(m, text)
			})
		}
	})
}
