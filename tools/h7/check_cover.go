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

// Paying a ratchet fee by deleting checks or tests is blocked here (#923, #866 hole 9); `gotest` calls coverFindings after a
// passing run. A registerCheck ID of the merge base that head lacks FAILs unless the check expired (D-proc-290) or the owner
// approved it for this ticket (`valve check/ID TOKEN`, printed in the Fix). Statement coverage of each package the run
// covered may not fall below main's: main's value is `cover/<dir>` in H7_STATE/values.tsv (tenths of a percent), written by
// `h7 merge` from the notes of the gotest row. The numbers come from the `go test -cover` run `gotest` does anyway.

var (
	coverRe     = regexp.MustCompile(`(?m)^(?:ok|FAIL)?\s*halo720/(\S+)\s.*?coverage: (\d+)\.(\d)% of statements`)
	coverNoteRe = regexp.MustCompile(`^(tools/\S+) (\d+)\.(\d)% `)
	regIDRe     = regexp.MustCompile(`registerCheck\(&Check\{\s*ID:\s*"([^"]+)"`)
)

// parseCover reads `go test -cover` output: tenths of a percent by package dir.
func parseCover(out []byte) map[string]int64 {
	m := map[string]int64{}
	for _, x := range coverRe.FindAllSubmatch(out, -1) {
		m[string(x[1])], _ = strconv.ParseInt(string(x[2])+string(x[3]), 10, 64)
	}
	return m
}

// coverValues is what `h7 merge` records as main's coverage: the gotest row's notes "tools/h7 80.1% (main ...)".
func coverValues(rep *Report) map[string]int64 {
	v := map[string]int64{}
	for _, c := range rep.Checks {
		for _, l := range c.Info {
			if m := coverNoteRe.FindStringSubmatch(l); c.ID == "gotest" && m != nil {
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
				Fix: "a deleted test or untested new code: restore or add tests until `go test -cover ./" + d + "` reads " + pct(b) + " again"})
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

// coverFindings judges the removed checks and the coverage cv of a passing `go test -cover` run; it notes each package's value.
func coverFindings(ctx context.Context, e *Env, cv map[string]int64) ([]Finding, error) {
	isSrc := func(p string) bool {
		return path.Dir(p) == "tools/h7" && strings.HasSuffix(p, ".go") && !strings.HasSuffix(p, "_test.go")
	}
	base, head := map[string]bool{}, map[string]bool{}
	for _, c := range e.Changes {
		old, text := cmp.Or(c.Old, c.Path), ""
		if isSrc(old) {
			t, _, err := mergeBaseText(ctx, e, old)
			if err != nil {
				return nil, err
			}
			for _, m := range regIDRe.FindAllStringSubmatch(t, -1) {
				base[m[1]] = true
			}
		}
		if isSrc(c.Path) && c.Status != 'D' {
			b, err := e.Read(ctx, c.Path)
			if err != nil {
				return nil, err
			}
			text = string(b)
		}
		for _, m := range regIDRe.FindAllStringSubmatch(text, -1) {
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
	br, _ := e.Git(ctx, "rev-parse", "--abbrev-ref", "HEAD")
	ticket := strings.TrimPrefix(cmp.Or(os.Getenv("H7_TICKET"), ticketHere(filepath.Base(e.Root), string(br))), "#")
	fs := judgeRemoved(base, head, expired, string(owner), ticket)
	vals, bv := readValues(), map[string]int64{}
	for _, a := range goTestTargets(e.Changes, false) { // a package that lost its tests prints no line: it holds 0 %
		d := strings.TrimPrefix(a, "./")
		if _, ok := cv[d]; !ok && vals["cover/"+d] > 0 {
			if ls, _ := e.Git(ctx, "ls-tree", "--name-only", "HEAD", d+"/"); strings.Contains(string(ls), ".go") {
				cv[d] = 0
			}
		}
	}
	for d, n := range cv {
		main := "unrecorded"
		if b, ok := vals["cover/"+d]; ok {
			bv[d], main = b, pct(b)
		}
		e.Note("gotest", "%s %s (main %s)", d, pct(n), main)
	}
	return append(fs, judgeCover(cv, bv)...), nil
}
