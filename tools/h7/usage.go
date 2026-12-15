package main

import (
	"context"
	"flag"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"time"

	"halo720/tools/ratchet"
)

// usage: what the models cost (#914, D-proc-264, D-proc-291, D-proc-296), in the tokens `h7 hook` counts: input with cache,
// plus output. Not the code size of the tool rows (#915 counts Go tokens there): the row, the file and the command say
// "usage". Rows come from H7_STATE/models.tsv (time, ticket, role, model, input, output, agent), cumulative per agent, so
// the latest row of an agent is the agent; the PM's own rows have role pm and ticket "-". H7_STATE/family.tsv (child,
// parent) sums children into their parent.

const (
	usageKey  = "pm/usage/ticket" // the cap row of targets.tsv: the judged ticket's total against the cap plus its grant
	usageLast = 30                // the cap tightens to 3x the median of this many merged tickets
	usageMin  = 10                // fewer merged tickets with usage: no tightening
)

type usageRow struct {
	when, ticket, role, model, agent string
	n                                int64 // input + output
}

type usage struct {
	rows   []usageRow
	parent map[string]string
}

func init() {
	register(&Cmd{
		Name:  "usage",
		Short: "model usage in tokens: the weekly table, the per-ticket cap (not code size)",
		Usage: "h7 usage [over TICKET]",
		Help: `
Model usage as the hook counts it (input with cache plus output), from H7_STATE/models.tsv, one row per agent (its latest).
No argument: per week, the median usage of a closed top-level ticket, the shares of the week's usage on tickets that touched
src/, on the PM, and wasted (failed runs, tickets closed unmerged), and the tickets with 3 or more review rounds.
over TICKET: prints nothing; exit 1 when the ticket's usage is at or over its cap plus grant (pm_guard refuses an author launch), else 0; 4 when it cannot tell.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			return func(c *Ctx, pos []string) int {
				root, _ := os.Getwd()
				for ; !dirExists(filepath.Join(root, "HaloCeHD")) && filepath.Dir(root) != root; root = filepath.Dir(root) {
				}
				return usageMain(context.Background(), c, mergeRun, root, pos)
			}
		},
	})
}

func readState(name string) string {
	b, _ := os.ReadFile(filepath.Join(stateDir(), name))
	return string(b)
}

// loadUsage reads the state: models.tsv with the latest row of each agent, and family.tsv.
func loadUsage() *usage {
	u, at := &usage{parent: map[string]string{}}, map[string]int{}
	for _, l := range strings.Split(readState("models.tsv"), "\n") {
		f := strings.Split(l, "\t")
		if len(f) < 7 {
			continue
		}
		in, _ := strconv.ParseInt(f[4], 10, 64)
		out, _ := strconv.ParseInt(f[5], 10, 64)
		r := usageRow{f[0], f[1], f[2], f[3], f[6], in + out}
		if i, ok := at[r.agent]; ok {
			u.rows[i] = r
		} else {
			at[r.agent], u.rows = len(u.rows), append(u.rows, r)
		}
	}
	for _, l := range strings.Split(readState("family.tsv"), "\n") {
		if f := strings.Split(l, "\t"); len(f) == 2 {
			u.parent[f[0]] = f[1]
		}
	}
	return u
}

// top is the top-level ticket of t.
func (u *usage) top(t string) string {
	for i := 0; i < 8 && u.parent[t] != ""; i++ {
		t = u.parent[t]
	}
	return t
}

// totals is the usage per top-level ticket.
func (u *usage) totals() map[string]int64 {
	v := map[string]int64{}
	for _, r := range u.rows {
		v[u.top(r.ticket)] += r.n
	}
	return v
}

type landed struct {
	ticket, date string
	src          bool // the merge changed src/
}

var landRe = regexp.MustCompile(`^@(\S+)\t.*/task/(\d+)`)

// landings are the merges of main in a `git log --first-parent -m --name-only --format=@%cs<TAB>%s` (newest first).
func landings(log string) (out []landed) {
	for _, l := range strings.Split(log, "\n") {
		if m := landRe.FindStringSubmatch(l); m != nil {
			out = append(out, landed{m[2], m[1], false})
		} else if strings.HasPrefix(l, "src/") && len(out) > 0 {
			out[len(out)-1].src = true
		}
	}
	return
}

func landLog(git func(...string) ([]byte, error), rev string) []landed {
	b, _ := git("log", "--first-parent", "-m", "--name-only", "-n", "400", "--format=@%cs\t%s", rev)
	return landings(string(b))
}

// caps are the cap rows that tighten themselves (D-proc-296): 3x the median usage of the last merged tickets.
func (u *usage) caps(land []landed) map[string]int64 {
	tot, seen, v := u.totals(), map[string]bool{}, []int64{}
	for _, l := range land {
		if t := u.top(l.ticket); !seen[t] && len(seen) < usageLast {
			seen[t] = true
			if tot[t] > 0 {
				v = append(v, tot[t])
			}
		}
	}
	if slices.Sort(v); len(v) < usageMin {
		return nil
	}
	return map[string]int64{usageKey: 3 * (v[(len(v)-1)/2] + v[len(v)/2]) / 2}
}

// usageOver is whether the usage of the ticket is at or over its cap plus grant, judged by the ratchet like the gate.
func usageOver(u *usage, targets []byte, ticket string, land []landed) (bool, error) {
	rep, err := ratchet.Judge(ratchet.Input{Head: targets, HeadVal: map[string]int64{usageKey: u.totals()[u.top(ticket)]},
		Grants: []byte(readState("granted.tsv")), Ticket: ticket, Caps: u.caps(land)})
	for _, r := range rep.Rows {
		if r.Key == usageKey {
			return r.Head >= r.Allowed, err
		}
	}
	return false, err
}

func usageMain(ctx context.Context, c *Ctx, run func(context.Context, string, string, ...string) (string, error), root string, pos []string) int {
	repo := filepath.Join(root, "HaloCeHD")
	git := func(a ...string) ([]byte, error) { o, err := run(ctx, repo, "git", a...); return []byte(o), err }
	u, land := loadUsage(), landLog(git, "origin/main")
	if len(pos) == 2 && pos[0] == "over" {
		t, err := os.ReadFile(filepath.Join(repo, targetsFile))
		over, err2 := usageOver(u, t, strings.TrimPrefix(pos[1], "#"), land)
		if err != nil || err2 != nil {
			return ExitTool
		}
		return map[bool]int{false: ExitPass, true: ExitFail}[over]
	}
	pm, _ := os.ReadFile(filepath.Join(root, ".claude", "pm", "models.tsv"))
	closed, _ := run(ctx, root, "gh", "issue", "list", "-R", "dust08-create/HaloCeHD", "--state", "closed", "--limit", "1000",
		"--json", "number,stateReason", "--jq", `.[]|select(.stateReason=="NOT_PLANNED")|.number`)
	fmt.Fprint(c.Out, u.weekly(land, string(pm), strings.Fields(closed)))
	return ExitPass
}

func weekOf(date string) string {
	t, _ := time.Parse("2006-01-02", date[:10])
	y, w := t.ISOWeek()
	return fmt.Sprintf("%d-W%02d", y, w)
}

// weekly is the table: a week per line. Tickets count in the week they merged; usage in the week it was recorded.
// pm is the PM's models.tsv (launch and outcome rows), unmerged the tickets closed without a merge.
func (u *usage) weekly(land []landed, pm string, unmerged []string) string {
	type week struct {
		tickets                     []int64
		all, src, pm, waste, rounds int64
	}
	weeks, tot, top, rounds := map[string]*week{}, u.totals(), map[string]bool{}, map[string]int{}
	get := func(d string) *week {
		if weeks[weekOf(d)] == nil {
			weeks[weekOf(d)] = &week{}
		}
		return weeks[weekOf(d)]
	}
	type outcome struct{ when, ticket, role, status string }
	var outs []outcome
	for _, l := range strings.Split(pm, "\n") {
		if f := strings.Split(l, "\t"); len(f) >= 6 && f[1] == "outcome" {
			outs = append(outs, outcome{f[0], f[2], f[3], f[5]})
		} else if len(f) >= 4 && f[1] == "launch" && f[3] == "review" {
			rounds[u.top(f[2])]++
		}
	}
	srcT := map[string]bool{}
	for _, l := range land {
		t := u.top(l.ticket)
		srcT[t] = srcT[t] || l.src
		if !top[t] && tot[t] > 0 { // a ticket without usage rows is not measured
			get(l.date).tickets = append(get(l.date).tickets, tot[t])
		}
		if !top[t] && rounds[t] >= 3 {
			get(l.date).rounds++
		}
		top[t] = true
	}
	for _, r := range u.rows {
		w, t := get(r.when), u.top(r.ticket)
		i := slices.IndexFunc(outs, func(o outcome) bool { return o.ticket == r.ticket && o.role == r.role && o.when >= r.when })
		w.all += r.n
		switch {
		case r.role == "pm":
			w.pm += r.n
		case slices.Contains(unmerged, t) || i >= 0 && outs[i].status == "fail":
			w.waste += r.n
		}
		if srcT[t] {
			w.src += r.n
		}
	}
	var b strings.Builder
	b.WriteString("week\ttickets\tmedian_tokens\tsrc_pct\tpm_pct\twaste_pct\treview3plus\n")
	for _, k := range slices.Sorted(func(y func(string) bool) {
		for k := range weeks {
			y(k)
		}
	}) {
		w, pct := weeks[k], func(n int64, all int64) int64 { return n * 100 / max(all, 1) }
		slices.Sort(w.tickets)
		var med int64
		if n := len(w.tickets); n > 0 {
			med = (w.tickets[(n-1)/2] + w.tickets[n/2]) / 2
		}
		fmt.Fprintf(&b, "%s\t%d\t%d\t%d\t%d\t%d\t%d\n", k, len(w.tickets), med, pct(w.src, w.all), pct(w.pm, w.all), pct(w.waste, w.all), w.rounds)
	}
	return b.String()
}
