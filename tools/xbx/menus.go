package main

import (
	"fmt"
	"sort"
	"strconv"
	"strings"
	"time"
)

// Menu routes are data (data/menus.tsv): a route is numbered steps, each "when the screen is
// EXPECT, press PRESS, then the screen must become AFTER". PRESS is a list of presses separated by
// spaces; one press is a button name or A+B, and NAME*3 repeats it three times. A step with an
// empty EXPECT or AFTER checks nothing on that side. Every step is verified with the screen id (a
// few peeks, no picture): a wrong screen stops the walk and saves a picture of what is there.

// MenuStep is one row of menus.tsv.
type MenuStep struct {
	Route  string
	N      int
	Expect string
	Press  []string
	After  string
	Note   string
	Settle time.Duration // extra pause once the After screen is up (a screen that slides in ignores input for a while)
}

func parseMenus(rows []map[string]string) (map[string][]MenuStep, error) {
	out := map[string][]MenuStep{}
	for i, r := range rows {
		where := fmt.Sprintf("data/menus.tsv row %d", i+1)
		n, err := strconv.Atoi(r["step"])
		if r["route"] == "" || err != nil || n < 1 {
			return nil, fmt.Errorf("%s: route and a step number from 1 are required", where)
		}
		st := MenuStep{Route: r["route"], N: n, Expect: r["expect"], After: r["after"], Note: r["note"]}
		if r["settle"] != "" {
			ms, err := strconv.Atoi(r["settle"])
			if err != nil || ms < 0 || ms > 20000 {
				return nil, fmt.Errorf("%s: settle %q: want milliseconds, 0 to 20000", where, r["settle"])
			}
			st.Settle = time.Duration(ms) * time.Millisecond
		}
		for _, tok := range strings.Fields(r["press"]) {
			base, rep, hasRep := strings.Cut(tok, "*")
			k := 1
			if hasRep {
				if k, err = strconv.Atoi(rep); err != nil || k < 1 || k > 14 {
					return nil, fmt.Errorf("%s: press %q: want NAME*N with N 1 to 14", where, tok)
				}
			}
			for j := 0; j < k; j++ {
				st.Press = append(st.Press, base)
			}
		}
		out[st.Route] = append(out[st.Route], st)
	}
	for k, v := range out {
		sort.Slice(v, func(a, b int) bool { return v[a].N < v[b].N })
		for i, s := range v {
			if s.N != i+1 {
				return nil, fmt.Errorf("data/menus.tsv route %q: steps must be numbered 1, 2, 3 ... (found %d at position %d)", k, s.N, i+1)
			}
		}
	}
	return out, nil
}

func loadMenus() (map[string][]MenuStep, error) {
	rows, err := loadDataTSV("menus.tsv")
	if err != nil {
		return nil, err
	}
	return parseMenus(rows)
}

func routeNames(m map[string][]MenuStep) []string {
	var n []string
	for k := range m {
		n = append(n, k)
	}
	sort.Strings(n)
	return n
}

// MenuLog is what one step did.
type MenuLog struct {
	Route   string `json:"route"`
	Step    int    `json:"step"`
	Press   string `json:"press"`
	Before  string `json:"screen_before"`
	After   string `json:"screen_after"`
	Look    string `json:"look,omitempty"`
	Retried bool   `json:"retried,omitempty"`
}

// MenuFail is a walk that stopped: where, what was found, and the picture saved at that moment.
type MenuFail struct {
	Route string
	Step  int
	Want  string
	Found string
	Look  string
	Why   string
}

func (e *MenuFail) Error() string {
	m := fmt.Sprintf("menu route %q step %d: %s (wanted screen %q, found %q)", e.Route, e.Step, e.Why, e.Want, e.Found)
	if e.Look != "" {
		m += "; picture of it: " + e.Look
	}
	if e.Why == "not on the screen the step starts from" {
		m += ". Next: xbx status --screen shows where the console is; from the main menu retry the route, from anywhere else xbx launch first (then xbx menu to confirm the_main_menu)"
	} else {
		m += ". Next: open the picture and compare it with the wanted screen; if the screen id did not change the press was dropped: xbx step A (or the right button) and look, then retry the route; if the console restarted the owner relaunched it: xbx status shows the build"
	}
	return m
}

// WalkMenu runs the steps with presses and screen checks. look saves a tiny picture after each step.
func (s *Session) WalkMenu(pm PadMap, ticket string, steps []MenuStep, look bool, logf func(MenuLog)) ([]MenuLog, error) {
	cfg, err := s.driveCfg()
	if err != nil {
		return nil, err
	}
	wait, err := s.Timings.Millis("screen_wait_ms")
	if err != nil {
		return nil, err
	}
	poll, err := s.Timings.Millis("screen_poll_ms")
	if err != nil {
		return nil, err
	}
	settle, err := s.Timings.Millis("menu_after_press_ms")
	if err != nil {
		return nil, err
	}
	gap, err := s.Timings.Int("menu_gap_frames")
	if err != nil {
		return nil, err
	}
	var logs []MenuLog
	snap := func(label string) string {
		r, err := s.Step(pm, ticket, StepOpts{Size: "tiny", Label: label, Wait: 0})
		if err != nil || r.Shot == nil {
			return ""
		}
		return r.Shot.Path
	}
	for _, st := range steps {
		before := ""
		if st.Expect != "" {
			sc, ok, err := s.WaitScreen(st.Expect, wait, poll)
			if err != nil {
				return logs, err
			}
			before = sc.ID
			if !ok {
				return logs, &MenuFail{st.Route, st.N, st.Expect, sc.ID, snap(fmt.Sprintf("menufail_%s_%d", st.Route, st.N)), "not on the screen the step starts from"}
			}
		}
		var seq []PadState
		for _, p := range st.Press {
			seq = append(seq, PadState{Buttons: splitButtons(p)})
		}
		if len(seq) > 0 {
			if _, err := s.PressSeq(pm, ticket, 0, seq, cfg.PressHold, gap, "", 0); err != nil {
				return logs, err
			}
			time.Sleep(settle)
		}
		l := MenuLog{Route: st.Route, Step: st.N, Press: strings.Join(st.Press, " "), Before: before}
		if st.After != "" {
			sc, ok, err := s.WaitScreen(st.After, wait, poll)
			if err != nil {
				return logs, err
			}
			l.After = sc.ID
			if !ok && st.Expect != "" && sc.ID == st.Expect && len(seq) > 0 { // the press was not taken (the first input after a boot is): once more
				if _, err := s.PressSeq(pm, ticket, 0, seq, cfg.PressHold, gap, "", 0); err != nil {
					return logs, err
				}
				time.Sleep(settle)
				l.Retried = true
				if sc, ok, err = s.WaitScreen(st.After, wait, poll); err != nil {
					return logs, err
				}
				l.After = sc.ID
			}
			if !ok {
				return logs, &MenuFail{st.Route, st.N, st.After, sc.ID, snap(fmt.Sprintf("menufail_%s_%d", st.Route, st.N)), "the screen did not change as expected after the press"}
			}
		}
		if st.Settle > 0 {
			time.Sleep(st.Settle)
		}
		if look {
			l.Look = snap(fmt.Sprintf("menu_%s_%d", st.Route, st.N))
		}
		logs = append(logs, l)
		if logf != nil {
			logf(l)
		}
	}
	return logs, nil
}
