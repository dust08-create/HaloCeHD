package main

import (
	"cmp"
	"context"
	"errors"
	"fmt"
	"go/ast"
	"go/parser"
	"go/token"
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
// covered may not fall below main's unless the owner approved the drop (`valve cover/DIR TOKEN`): main's value is
// `cover/<dir>` in H7_STATE/values.tsv (tenths of a percent), written by `h7 merge` from the notes of the gotest row. The
// numbers come from the `go test -cover` run `gotest` does anyway.

var (
	coverRe     = regexp.MustCompile(`(?m)^(?:ok|FAIL)?\s*halo720/(\S+)\s.*?coverage: (\d+)\.(\d)% of statements`)
	coverNoteRe = regexp.MustCompile(`^(tools/\S+) (\d+)\.(\d)% `)
)

// ownerLine is the approval line for key (the ticket and what is approved are in the token) and whether the approvals text holds it.
func ownerLine(approvals, ticket, key, what string) (string, bool) {
	line := "valve " + key + " " + ratchet.Token(ticket+"\t"+key, what)
	return line, strings.Contains(strings.ToLower(approvals), line)
}

// checkIDs adds the IDs of the registerCheck(&Check{ID: "..."}) calls of a Go source: a comment or a string is no call.
func checkIDs(src string, into map[string]bool) error {
	f, err := parser.ParseFile(token.NewFileSet(), "", src, 0)
	if err != nil {
		return err
	}
	ast.Inspect(f, func(n ast.Node) bool {
		if c, ok := n.(*ast.CallExpr); ok && fmt.Sprint(c.Fun) == "registerCheck" && len(c.Args) == 1 {
			if u, ok := c.Args[0].(*ast.UnaryExpr); ok {
				if cl, ok := u.X.(*ast.CompositeLit); ok {
					for _, el := range cl.Elts {
						if kv, ok := el.(*ast.KeyValueExpr); ok && fmt.Sprint(kv.Key) == "ID" {
							if lit, ok := kv.Value.(*ast.BasicLit); ok {
								id, _ := strconv.Unquote(lit.Value)
								into[id] = true
							}
						}
					}
				}
			}
		}
		return true
	})
	return nil
}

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

// judgeCover fails every package whose head coverage is below its recorded base, unless the owner approved that value.
func judgeCover(head, base map[string]int64, approvals, ticket string) (fs []Finding) {
	for _, d := range slices.Sorted(maps.Keys(head)) {
		if b, ok := base["cover/"+d]; ok && head[d] < b {
			if line, ok := ownerLine(approvals, ticket, "cover/"+d, pct(head[d])); !ok {
				fs = append(fs, Finding{File: d, Rule: "cover", Msg: fmt.Sprintf("statement coverage of %s fell from %s (main) to %s", d, pct(b), pct(head[d])),
					Fix: "a deleted test or untested new code: restore or add tests until `go test -cover ./" + d + "` reads " + pct(b) + " again, or ask the owner for: " + line})
			}
		}
	}
	return
}

// judgeRemoved fails every check ID of base that head lacks, unless it expired or the owner approved it.
func judgeRemoved(base, head, expired map[string]bool, approvals, ticket string) (fs []Finding) {
	for _, id := range slices.Sorted(maps.Keys(base)) {
		if line, ok := ownerLine(approvals, ticket, "check/"+id, ""); !head[id] && !expired[id] && !ok {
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
		if old := cmp.Or(c.Old, c.Path); isSrc(old) {
			t, ok, err := mergeBaseText(ctx, e, old)
			if ok {
				err = errors.Join(err, checkIDs(t, base))
			}
			if err != nil {
				return nil, err
			}
		}
		if isSrc(c.Path) && c.Status != 'D' {
			b, err := e.Read(ctx, c.Path)
			if err = errors.Join(err, checkIDs(string(b), head)); err != nil {
				return nil, err
			}
		}
	}
	expired := expiredChecks()
	for _, c := range checks {
		if c.Core {
			delete(expired, c.ID)
		}
	}
	approvals, _ := os.ReadFile(filepath.Join(stateDir(), "owner.tsv"))
	ticket := runTicket(ctx, e)
	fs := judgeRemoved(base, head, expired, string(approvals), ticket)
	vals := readValues()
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
			main = pct(b)
		}
		e.Note("gotest", "%s %s (main %s)", d, pct(n), main)
	}
	return append(fs, judgeCover(cv, vals, string(approvals), ticket)...), nil
}
