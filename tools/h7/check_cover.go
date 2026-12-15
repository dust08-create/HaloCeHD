package main

import (
	"cmp"
	"context"
	"fmt"
	"maps"
	"os"
	"path"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"

	"halo720/tools/ratchet"
)

// cover (#923, #866 hole 9): a ratchet fee is not paid by deleting checks or tests. A registerCheck ID of the merge base
// that head lacks FAILs unless the check expired (50 merge runs without a FAIL, D-proc-290) or the owner approved it for this
// ticket (`valve check/ID TOKEN`, printed in the Fix). Statement coverage of every package `gotest` ran may not fall below
// main's: main's value is `cover/<dir>` in H7_STATE/values.tsv (tenths of a percent, written after each merge from this
// row's notes). The numbers come from the `go test -cover` run `gotest` does anyway (no second run).

func init() {
	registerCheck(&Check{
		ID:     "cover",
		Short:  "no registered check leaves without expiry or owner approval; statement coverage per Go package does not fall below main's",
		Rule:   "#923",
		Inputs: []string{"tools/**/*.go"},
		Core:   true,
		Needs:  "gotest",
		Run:    checkCover,
	})
}

var (
	coverRe     = regexp.MustCompile(`(?m)^(?:ok|FAIL)?\s*halo720/(\S+)\s.*?coverage: (\d+)\.(\d)% of statements`)
	coverNoteRe = regexp.MustCompile(`^(tools/\S+) (\d+)\.(\d)% `)
	regIDRe     = regexp.MustCompile(`registerCheck\(&Check\{\s*ID:\s*"([^"]+)"`)
)

// parseCover reads `go test -cover` output: tenths of a percent by package dir.
func parseCover(out []byte) map[string]int64 {
	m := map[string]int64{}
	for _, x := range coverRe.FindAllSubmatch(out, -1) {
		n, _ := strconv.ParseInt(string(x[2])+string(x[3]), 10, 64)
		m[string(x[1])] = n
	}
	return m
}

// coverValues is what `h7 merge` records as main's coverage: the `cover` row's notes "tools/h7 80.1% (main ...)".
func coverValues(rep *Report) map[string]int64 {
	v := map[string]int64{}
	for _, c := range rep.Checks {
		for _, l := range c.Info {
			if m := coverNoteRe.FindStringSubmatch(l); c.ID == "cover" && m != nil {
				v["cover/"+m[1]], _ = strconv.ParseInt(m[2]+m[3], 10, 64)
			}
		}
	}
	return v
}

func pct(n int64) string { return fmt.Sprintf("%d.%d%%", n/10, n%10) }

// judgeCover fails every package whose head coverage is below its recorded base.
func judgeCover(head, base map[string]int64) (fs []Finding) {
	for _, d := range slices.Sorted(maps.Keys(head)) {
		if b, ok := base[d]; ok && head[d] < b {
			fs = append(fs, Finding{File: d, Rule: "cover", Msg: fmt.Sprintf("statement coverage of %s fell from %s (main) to %s", d, pct(b), pct(head[d])),
				Fix: "a deleted test or untested new code: restore the tests (or add ones for the new code) until `go test -cover ./" + d + "` reads " + pct(b) + " again"})
		}
	}
	return
}

// judgeRemoved fails every check ID of base that head lacks, unless it expired or the owner approved it (owner.tsv text).
func judgeRemoved(base, head, expired map[string]bool, owner, ticket string) (fs []Finding) {
	for _, id := range slices.Sorted(maps.Keys(base)) {
		line := "valve check/" + id + " " + ratchet.Token(ticket+"\tcheck "+id, "")
		if !head[id] && !expired[id] && !strings.Contains(strings.ToLower(owner), line) {
			fs = append(fs, Finding{Rule: "cover", Msg: "check " + id + " left the registry",
				Fix: "a check leaves only by expiry (D-proc-290) or an owner approval for this ticket; ask the owner for: " + line})
		}
	}
	return
}

// checkTicket is the ticket of the run (H7_TICKET, the worktree or branch name, else the one `Closes #N` of the commits).
func checkTicket(ctx context.Context, e *Env) string {
	br, _ := e.Git(ctx, "rev-parse", "--abbrev-ref", "HEAD")
	t := cmp.Or(os.Getenv("H7_TICKET"), ticketHere(filepath.Base(e.Root), string(br)))
	if out, _ := e.Git(ctx, "log", "--format=%B", e.MergeBase+"..HEAD"); t == "" {
		if ms := closesRe.FindAllStringSubmatch(string(out), -1); len(ms) > 0 && ms[0][1] == ms[len(ms)-1][1] {
			t = ms[0][1]
		}
	}
	return strings.TrimPrefix(t, "#")
}

func checkCover(ctx context.Context, e *Env) ([]Finding, error) {
	isSrc := func(p string) bool {
		return path.Dir(p) == "tools/h7" && strings.HasSuffix(p, ".go") && !strings.HasSuffix(p, "_test.go")
	}
	base, head := map[string]bool{}, map[string]bool{}
	for _, c := range e.Changes {
		old := cmp.Or(c.Old, c.Path)
		if isSrc(old) {
			t, _, err := mergeBaseText(ctx, e, old)
			if err != nil {
				return nil, err
			}
			for _, m := range regIDRe.FindAllStringSubmatch(t, -1) {
				base[m[1]] = true
			}
		}
		if c.Status == 'D' || !isSrc(c.Path) {
			continue
		}
		b, err := e.Read(ctx, c.Path)
		if err != nil {
			return nil, err
		}
		for _, m := range regIDRe.FindAllStringSubmatch(string(b), -1) {
			head[m[1]] = true
		}
	}
	expired := expiredChecks()
	for _, c := range checks {
		if c.Core {
			delete(expired, c.ID)
		}
	}
	owner, _ := os.ReadFile(filepath.Join(stateDir(), "owner.tsv"))
	fs := judgeRemoved(base, head, expired, string(owner), checkTicket(ctx, e))
	cv := e.cover.Load()
	if cv == nil {
		return fs, nil
	}
	vals, hv := readValues(), maps.Clone(*cv)
	for _, a := range goTestTargets(e.Changes, false) { // a package that lost its tests prints no line: it holds 0 %
		d := strings.TrimPrefix(a, "./")
		if _, ok := hv[d]; !ok && vals["cover/"+d] > 0 {
			if ls, _ := e.Git(ctx, "ls-tree", "--name-only", "HEAD", d+"/"); strings.Contains(string(ls), ".go") {
				hv[d] = 0
			}
		}
	}
	bv := map[string]int64{}
	for d, n := range hv {
		b, ok := vals["cover/"+d]
		main := "unrecorded"
		if ok {
			bv[d], main = b, pct(b)
		}
		e.Note("cover", "%s %s (main %s)", d, pct(n), main)
	}
	return append(fs, judgeCover(hv, bv)...), nil
}
