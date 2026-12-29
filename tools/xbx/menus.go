package main

import (
	"maps"
	"slices"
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
	Press  xss
	After  string
	Note   string
	Settle xdur // extra pause once the After screen is up (a screen that slides in ignores input for a while)
}

func parseMenus(rows []xmss) (_r0 map[string][]MenuStep, err error) {
	defer catch(&err)
	out := map[string][]MenuStep{}
	for i, r := range rows {
		where := xsp("data/menus.tsv row %d", i+1)
		n, err := xatoi(r["step"])
		if r["route"] == "" || err != nil || n < 1 {
			bail("%s: route and a step number from 1 are required", where)
		}
		st := MenuStep{Route: r["route"], N: n, Expect: r["expect"], After: r["after"], Note: r["note"]}
		if r["settle"] != "" {
			ms, err := xatoi(r["settle"])
			if err != nil || ms < 0 || ms > 20000 {
				bail("%s: settle %q: want milliseconds, 0 to 20000", where, r["settle"])
			}
			st.Settle = xdur(ms) * xms
		}
		for _, tok := range xfields(r["press"]) {
			base, rep, hasRep := xcut(tok, "*")
			k := 1
			if hasRep {
				if k, err = xatoi(rep); err != nil || k < 1 || k > 14 {
					bail("%s: press %q: want NAME*N with N 1 to 14", where, tok)
				}
			}
			for range k {
				st.Press = append(st.Press, base)
			}
		}
		out[st.Route] = append(out[st.Route], st)
	}
	for k, v := range out {
		slices.SortFunc(v, func(a, b MenuStep) int { return a.N - b.N })
		for i, s := range v {
			if s.N != i+1 {
				bail("data/menus.tsv route %q: steps must be numbered 1, 2, 3 ... (found %d at position %d)", k, s.N, i+1)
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

func routeNames(m map[string][]MenuStep) xss { return slices.Sorted(maps.Keys(m)) }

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
	m := xsp("menu route %q step %d: %s (wanted screen %q, found %q)", e.Route, e.Step, e.Why, e.Want, e.Found)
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

func (s *Session) WalkMenu(pm PadMap, ticket string, steps []MenuStep, look bool, logf func(MenuLog)) (logs []MenuLog, err error) {
	defer catch(&err)
	cfg, in := try(s.driveCfg()), try(s.Timings.Ints("screen_wait_ms screen_poll_ms menu_after_press_ms menu_gap_frames"))
	wait, poll, settle, gap := xdur(in[0])*xms, xdur(in[1])*xms, xdur(in[2])*xms, in[3]
	snap := func(label string) string {
		if r, e := s.Step(pm, ticket, StepOpts{Size: "tiny", Label: label}); e == nil && r.Shot != nil {
			return r.Shot.Path
		}
		return ""
	}
	for _, st := range steps {
		before := ""
		if st.Expect != "" {
			sc, ok := try2(s.WaitScreen(st.Expect, wait, poll))
			before = sc.ID
			if !ok {
				return logs, &MenuFail{st.Route, st.N, st.Expect, sc.ID, snap(xsp("menufail_%s_%d", st.Route, st.N)), "not on the screen the step starts from"}
			}
		}
		var seq []PadState
		for _, p := range st.Press {
			seq = append(seq, PadState{Buttons: splitButtons(p)})
		}
		press := func() {
			try(s.PressSeq(pm, ticket, 0, seq, cfg.PressHold, gap, "", 0))
			xslp(settle)
		}
		if len(seq) > 0 {
			press()
		}
		l := MenuLog{Route: st.Route, Step: st.N, Press: xjoin(st.Press, " "), Before: before}
		if st.After != "" {
			sc, ok := try2(s.WaitScreen(st.After, wait, poll))
			if !ok && st.Expect != "" && sc.ID == st.Expect && len(seq) > 0 {
				press()
				l.Retried = true
				sc, ok = try2(s.WaitScreen(st.After, wait, poll))
			}
			l.After = sc.ID
			if !ok {
				return logs, &MenuFail{st.Route, st.N, st.After, sc.ID, snap(xsp("menufail_%s_%d", st.Route, st.N)), "the screen did not change as expected after the press"}
			}
		}
		if st.Settle > 0 {
			xslp(st.Settle)
		}
		if look {
			l.Look = snap(xsp("menu_%s_%d", st.Route, st.N))
		}
		logs = append(logs, l)
		if logf != nil {
			logf(l)
		}
	}
	return
}
