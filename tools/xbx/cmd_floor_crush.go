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

// floorCrushCaps is the simulated-RAM ladder (MiB) written to g_sim_cap_mb, stepped down until free RAM goes negative.
var floorCrushCaps = []uint32{64, 48, 40, 32}

// floorCrushFreeKB is the simulated free RAM at cap capMB with estRelKB used (negative = over the cap even after reclaim).
func floorCrushFreeKB(capMB, estRelKB uint32) int64 { return int64(capMB)*1024 - int64(estRelKB) }

type floorCrushStep struct {
	CapMB      uint32           `json:"cap_mb"`
	FrameDelta uint32           `json:"frame_delta"`
	Reclaims   uint32           `json:"reclaim_calls"`
	EstRelKB   uint32           `json:"est_rel_kb"`
	FreeKB     int64            `json:"free_kb"`
	Violations []floorCrushFail `json:"violations"`
}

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
	regS("floor-crush", "step the sim64 RAM cap down and check every elastic mem slot is forced to its floor", "xbx --ticket N floor-crush", `
Turns the RAM simulation (set_sim64) on and steps g_sim_cap_mb 64 -> 48 -> 40 -> 32 MiB until simulated free RAM
(cap - g_sim64_est_rel_kb) goes negative. At every step it waits at least 128 frames (several 32-frame sim64 reclaim
ticks, g_sim64_reclaim_calls must advance) and reads mem_sl[] back: every live non-FIXED slot must sit at or below
min_b (#1380 zero-veto). set_sim64 and g_sim_cap_mb are restored on exit. Needs a build whose symbol table has
g_sim_cap_mb and mem_sl. min_fit_mb is the smallest cap that still had free RAM (0 = not even 64 MiB fits).
Exit codes: 0 all floors reached at every step; 1 a slot above its floor or no reclaim ran; 2 refused; 3 console down.`, func(fs xfs) xrun {
		return func(c *Ctx, pos xss) int {
			if len(pos) != 0 {
				return c.use("floor-crush takes no arguments")
			}
			if code, ok := c.RequireSeat(); !ok {
				return code
			}
			return c.withSession(func(s *Session) int {
				sym, rc := c.needSyms(s, "set_sim64", "occ_frame_no", "g_sim64_reclaim_calls", "g_sim64_est_rel_kb", "mem_sl", "g_sim_cap_mb")
				if rc != 0 {
					return rc
				}
				var a [6]uint32
				for i, n := range xfields("set_sim64 occ_frame_no g_sim64_reclaim_calls g_sim64_est_rel_kb mem_sl g_sim_cap_mb") {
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
				w32 := func(addr, v uint32, tag string) {
					mustSOK(s.poke1(addr, xbs{byte(v), byte(v >> 8), byte(v >> 16), byte(v >> 24)}, tag))
				}
				b, ok, err := s.peek1(a[0], 1)
				mustSOK(err)
				if !ok || len(b) != 1 {
					return c.Fail("floor-crush: set_sim64 unreadable")
				}
				saved, savedCap := b[0], r32(a[5])
				mustSOK(s.poke1(a[0], xbs{1}, "set_sim64=1"))
				defer s.poke1(a[0], xbs{saved}, "set_sim64 restore")
				defer w32(a[5], savedCap, "g_sim_cap_mb restore")
				var steps []floorCrushStep
				good, minFit, negCap := true, uint32(0), uint32(0)
				text := ""
				for _, capMB := range floorCrushCaps {
					w32(a[5], capMB, xsp("g_sim_cap_mb=%d", capMB))
					f0, rc0 := r32(a[1]), r32(a[2])
					var df uint32
					for i := 0; i < 150; i++ { // 15 s per step
						xslp(100 * xms)
						if df = r32(a[1]) - f0; df >= fcMinFrames {
							break
						}
					}
					drc := r32(a[2]) - rc0
					raw, ok, err := s.peek1(a[4], fcSlotStride*fcMaxSlots)
					mustSOK(err)
					if !ok || len(raw) != fcSlotStride*fcMaxSlots {
						return c.Fail("floor-crush: mem_sl unreadable")
					}
					st := floorCrushStep{CapMB: capMB, FrameDelta: df, Reclaims: drc, EstRelKB: r32(a[3]), Violations: floorCrushScan(raw)}
					st.FreeKB = floorCrushFreeKB(capMB, st.EstRelKB)
					steps = append(steps, st)
					good = good && df >= fcMinFrames && drc > 0 && len(st.Violations) == 0
					text += xsp("floor-crush cap %d MiB: %d frames, %d sim64 reclaims, est_rel %d KiB, free %d KiB, %d slot(s) above floor\n", capMB, df, drc, st.EstRelKB, st.FreeKB, len(st.Violations))
					for _, v := range st.Violations {
						text += xsp("  slot %d id %d profile %d size %d > min %d\n", v.Slot, v.ID, v.Profile, v.Size, v.Min)
					}
					if st.FreeKB < 0 {
						negCap = capMB
						break
					}
					minFit = capMB
				}
				m := M{"ok": good, "steps": steps, "min_fit_mb": minFit, "negative_free_at_mb": negCap}
				c.Detail = xsp("steps=%d min_fit=%d neg_at=%d", len(steps), minFit, negCap)
				if !good {
					return c.errOut(ExitFailed, m, text)
				}
				return c.okE(m, text)
			})
		}
	})
}
