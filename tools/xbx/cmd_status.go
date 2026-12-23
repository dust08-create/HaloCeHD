package main

import (
	"path/filepath"
	"sort"
	"sync"
	"time"
)

func init() {
	register(&Cmd{
		Name:  "status",
		Short: "console status: build, boot id, map, counters",
		Usage: "xbx --ticket N status [--screen] [--temp] [--soak D] [--hz N] [--slow D]",
		Help: `
Reads console status (presents, ticks, frame, netup, boot_id, map, link counters), or runs a poll soak with --soak.

Arguments:
  --screen     also read current UI screen id
  --temp       also read OXOS thermal/fan block (rl_thermal_ptr)
  --soak D     poll continuously for duration D
  --hz N       polls/sec in soak
  --slow D     slow-poll threshold

Example:
  xbx --ticket 628 status --json

Exit codes: 0 ok; 1 soak loss/failed; 2 refused; 3 console down.`,
		Setup: func(fs xfs) xrun {
			soak := fs.Duration("soak", 0, "poll for this long")
			hz := fs.Int("hz", 0, "polls per second")
			slow := fs.Duration("slow", 0, "slow poll threshold")
			withScreen := fs.Bool("screen", false, "also read the screen id (the top UI widget: which menu page is up)")
			withTemp := fs.Bool("temp", false, "also read OXOS H720Thermal telemetry (rl_thermal_ptr)")
			return func(c *Ctx, _ xss) int {
				return c.withSession(func(s *Session) int {
					if *soak <= 0 {
						st, res, err := s.X.Status(s.Deadline)
						if err != nil {
							return c.Fatal(s, err)
						}
						rememberLevel(st.Map)
						c.Detail = xsp("frame=%d map=%s rtt=%.1fms", st.Frame, st.Map, ms(res.RTT))
						txt := statusText(s.Hello.Tag, st, res.RTT)
						out := M{"ok": true, "build_tag": s.Hello.Tag, "status": st, "rtt_ms": ms(res.RTT), "resends": res.Resends}
						if d := findCodemapDir(s.Hello.Tag); d != "" { // #753: where the map of the running build is
							cm := filepath.ToSlash(pjoin(d, "index.md"))
							out["codemap"] = cm
							txt += "code map: " + cm + " (" + mapNote(d) + ")\n"
						} else if s.Hello.Tag != "" {
							txt += "code map: none yet (xbx codemap makes it)\n"
						}
						if *withScreen {
							sc, err := s.Screen()
							if err != nil {
								return c.Fatal(s, err)
							}
							out["screen"] = sc
							txt += "screen: " + sc.String() + "\n"
						}
						if *withTemp {
							th := readThermal(s)
							out["thermal"] = th
							txt += thermalText(th) + "\n"
						}
						c.Emit(out, txt)
						return ExitOK
					}
					if *hz <= 0 || *slow <= 0 {
						in, err := s.Timings.Ints("soak_hz", "soak_slow_ms")
						if err != nil {
							return c.FailErr(err)
						}
						if *hz <= 0 {
							*hz = in[0]
						}
						if *slow <= 0 {
							*slow = xdur(in[1]) * xms
						}
					}
					var progress func(string)
					if !c.JSON {
						progress = func(m string) { c.Errorf("%s\n", m) }
					}
					rep := runSoak(s.X, *hz, *soak, s.Timeout, *slow, progress)
					c.Detail = xsp("soak sent=%d lost=%d p99=%.1fms", rep.Sent, rep.Lost, rep.P99)
					c.Emit(M{"ok": rep.Lost == 0, "report": rep, "build_tag": s.Hello.Tag}, rep.text())
					if rep.Answered == 0 {
						return ExitDown
					}
					if rep.Lost > 0 {
						return ExitFailed
					}
					return ExitOK
				})
			}
		},
	})
}

func statusText(tag string, st StatusInfo, rtt xdur) string {
	return xsp("console build %q, boot id %08x, map %q (RTT %.1f ms)\npresents %d, ticks %d, frame %d, net up %d\nlink: rx %d tx %d replayed %d badsum %d badreq %d txdrop %d arps %d hellos %d broadcasts %d nosession %d\n",
		tag, st.Boot, st.Map, ms(rtt), st.Presents, st.Ticks, st.Frame, st.NetUp,
		st.Rx, st.Tx, st.Replay, st.BadSum, st.BadReq, st.TxDrop, st.Arps, st.Hellos, st.BC, st.NoSess)
}

const thermalMagic, thermalSize = 0x31543748, 0x30

var (
	thModes  = []string{"auto", "curve", "failsafe"}
	thSmarts = []string{"pending", "ok", "unsupported", "disabled_err", "busy_skip"}
)

func thName(t []string, i byte) string {
	if int(i) < len(t) {
		return t[i]
	}
	return "unknown"
}

func parseThermalBlock(b []byte) (M, bool) {
	if len(b) < 0x30 || le32(b, 0) != 0x31543748 || le32(b, 4) < 0x30 {
		return M{"available": false}, false
	}
	m, f := M{"available": true, "mode": thName(thModes, b[17]), "smart_state": thName(thSmarts, b[18]), "source": "smc", "flags": le32(b, 44)}, le32(b, 44)
	if f&8 != 0 {
		m["source"] = "adm1032"
	}
	for _, k := range []struct {
		n    string
		o, s int
	}{
		{"cpu_c", 8, 1}, {"board_c", 9, 1}, {"hdd_c", 10, 1}, {"fan_pct", 11, 2}, {"fan_cmd_pct", 12, 2},
		{"target_cpu_c", 13, 1}, {"target_board_c", 14, 1}, {"target_hdd_c", 15, 1}, {"floor_pct", 16, 2},
		{"peak_cpu_c", 20, 1}, {"peak_board_c", 21, 1}, {"peak_hdd_c", 22, 1}, {"peak_fan_pct", 23, 2},
	} {
		m[k.n] = int(b[k.o]) * k.s
	}
	for i, k := range []string{"samples", "smart_samples", "smart_fails", "smb_errors", "busy_skips"} {
		m[k] = le32(b, 24+i*4)
	}
	return m, true
}

func thermalText(m M) string {
	if ok, _ := m["available"].(bool); !ok {
		return "thermal: unavailable (kernel/build has no oxos_thermal)"
	}
	return xsp("thermal: cpu=%dC (peak %dC, target %dC) board=%dC (peak %dC, target %dC) hdd=%dC (smart=%s, target %dC) fan=%d%% (cmd %d%%, floor %d%%, mode=%s, src=%s)",
		m["cpu_c"], m["peak_cpu_c"], m["target_cpu_c"], m["board_c"], m["peak_board_c"], m["target_board_c"], m["hdd_c"], m["smart_state"], m["target_hdd_c"],
		m["fan_pct"], m["fan_cmd_pct"], m["floor_pct"], m["mode"], m["source"])
}

func readThermal(s *Session) M {
	if t, err := s.Symbols(); err == nil {
		if a, err := tableLookup(t)("rl_thermal_ptr"); err == nil {
			if p, ok, err := s.X.peek1(a, 4, s.Soon()); err == nil && ok && le32(p, 0) != 0 {
				if b, ok, err := s.X.peek1(le32(p, 0), 0x30, s.Soon()); err == nil && ok {
					m, _ := parseThermalBlock(b)
					return m
				}
			}
		}
	}
	return M{"available": false}
}

// SoakReport is the result of a status soak.
type SoakReport struct {
	DurationS  float64     `json:"duration_s"`
	Hz         int         `json:"hz"`
	Sent       int         `json:"polls_sent"`
	Answered   int         `json:"answered"`
	Lost       int         `json:"lost"`
	Resent     int         `json:"polls_with_resend"`
	Resends    int         `json:"resends_total"`
	Slow       int         `json:"slow_polls"`
	SlowMS     float64     `json:"slow_threshold_ms"`
	Min        float64     `json:"latency_min_ms"`
	Avg        float64     `json:"latency_avg_ms"`
	P50        float64     `json:"latency_p50_ms"`
	P90        float64     `json:"latency_p90_ms"`
	P99        float64     `json:"latency_p99_ms"`
	Max        float64     `json:"latency_max_ms"`
	FirstP99   float64     `json:"first_try_rtt_p99_ms"`
	LongestGap float64     `json:"longest_no_reply_s"`
	Datagrams  int64       `json:"datagrams_sent"`
	RTOms      float64     `json:"final_rto_ms"`
	Last       *StatusInfo `json:"last_status,omitempty"`
}

func (r SoakReport) text() string {
	return xsp("status soak: %.0f s at %d Hz\npolls sent %d, answered %d, lost %d (no reply by the command deadline)\npolls that needed a resend %d (%d resends in all, %d datagrams, final resend timer %.0f ms)\nlatency ms (first send to reply): min %.1f  avg %.1f  p50 %.1f  p90 %.1f  p99 %.1f  max %.1f\nfirst-try RTT p99 %.1f ms; polls slower than %.0f ms: %d; longest time without a reply %.2f s\n",
		r.DurationS, r.Hz, r.Sent, r.Answered, r.Lost, r.Resent, r.Resends, r.Datagrams, r.RTOms,
		r.Min, r.Avg, r.P50, r.P90, r.P99, r.Max, r.FirstP99, r.SlowMS, r.Slow, r.LongestGap)
}

// runSoak polls status at hz for dur. Every poll runs in its own goroutine with its own deadline.
func runSoak(x *XL, hz int, dur, cmdDeadline, slow xdur, progress func(string)) SoakReport {
	rep := SoakReport{Hz: hz, SlowMS: ms(slow)}
	period := xsec / xdur(hz)
	var mu sync.Mutex
	var lat, first []float64
	var replies []xtm
	var wg sync.WaitGroup
	var lastSt *StatusInfo
	t0 := xnow()
	sent0 := x.Sent.Load()
	lastNote := t0
	for i := 0; ; i++ {
		at := t0.Add(xdur(i) * period)
		if at.Sub(t0) >= dur {
			break
		}
		if d := time.Until(at); d > 0 {
			xslp(d)
		}
		rep.Sent++
		wg.Add(1)
		go func() {
			defer wg.Done()
			start := xnow()
			st, res, err := x.Status(start.Add(cmdDeadline))
			end := xnow()
			mu.Lock()
			defer mu.Unlock()
			if err != nil {
				rep.Lost++
				return
			}
			rep.Answered++
			lat = append(lat, ms(end.Sub(start)))
			replies = append(replies, end)
			if res.Resends > 0 {
				rep.Resent++
				rep.Resends += res.Resends
			} else {
				first = append(first, ms(res.RTT))
			}
			lastSt = &st
		}()
		if progress != nil && xsince(lastNote) >= time.Minute {
			lastNote = xnow()
			mu.Lock()
			progress(xsp("soak %s: %d polls, %d answered, %d lost", xsince(t0).Round(xsec), rep.Sent, rep.Answered, rep.Lost))
			mu.Unlock()
		}
	}
	wg.Wait()
	rep.DurationS = xsince(t0).Seconds()
	rep.Datagrams = x.Sent.Load() - sent0
	rep.RTOms = ms(x.RTO())
	rep.Last = lastSt
	for _, v := range lat {
		if v > rep.SlowMS {
			rep.Slow++
		}
	}
	rep.Min, rep.Avg, rep.P50, rep.P90, rep.P99, rep.Max = sampleStats(lat)
	if len(first) > 0 {
		sort.Float64s(first)
		rep.FirstP99 = pct(first, 99)
	}
	sort.Slice(replies, func(i, j int) bool { return replies[i].Before(replies[j]) })
	prev := t0
	for _, r := range replies {
		if g := r.Sub(prev).Seconds(); g > rep.LongestGap {
			rep.LongestGap = g
		}
		prev = r
	}
	if g := t0.Add(xdur(rep.DurationS * float64(xsec))).Sub(prev).Seconds(); g > rep.LongestGap && len(replies) > 0 {
		rep.LongestGap = g
	}
	return rep
}
