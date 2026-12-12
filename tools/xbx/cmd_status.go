package main

import (
	"flag"
	"fmt"
	"path/filepath"
	"sort"
	"strings"
	"sync"
	"time"
)

func init() {
	register(&Cmd{
		Name:    "status",
		Short:   "console status: build, boot id, map, counters",
		Summary: "console status: build, boot id, map, frame counters, link counters; --soak polls at 50 Hz and reports loss and latency",
		Usage:   "xbx --ticket N status [--screen] [--soak D] [--hz N] [--slow D] [--bind IP]",
		Help: `
One status request: Present count, tick and frame counters, network-up flag, boot id, the map
name and the link's own counters (rx, tx, replayed requests, bad checksums, bad requests,
transmit drops, ARP announces, hellos, broadcasts, requests without a session). The reply is
built in the console's network receive handler, so it answers during level loads, the intro and a
hung game thread.

With --soak D (a duration such as 10m) it instead polls status at --hz (default data/timings.tsv soak_hz, 50).
Every poll is its own command with its own resend timer (smoothed RTT plus 4 times its
variance, clamped to 30-500 ms, never giving up before the command deadline, --timeout, default 20 s) and its own
goroutine, so a slow command does not delay the next poll. The report: polls sent, answered, lost
(no reply by the deadline), polls that needed a resend and how many resends, latency per poll
from first send to reply (min, avg, p50, p90, p99, max), polls slower than --slow, the longest
time without any reply, and the last counters. #628 done-when: 0 lost and p99 under 50 ms.

Arguments:
  --screen     also the screen id: the name of the top UI widget (which menu page is up), read with peeks
  --soak D     poll for D, e.g. 10m
  --hz N       polls per second in --soak (default: data/timings.tsv soak_hz)
  --slow D     a poll slower than this counts as slow in the report (default: data/timings.tsv soak_slow_ms)
  --bind IP    the PC adapter address
  --timeout D  (global) command deadline: a command is lost only when it got no reply in this long

Example:
  xbx --ticket 628 status --json
  xbx --ticket 628 status --soak 10m --json

Exit codes: 0 answered (soak: 0 lost); 1 failed (soak: some polls lost); 2 refused (no seat, port busy, no adapter); 3 console down.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			soak := fs.Duration("soak", 0, "poll for this long")
			hz := fs.Int("hz", 0, "polls per second")
			slow := fs.Duration("slow", 0, "slow poll threshold")
			bind := fs.String("bind", "", "PC adapter address")
			withScreen := fs.Bool("screen", false, "also read the screen id (the top UI widget: which menu page is up)")
			return func(c *Ctx, _ []string) int {
				s, code := c.Open(*bind)
				if s == nil {
					return code
				}
				defer s.Close()
				if *soak <= 0 {
					st, res, err := s.X.Status(s.Deadline)
					if err != nil {
						return c.Fatal(s, err)
					}
					rememberLevel(st.Map)
					c.Detail = fmt.Sprintf("frame=%d map=%s rtt=%.1fms", st.Frame, st.Map, ms(res.RTT))
					txt := statusText(s.Hello.Tag, st, res.RTT)
					out := map[string]any{"ok": true, "build_tag": s.Hello.Tag, "status": st, "rtt_ms": ms(res.RTT), "resends": res.Resends}
					if d := findCodemapDir(s.Hello.Tag); d != "" { // #753: where the map of the running build is
						out["codemap"] = filepath.ToSlash(filepath.Join(d, "index.md"))
						txt += "code map: " + filepath.ToSlash(filepath.Join(d, "index.md")) + " (" + mapNote(d) + ")\n"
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
					c.Emit(out, txt)
					return ExitOK
				}
				if *hz <= 0 {
					n, err := s.Timings.Int("soak_hz")
					if err != nil {
						return c.Fail(err.Error())
					}
					*hz = n
				}
				if *slow <= 0 {
					d, err := s.Timings.Millis("soak_slow_ms")
					if err != nil {
						return c.Fail(err.Error())
					}
					*slow = d
				}
				var progress func(string)
				if !c.JSON {
					progress = func(m string) { c.Errorf("%s\n", m) }
				}
				rep := runSoak(s.X, *hz, *soak, s.Timeout, *slow, progress)
				c.Detail = fmt.Sprintf("soak sent=%d lost=%d p99=%.1fms", rep.Sent, rep.Lost, rep.P99)
				c.Emit(map[string]any{"ok": rep.Lost == 0, "report": rep, "build_tag": s.Hello.Tag}, rep.text())
				if rep.Answered == 0 {
					return ExitDown
				}
				if rep.Lost > 0 {
					return ExitFailed
				}
				return ExitOK
			}
		},
	})
}

func statusText(tag string, st StatusInfo, rtt time.Duration) string {
	var b strings.Builder
	fmt.Fprintf(&b, "console build %q, boot id %08x, map %q (RTT %.1f ms)\n", tag, st.Boot, st.Map, ms(rtt))
	fmt.Fprintf(&b, "presents %d, ticks %d, frame %d, net up %d\n", st.Presents, st.Ticks, st.Frame, st.NetUp)
	fmt.Fprintf(&b, "link: rx %d tx %d replayed %d badsum %d badreq %d txdrop %d arps %d hellos %d broadcasts %d nosession %d\n",
		st.Rx, st.Tx, st.Replay, st.BadSum, st.BadReq, st.TxDrop, st.Arps, st.Hellos, st.BC, st.NoSess)
	return b.String()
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
	var b strings.Builder
	fmt.Fprintf(&b, "status soak: %.0f s at %d Hz\n", r.DurationS, r.Hz)
	fmt.Fprintf(&b, "polls sent %d, answered %d, lost %d (no reply by the command deadline)\n", r.Sent, r.Answered, r.Lost)
	fmt.Fprintf(&b, "polls that needed a resend %d (%d resends in all, %d datagrams, final resend timer %.0f ms)\n", r.Resent, r.Resends, r.Datagrams, r.RTOms)
	fmt.Fprintf(&b, "latency ms (first send to reply): min %.1f  avg %.1f  p50 %.1f  p90 %.1f  p99 %.1f  max %.1f\n", r.Min, r.Avg, r.P50, r.P90, r.P99, r.Max)
	fmt.Fprintf(&b, "first-try RTT p99 %.1f ms; polls slower than %.0f ms: %d; longest time without a reply %.2f s\n", r.FirstP99, r.SlowMS, r.Slow, r.LongestGap)
	return b.String()
}

// runSoak polls status at hz for dur. Every poll runs in its own goroutine with its own deadline.
func runSoak(x *XL, hz int, dur, cmdDeadline, slow time.Duration, progress func(string)) SoakReport {
	rep := SoakReport{Hz: hz, SlowMS: ms(slow)}
	period := time.Second / time.Duration(hz)
	var mu sync.Mutex
	var lat, first []float64
	var replies []time.Time
	var wg sync.WaitGroup
	var lastSt *StatusInfo
	t0 := time.Now()
	sent0 := x.Sent.Load()
	lastNote := t0
	for i := 0; ; i++ {
		at := t0.Add(time.Duration(i) * period)
		if at.Sub(t0) >= dur {
			break
		}
		if d := time.Until(at); d > 0 {
			time.Sleep(d)
		}
		rep.Sent++
		wg.Add(1)
		go func() {
			defer wg.Done()
			start := time.Now()
			st, res, err := x.Status(start.Add(cmdDeadline))
			end := time.Now()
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
		if progress != nil && time.Since(lastNote) >= time.Minute {
			lastNote = time.Now()
			mu.Lock()
			progress(fmt.Sprintf("soak %s: %d polls, %d answered, %d lost", time.Since(t0).Round(time.Second), rep.Sent, rep.Answered, rep.Lost))
			mu.Unlock()
		}
	}
	wg.Wait()
	rep.DurationS = time.Since(t0).Seconds()
	rep.Datagrams = x.Sent.Load() - sent0
	rep.RTOms = ms(x.RTO())
	rep.Last = lastSt
	if len(lat) > 0 {
		sorted := append([]float64(nil), lat...)
		sort.Float64s(sorted)
		sum := 0.0
		for _, v := range sorted {
			sum += v
			if v > ms(slow) {
				rep.Slow++
			}
		}
		rep.Min, rep.Max, rep.Avg = sorted[0], sorted[len(sorted)-1], sum/float64(len(sorted))
		rep.P50, rep.P90, rep.P99 = pct(sorted, 50), pct(sorted, 90), pct(sorted, 99)
	}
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
	if g := t0.Add(time.Duration(rep.DurationS * float64(time.Second))).Sub(prev).Seconds(); g > rep.LongestGap && len(replies) > 0 {
		rep.LongestGap = g
	}
	return rep
}
