package main

// xbx floor-crush (#1490, P204; 3-phase sweep #1380): phase 1 plentiful RAM (set_sim64=0) the elastic pools must grow above
// their floor, phase 2 (set_sim64=1, cap stepped down) wait for several periodic
// mem_frame_tick() sim64 reclaims (every 32 frames) and read the real mem_sl[] back: every live
// non-FIXED slot must have been forced down to its min_b floor (#1380 zero-veto, no client can refuse).
// The mem_sl layout is src/memory.c `struct mem_slot` (pinned there by _Static_asserts).

const (
	fcSlotStride  = 40 // sizeof(struct mem_slot)
	fcMaxSlots    = 48 // MEM_MAX_SLOTS
	fcOffID       = 0  // u32 id
	fcOffSize     = 8  // u32 size
	fcOffMin      = 12 // u32 min_b
	fcOffProfile  = 32 // u8 profile (MEM_PROFILE_FIXED == 0)
	fcMinFrames   = 128
	fcOffMax      = 16  // u32 max_b
	fcRecovFrames = 150 // phase 1/3 dwell: > SE_CALM_FR (120, src/seam.c) so the pause leaves and pools regrow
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

// floorCrushPool names one elastic pool the sweep must see grow above min_b when RAM is plentiful. Slot ids are runtime
// handles, so a pool is recognised by its static max_b (src/*.c MEM_CLIENT_CHECK ceilings; tools/h7/data/mem_contracts.tsv):
// seam_cpu 6144 KiB, culler (occ_log/occ_cbuf/occ_sctri 384 KiB, occ_rbc_aux 512 KiB), tick_tables 44 KiB, dch_t 52 KiB.
type floorCrushPool struct {
	Name string
	MaxB []uint32
}

var floorCrushPools = []floorCrushPool{
	{"seam", []uint32{6144 << 10}},
	{"culler", []uint32{384 << 10, 512 << 10}},
	{"tick", []uint32{44 << 10}},
	{"dch", []uint32{52 << 10}},
}

type floorCrushPoolState struct {
	Name   string `json:"name"`
	Live   int    `json:"live_slots"`
	Grown  int    `json:"grown_slots"`
	Size   uint32 `json:"size_b"`
	Min    uint32 `json:"min_b"`
	IsGrow bool   `json:"above_min"`
}

// floorCrushGrown reports, per required pool, whether at least one live non-FIXED slot with that pool's max_b sits above min_b.
func floorCrushGrown(raw xbs) (st []floorCrushPoolState) {
	for _, p := range floorCrushPools {
		ps := floorCrushPoolState{Name: p.Name}
		for i := 0; i < fcMaxSlots && (i+1)*fcSlotStride <= len(raw); i++ {
			o := i * fcSlotStride
			id, sz, mn, mx, prof := le32(raw, o+fcOffID), le32(raw, o+fcOffSize), le32(raw, o+fcOffMin), le32(raw, o+fcOffMax), raw[o+fcOffProfile]
			ok := false
			for _, m := range p.MaxB {
				ok = ok || m == mx
			}
			if id == 0 || prof == 0 || !ok {
				continue
			}
			ps.Live++
			if sz > mn {
				ps.Grown++
				if sz > ps.Size {
					ps.Size, ps.Min = sz, mn
				}
			}
		}
		ps.IsGrow = ps.Grown > 0
		st = append(st, ps)
	}
	return
}

func floorCrushAllGrown(st []floorCrushPoolState) bool {
	for _, p := range st {
		if !p.IsGrow {
			return false
		}
	}
	return len(st) > 0
}

// floorCrushPhase is one dwell of the sweep (phase 1 grow / phase 3 recover): frames waited, pool growth, liveness.
type floorCrushPhase struct {
	Sim64      uint8                 `json:"set_sim64"`
	FrameDelta uint32                `json:"frame_delta"`
	Crashes    int                   `json:"crashes"`
	Pools      []floorCrushPoolState `json:"pools"`
	OK         bool                  `json:"ok"`
}

// floorCrushPhaseOK is the pass rule of a grow/recover phase: enough frames ran (no stall = no crash) and every required pool grew.
func floorCrushPhaseOK(df uint32, pools []floorCrushPoolState) bool {
	return df >= fcRecovFrames && floorCrushAllGrown(pools)
}

func init() {
	regS("floor-crush", "3-phase memory sweep: pools grow with free RAM, crush to min_b at negative free RAM, regrow on recovery", "xbx --ticket N floor-crush", `
Phase 1 (set_sim64=0, plentiful RAM): waits >=150 frames and requires the seam, culler, tick and dch elastic pools to sit
above min_b. Phase 2 (set_sim64=1): steps g_sim_cap_mb 64 -> 48 -> 40 -> 32 MiB until simulated free RAM (cap -
g_sim64_est_rel_kb) goes negative; at every step it waits >=128 frames (several 32-frame sim64 reclaim ticks,
g_sim64_reclaim_calls must advance) and every live non-FIXED slot must sit at or below min_b (#1380 zero-veto).
Phase 3 (set_sim64=0): waits >=150 frames (SE_CALM_FR=120 expires) and the same pools must regrow above min_b. A phase
whose frame counter stalls counts as a crash. JSON receipt: phase1_grow, phase2_crush, phase3_recover, steps. set_sim64 and
g_sim_cap_mb are restored on exit. Needs a build whose symbol table has g_sim_cap_mb and mem_sl. min_fit_mb is the smallest
cap that still had free RAM (0 = not even 64 MiB fits).
Exit codes: 0 all three phases passed; 1 a pool failed to grow/recover, a slot above its floor, a stall or no reclaim; 2 refused; 3 console down.`, func(fs xfs) xrun {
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
				defer s.poke1(a[0], xbs{saved}, "set_sim64 restore")
				defer w32(a[5], savedCap, "g_sim_cap_mb restore")
				readSl := func() xbs {
					raw, ok, err := s.peek1(a[4], fcSlotStride*fcMaxSlots)
					mustSOK(err)
					if !ok || len(raw) != fcSlotStride*fcMaxSlots {
						panic(bailFail{xef("floor-crush: mem_sl unreadable")})
					}
					return raw
				}
				// dwell sets set_sim64, waits for minFr frames (15 s cap) and returns the frame and sim64-reclaim deltas.
				dwell := func(sim uint8, minFr uint32) (df, drc uint32) {
					mustSOK(s.poke1(a[0], xbs{sim}, xsp("set_sim64=%d", sim)))
					f0, rc0 := r32(a[1]), r32(a[2])
					for i := 0; i < 150; i++ {
						xslp(100 * xms)
						if df = r32(a[1]) - f0; df >= minFr {
							break
						}
					}
					return df, r32(a[2]) - rc0
				}
				text := ""
				growPhase := func(label string, sim uint8) floorCrushPhase {
					df, _ := dwell(sim, fcRecovFrames)
					ph := floorCrushPhase{Sim64: sim, FrameDelta: df, Pools: floorCrushGrown(readSl())}
					if df < fcRecovFrames {
						ph.Crashes = 1
					}
					ph.OK = floorCrushPhaseOK(df, ph.Pools)
					text += xsp("floor-crush %s (set_sim64=%d): %d frames, crashes %d\n", label, sim, df, ph.Crashes)
					for _, p := range ph.Pools {
						text += xsp("  pool %-7s live %d grown %d size %d > min %d: %v\n", p.Name, p.Live, p.Grown, p.Size, p.Min, p.IsGrow)
					}
					return ph
				}
				p1 := growPhase("phase1_grow", 0)
				var steps []floorCrushStep
				good, minFit, negCap, crashes := p1.OK, uint32(0), uint32(0), p1.Crashes
				if p1.Crashes == 0 { // a stalled console cannot be squeezed further
					for _, capMB := range floorCrushCaps {
						w32(a[5], capMB, xsp("g_sim_cap_mb=%d", capMB))
						df, drc := dwell(1, fcMinFrames)
						st := floorCrushStep{CapMB: capMB, FrameDelta: df, Reclaims: drc, EstRelKB: r32(a[3]), Violations: floorCrushScan(readSl())}
						st.FreeKB = floorCrushFreeKB(capMB, st.EstRelKB)
						steps = append(steps, st)
						if df < fcMinFrames {
							crashes++
						}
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
				}
				p2 := floorCrushCrush(steps, negCap)
				good = good && p2.OK
				var p3 floorCrushPhase
				if crashes == 0 {
					p3 = growPhase("phase3_recover", 0)
					crashes += p3.Crashes
					good = good && p3.OK
				} else {
					good = false
				}
				m := M{"ok": good, "phase1_grow": p1, "phase2_crush": p2, "phase3_recover": p3, "crashes": crashes, "steps": steps, "min_fit_mb": minFit, "negative_free_at_mb": negCap}
				c.Detail = xsp("p1=%v p2=%v p3=%v steps=%d min_fit=%d neg_at=%d crashes=%d", p1.OK, p2.OK, p3.OK, len(steps), minFit, negCap, crashes)
				if !good {
					return c.errOut(ExitFailed, m, text)
				}
				return c.okE(m, text)
			})
		}
	})
}

// floorCrushCrushRes is the phase-2 verdict: every squeeze step reclaimed with 0 violations and free RAM went negative.
type floorCrushCrushRes struct {
	Steps      int    `json:"steps"`
	NegativeAt uint32 `json:"negative_free_at_mb"`
	Violations int    `json:"violations"`
	OK         bool   `json:"ok"`
}

func floorCrushCrush(steps []floorCrushStep, negCap uint32) floorCrushCrushRes {
	r := floorCrushCrushRes{Steps: len(steps), NegativeAt: negCap, OK: len(steps) > 0 && negCap != 0}
	for _, st := range steps {
		r.Violations += len(st.Violations)
		r.OK = r.OK && len(st.Violations) == 0 && st.FrameDelta >= fcMinFrames && st.Reclaims > 0
	}
	return r
}
