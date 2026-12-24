// Package ratchet judges measured things against targets.tsv: a pure core, callers pass bytes and maps.
package ratchet

import (
	"cmp"
	"crypto/sha256"
	"fmt"
	"maps"
	"math"
	"regexp"
	"slices"
	"sort"
	"strconv"
	"strings"
)

type Row struct {
	Key, Measure, Rule, Param, Band, Grow, State, Note string
}

type Input struct {
	Head, Base       []byte
	HeadVal, BaseVal map[string]int64
	Added            map[string]int64
	Steps            map[string]float64 // per-row adaptive step override (step/<key> from values.tsv)
	Paid             map[string]string  // keys whose step fee is paid by a verified Pareto win (#965)
	ParentIssue      string             // tracked parent issue ID for issue-scoped settlement
	IssueSlice       bool               // accumulate step/budget delta onto ParentIssue instead of charging fee
	IssueSettle      bool               // settle ParentIssue cumulative delta against step + bank on close
	PerfCredit       map[string]int64   // verified hardware perf wins (>=0.50ms): step count credited to <key>/bank
	BugIssue         bool               // bug fix: skip 1% fee, enforce <= 0 growth (growth draws bank, savings credit bank)
	Grants           []byte
	Ticket           string
	Approvals        []byte
	Unchanged        []string // key prefixes whose inputs did not change: rows under them are neither judged nor listed
}

type Result struct {
	Key         string  `json:"key"`
	State       string  `json:"state"`
	Verdict     string  `json:"verdict"`
	Base        int64   `json:"base"`
	Head        int64   `json:"head"`
	Allowed     int64   `json:"allowed"`
	Grant       int64   `json:"grant"`
	Over        bool    `json:"over"`
	Touched     bool    `json:"touched"`                // the change touched the row; its counter under Touches+key is written by h7 merge (#917)
	Measured    bool    `json:"measured,omitempty"`     // head value was present in HeadVal
	Step        float64 `json:"step,omitempty"`         // effective step % before backoff (for h7 merge halving)
	DefaultStep float64 `json:"default_step,omitempty"` // targets.tsv step % (for h7 merge reset on grant)
	Backoff     bool    `json:"backoff,omitempty"`      // owner backoff active on this row
	HasBand     bool    `json:"has_band,omitempty"`     // row has a non-zero noise band (best/<key> tracked)
	Paid        string  `json:"paid,omitempty"`         // non-empty when step fee was waived by a Pareto win (#965)
	Bank        int64   `json:"bank,omitempty"`         // banked-shrinkage delta on merge: +earn / -spend, balance at <key>/bank in values.tsv
	IssueDelta  int64   `json:"issue_delta,omitempty"`  // delta to add to issue/<ParentIssue>/<key> in values.tsv
	MissingCum  bool    `json:"missing_cum,omitempty"`  // settleMode failed closed: missing issue/<ParentIssue>/<key> ledger
	Kids        string  `json:"kids"`                   // FAIL rows: the five leaf keys under this one that grew most, then the biggest
}

type Loosening struct {
	Key      string `json:"key"`
	Token    string `json:"token"`
	Approved bool   `json:"approved"`
}

type Report struct {
	Verdict     string         `json:"verdict"`
	Rows        []Result       `json:"rows"`
	Loosenings  []Loosening    `json:"loosenings"`
	BadGrants   []string       `json:"bad_grants"`
	States      map[string]int `json:"states"`  // file rows by state
	Expired     []string       `json:"expired"` // floor rows judged as on this touch, each with the approval line that keeps it
	ParentIssue string         `json:"parent_issue,omitempty"`
	IssueSettle bool           `json:"issue_settle,omitempty"`
}

// Touches, Best, and StepPrefix are key prefixes in values.tsv.
const (
	Touches     = "ratchet/touches/"
	Best        = "best/"
	StepPrefix  = "step/"
	IssuePrefix = "issue/"
)

// HalveStep halves an adaptive step percentage; values below 0.1 snap to 0.
func HalveStep(s float64) float64 {
	if s /= 2; s < 0.1 {
		return 0
	}
	return s
}

var segRe = regexp.MustCompile(`^[A-Za-z0-9_.:-]+$`)

// parseBand returns the kind ('%' percent, '#' absolute, 0 none) and the number of a band field.
func parseBand(s string) (byte, int64, bool) {
	if s == "-" {
		return 0, 0, true
	}
	kind := byte('#')
	if t, ok := strings.CutSuffix(s, "%"); ok {
		s, kind = t, '%'
	}
	n, err := strconv.ParseInt(s, 10, 64)
	return kind, n, err == nil && n >= 0 && s[0] != '+'
}

func (r Row) check() error {
	segs := strings.Split(r.Key, "/")
	for i, s := range segs {
		if !segRe.MatchString(s) && !(s == "*" && i == len(segs)-1) {
			return fmt.Errorf("bad key %q", r.Key)
		}
	}
	n, err := strconv.ParseInt(r.Param, 10, 64)
	f, ferr := strconv.ParseFloat(r.Param, 64)
	switch {
	case r.Measure == "":
		return fmt.Errorf("empty measure")
	case r.Rule == "cap" && (err != nil || n < 0),
		r.Rule == "step" && (ferr != nil || math.IsNaN(f) || math.IsInf(f, 0) || f < 0 || f > 100),
		r.Rule == "lock" && r.Param != "-":
		return fmt.Errorf("bad param %q for rule %s", r.Param, r.Rule)
	case r.Rule != "cap" && r.Rule != "step" && r.Rule != "lock":
		return fmt.Errorf("unknown rule %q", r.Rule)
	}
	if _, _, ok := parseBand(r.Band); !ok {
		return fmt.Errorf("bad band %q", r.Band)
	}
	if r.Grow != "none" && r.Grow != "budget" {
		return fmt.Errorf("bad grow %q", r.Grow)
	}
	switch r.State {
	case "report", "on", "floor", "valve":
		return nil
	}
	return fmt.Errorf("unknown state %q", r.State)
}

// ParseTargets reads the rows of a targets.tsv.
func ParseTargets(b []byte) ([]Row, error) {
	var rows []Row
	seen := map[string]bool{}
	head := false
	for i, l := range strings.Split(string(b), "\n") {
		if strings.TrimSpace(l) == "" || l[0] == '#' {
			continue
		}
		if !head {
			if l != "key\tmeasure\trule\tparam\tband\tgrow\tstate\tnote" {
				return nil, fmt.Errorf("line %d: bad header", i+1)
			}
			head = true
			continue
		}
		f := strings.SplitN(l, "\t", 8)
		if len(f) < 8 {
			return nil, fmt.Errorf("line %d: want 8 fields", i+1)
		}
		r := Row{f[0], f[1], f[2], f[3], f[4], f[5], f[6], f[7]}
		if err := r.check(); err != nil {
			return nil, fmt.Errorf("line %d: %v", i+1, err)
		}
		if seen[r.Key] {
			return nil, fmt.Errorf("line %d: duplicate key %s", i+1, r.Key)
		}
		seen[r.Key] = true
		rows = append(rows, r)
	}
	if !head {
		return nil, fmt.Errorf("line 1: bad header")
	}
	return rows, nil
}

func (r Row) text() string {
	return strings.Join([]string{r.Key, r.Measure, r.Rule, r.Param, r.Band, r.Grow, r.State, r.Note}, "\t")
}

func Token(o, n string) string { return fmt.Sprintf("%x", sha256.Sum256([]byte(o+"\n"+n)))[:8] }

func abs64(x int64) int64 {
	if x < 0 {
		return -x
	}
	return x
}
func atoi(s string) int64   { n, _ := strconv.ParseInt(s, 10, 64); return n }
func atof(s string) float64 { f, _ := strconv.ParseFloat(s, 64); return f }

// hasBackoff reports whether approvals (lowercased) contains a standalone "backoff <key>" line.
func hasBackoff(appr, key string) bool {
	for _, l := range strings.Split(appr, "\n") {
		if strings.Join(strings.Fields(l), " ") == "backoff "+strings.ToLower(key) {
			return true
		}
	}
	return false
}

// loosens reports whether the change from o to n needs the owner.
func loosens(o, n Row) bool {
	ruleLoosen := o.Rule != n.Rule && !(o.Rule == "lock" && n.Rule == "step")
	if o.Measure != n.Measure || ruleLoosen || o.Grow != n.Grow && n.Grow != "none" ||
		o.Rule == "cap" && atoi(n.Param) > atoi(o.Param) || o.Rule == "step" && atof(n.Param) < atof(o.Param) {
		return true
	}
	ko, vo, _ := parseBand(o.Band)
	kn, vn, _ := parseBand(n.Band)
	return ko != kn && ko != 0 && kn != 0 || vn > vo ||
		strings.Contains(" on>report on>floor report>floor floor>report valve>on valve>report valve>floor ", " "+o.State+">"+n.State+" ")
}

func Judge(in Input) (Report, error) {
	head, err := ParseTargets(in.Head)
	var base []Row
	if in.Base != nil && err == nil {
		base, err = ParseTargets(in.Base)
	}
	if err != nil {
		return Report{}, err
	}
	headBy, jobs := map[string]Row{}, map[string]Row{}
	for _, r := range head {
		headBy[r.Key] = r
		if !strings.HasSuffix(r.Key, "/*") {
			jobs[r.Key] = r
		}
	}
	resolve := func(k string) (Row, bool) { // exact row, else the /* row of its parent
		if r, ok := headBy[k]; ok {
			return r, true
		}
		r, ok := headBy[k[:max(0, strings.LastIndex(k, "/"))]+"/*"]
		return r, ok
	}
	rep := Report{Verdict: "PASS", States: map[string]int{}, ParentIssue: in.ParentIssue, IssueSettle: in.IssueSettle}
	for _, r := range head {
		rep.States[r.State]++
	}

	grants, seenG := map[string]int64{}, map[string]bool{}
	for _, l := range slices.Backward(strings.Split(string(in.Grants), "\n")) { // the latest row of a ticket and key wins
		f := strings.Split(l, "\t")
		if len(f) < 4 || f[1] != in.Ticket || seenG[f[2]] {
			continue
		}
		key := f[2]
		seenG[key] = true
		amt, e := strconv.ParseInt(f[3], 10, 64)
		r, ok := resolve(key)
		bad := e != nil || amt <= 0 || strings.Contains(key, "*") || !ok || r.Grow != "budget" ||
			slices.ContainsFunc(head, func(h Row) bool { return strings.HasPrefix(h.Key, key+"/") })
		if bad {
			rep.BadGrants = append(rep.BadGrants, key)
		} else {
			grants[key] = amt
		}
	}

	appr := strings.ToLower(string(in.Approvals))
	parentHasLedger := false
	if in.ParentIssue != "" {
		pfx := IssuePrefix + in.ParentIssue + "/"
		for k := range in.BaseVal {
			if strings.HasPrefix(k, pfx) {
				parentHasLedger = true
				break
			}
		}
	}
	for _, m := range []map[string]int64{in.HeadVal, in.BaseVal, in.Added} {
		for k := range m {
			if r, ok := resolve(k); ok && !strings.HasSuffix(k, "/bank") && !strings.HasPrefix(k, IssuePrefix) { // bank & issue ledgers are state
				jobs[k] = r
			}
		}
	}
	for k, r := range jobs {
		b, a := in.BaseVal[k], in.Added[k]
		h, hok := in.HeadVal[k]
		if slices.ContainsFunc(in.Unchanged, func(p string) bool { return strings.HasPrefix(k, p) }) {
			_, hasL := in.BaseVal[IssuePrefix+in.ParentIssue+"/"+k]
			if !(in.IssueSettle && in.ParentIssue != "" && hasL) {
				continue
			}
			if b > 0 {
				h, hok = b, true
			}
		}
		st := r.State
		if n := in.BaseVal[Touches+r.Key]; st == "floor" && a > 0 && n > 0 && n%20 == 0 { // every 20th touch the floor lapses unless re-confirmed
			tok := Token(fmt.Sprint(in.Ticket, "\ttouch", n), r.text())
			if st = "on"; strings.Contains(appr, "valve "+strings.ToLower(r.Key)+" "+tok) {
				st = "floor"
			} else {
				rep.Expired = append(rep.Expired, "floor lapsed, keep it with: valve "+r.Key+" "+tok)
			}
		}
		x := Result{Key: k, State: st, Base: b, Head: h, Touched: a > 0, Measured: hok}
		for g, n := range grants {
			if r.Grow == "budget" && (g == k || strings.HasPrefix(g, k+"/")) {
				x.Grant += n
			}
		}
		kind, band, _ := parseBand(r.Band)
		x.HasBand = kind != 0 && band > 0
		anchor := b
		if best := in.BaseVal[Best+k]; x.HasBand && best > 0 && best < anchor {
			anchor = best
		}
		if kind == '%' {
			band = (anchor*band + 99) / 100
		}
		due := int64(0)
		if r.Rule == "step" {
			x.DefaultStep = atof(r.Param)
			eff := x.DefaultStep
			if s, ok := in.Steps[k]; ok {
				eff = s
			} else if s, ok := in.Steps[r.Key]; ok {
				eff = s
			}
			x.Step = eff
			x.Backoff = hasBackoff(appr, k) || (r.Key != k && hasBackoff(appr, r.Key))
			x.Paid = in.Paid[k]
			enf := r.Grow == "budget" && st == "on"
			bugMode := enf && in.BugIssue && in.ParentIssue == ""
			sliceMode := enf && in.IssueSlice && in.ParentIssue != "" && !in.IssueSettle
			settleMode := enf && in.IssueSettle && in.ParentIssue != ""
			effH, effA, bal, hasCum := h, a, in.BaseVal[k+"/bank"], false
			if sliceMode {
				x.IssueDelta = h - b
			} else if settleMode {
				if cum, ok := in.BaseVal[IssuePrefix+in.ParentIssue+"/"+k]; ok {
					hasCum = true
					cum += h - b
					effH, effA = anchor+cum, max(a, abs64(cum))
				} else if !parentHasLedger && (a > 0 || h != b) {
					x.MissingCum = true
				}
			}
			stepAmt := int64(math.Ceil(float64(anchor)*eff/100 - 1e-9))
			if !bugMode && !sliceMode && !x.MissingCum && !x.Backoff && x.Paid == "" && eff > 0 && (st == "on" || st == "report") && (effA > 0 || hasCum) {
				due = stepAmt
				if !hasCum {
					due = min(due, effA)
				}
			}
			// Banked shrinkage: an enforced (on, budget) step row banks surplus past its fee, capped at
			// two steps; a later non-growing PR short of its fee spends the bank. Bug fixes enforce <= 0.
			if bugMode && hok && eff > 0 {
				x.Bank = max(0, min(anchor-effH, 2*stepAmt-bal))
				if need := effH - anchor - x.Grant - band; need > 0 && need <= bal {
					x.Bank = -need
				}
			} else if enf && hok && due > 0 {
				x.Bank = max(0, min(anchor-due-effH, 2*due-bal))
				if need := effH - anchor + due - x.Grant - band; need > 0 && effH <= anchor && need <= bal {
					x.Bank = -need
				}
			}
			if pc := in.PerfCredit[k]; pc > 0 && enf && eff > 0 && !x.MissingCum && !sliceMode {
				x.Bank = max(x.Bank, min(pc*stepAmt, 2*stepAmt-bal))
			}
			if hasCum {
				h, x.Head = effH, effH
			}
		} else if r.Rule == "lock" && r.Grow == "budget" && st == "on" {
			x.Paid = in.Paid[k]
			bal, step := in.BaseVal[k+"/bank"], max(1, (anchor+99)/100)
			room := max(0, 2*step-bal)
			sliceMode := !in.BugIssue && in.IssueSlice && in.ParentIssue != "" && !in.IssueSettle
			settleMode := !in.BugIssue && in.IssueSettle && in.ParentIssue != ""
			effH := h
			if sliceMode {
				x.IssueDelta = h - b
			} else if settleMode {
				if cum, ok := in.BaseVal[IssuePrefix+in.ParentIssue+"/"+k]; ok {
					effH = anchor + cum + (h - b)
					h, x.Head = effH, effH
				} else if !parentHasLedger && (a > 0 || h != b) {
					x.MissingCum = true
				}
			}
			cred := min(max(0, in.PerfCredit[k])*step, room)
			if !sliceMode && !x.MissingCum && hok {
				if (a > 0 || settleMode) && x.Grant == 0 && x.Paid == "" && anchor > effH {
					x.Bank = min(anchor-effH, room)
				}
				if need := effH - anchor - x.Grant - band; need > 0 {
					due -= min(need, cred)
					if need <= bal+cred {
						x.Bank = cred - need
					}
				} else if cred > 0 {
					x.Bank = max(x.Bank, cred)
				}
			}
		}
		x.Allowed = anchor - due + x.Grant + band
		if r.Rule == "cap" {
			x.Allowed = atoi(r.Param) + x.Grant + band
		}
		switch {
		case !hok && r.Key == k && st != "report":
			x.Verdict = "UNMEASURED"
		case st == "report":
			x.Verdict, x.Over = "REPORT", h > x.Allowed
		case st == "valve":
			x.Verdict = "PASS"
			if a > 0 || h != b {
				x.Verdict = "VALVE"
			}
		default:
			x.Verdict = "PASS"
			deferSlice := !in.BugIssue && in.IssueSlice && in.ParentIssue != "" && !in.IssueSettle && (r.Rule == "step" || r.Rule == "lock") && r.Grow == "budget" && st == "on"
			if x.MissingCum || (!deferSlice && h > x.Allowed && x.Bank >= 0) {
				x.Verdict = "FAIL"
				all := slices.Collect(maps.Keys(in.HeadVal))
				kids := slices.DeleteFunc(slices.Clone(all), func(c string) bool {
					return !strings.HasPrefix(c, k+"/") || slices.ContainsFunc(all, func(o string) bool { return strings.HasPrefix(o, c+"/") })
				})
				slices.SortFunc(kids, func(p, q string) int {
					return cmp.Or(cmp.Compare(in.HeadVal[q]-in.BaseVal[q], in.HeadVal[p]-in.BaseVal[p]),
						cmp.Compare(in.HeadVal[q], in.HeadVal[p]), cmp.Compare(p, q))
				})
				x.Kids = strings.Join(append([]string{""}, kids[:min(5, len(kids))]...), " ")
			}
		}
		if x.Verdict == "FAIL" || x.Verdict == "VALVE" || x.Verdict == "UNMEASURED" {
			rep.Verdict = "FAIL"
		}
		rep.Rows = append(rep.Rows, x)
	}
	sort.Slice(rep.Rows, func(i, j int) bool { return rep.Rows[i].Key < rep.Rows[j].Key })

	rep.Expired = slices.Compact(slices.Sorted(slices.Values(rep.Expired)))
	baseBy := map[string]Row{}
	for _, o := range base {
		baseBy[o.Key] = o
	}
	add := func(key, old, nu string) {
		t := Token(in.Ticket+"\t"+old, nu) // the ticket is in the hash: an approval recorded for one ticket is no good for another
		l := Loosening{key, t, strings.Contains(appr, "valve "+strings.ToLower(key)+" "+t)}
		rep.Loosenings = append(rep.Loosenings, l)
		if !l.Approved {
			rep.Verdict = "FAIL"
		}
	}
	for _, o := range base {
		n, ok := headBy[o.Key]
		if !ok {
			add(o.Key, o.text(), "")
		} else if loosens(o, n) {
			add(o.Key, o.text(), n.text())
		}
	}
	for _, n := range head {
		i := strings.LastIndex(n.Key, "/")
		if _, ok := baseBy[n.Key]; ok || in.Base == nil || i < 0 {
			continue
		}
		// a new exact row shadowing a * row of the base is an edit of that row
		if s, ok := baseBy[n.Key[:i]+"/*"]; ok && loosens(s, n) {
			add(n.Key, s.text(), n.text())
		}
	}
	sort.Slice(rep.Loosenings, func(i, j int) bool { return rep.Loosenings[i].Key < rep.Loosenings[j].Key })
	return rep, nil
}

func (r Report) Line() string {
	n := r.States
	s := []string{fmt.Sprintf("ratchet %s rows=%d on=%d report=%d floor=%d valve=%d",
		r.Verdict, n["on"]+n["report"]+n["floor"]+n["valve"], n["on"], n["report"], n["floor"], n["valve"])}
	for _, x := range r.Rows {
		if x.Head == x.Base && !x.Over && x.Paid == "" && x.Bank == 0 && (x.Verdict == "PASS" || x.Verdict == "REPORT") {
			continue
		}
		t := fmt.Sprintf("%s %d>%d %s", x.Key, x.Base, x.Head, x.Verdict)
		if x.Verdict != "PASS" {
			if x.MissingCum {
				t += " missing=" + IssuePrefix + r.ParentIssue + "/" + x.Key
			} else {
				t += fmt.Sprintf(" allowed=%d", x.Allowed)
				if x.Verdict == "FAIL" {
					t += fmt.Sprintf(" pay=%d%s", x.Head-x.Allowed, x.Kids)
					if x.Paid != "" {
						t += fmt.Sprintf(" (trade: Trade #N: %s +%d)", x.Key, x.Head-x.Allowed)
					}
				}
			}
		}
		if x.Paid != "" {
			t += " paid=" + x.Paid
		}
		if x.Bank < 0 {
			t += fmt.Sprintf(" bank-used=%d", -x.Bank)
		}
		if x.Over {
			t += " over"
		}
		if x.Grant != 0 {
			t += fmt.Sprintf(" grant=%d", x.Grant)
		}
		s = append(s, t)
	}
	for _, l := range r.Loosenings {
		if !l.Approved {
			s = append(s, "loosen "+l.Key+" needs: valve "+l.Key+" "+l.Token)
		}
	}
	s = append(s, r.Expired...)
	for _, g := range r.BadGrants {
		s = append(s, "badgrant "+g)
	}
	return strings.Join(s, " | ")
}

func (r Report) LogLines(time, head, ticket string) []string {
	var out []string
	for _, x := range r.Rows {
		out = append(out, fmt.Sprintf("%s\t%s\t%s\t%s\t%d\t%d\t%d\t%s", time, head, ticket, x.Key, x.Base, x.Head, x.Allowed, x.Verdict))
	}
	return out
}
