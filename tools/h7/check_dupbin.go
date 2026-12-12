package main

import (
	"context"
	"fmt"
	"sort"
	"strconv"
	"strings"
	"time"
)

// dupbin (#752, S6 of #734; port of the object-byte half of git:archive/gate-pre-h7:gate/crates/checks/src/integ/dup.rs, #121): the same code is
// not compiled twice. Two functions of the analysis objects (one section per function, nothing inlined, relocations
// zeroed, string and float constants kept) whose bytes are identical are a finding keyed `dupbin <name>,<name>,...`,
// judged against the shrink-only tests/integ_dupbin_baseline.txt. A group of the same names in several flavours is one
// finding. The source-level half (`dup`, normalised text) is dropped (design #734, row "integ dup + dupbin").

const (
	dupbinBaseline = "tests/integ_dupbin_baseline.txt"
	// dupbinMinFn is the smallest function (bytes of its .text.<name> section) compared. Measured on main (#121): the
	// equal-byte groups are 1, 5 and 12 bytes (`ret`, a one-load getter, an unlink of another list: same bytes, other
	// data) and then 15, 18, 22 and 63; 14 drops the stubs and keeps every group that is code.
	dupbinMinFn = 14
)

func init() {
	registerCheck(&Check{
		ID:     "dupbin",
		Short:  "no two functions compile to the same bytes (analysis objects), against a shrink-only baseline",
		Rule:   "D-arch-18 check 2, #121, #752",
		Inputs: []string{"src/**", dupbinBaseline},
		Budget: 60 * time.Second,
		Run:    checkDupbin,
	})
}

// dupbinFindings groups every flavour's `hash bytes name` lines: names sharing a hash (at least dupbinMinFn bytes,
// two or more distinct names) are a group; the same set of names in several flavours is one finding.
func dupbinFindings(rs []*analysisRes) map[string]setFinding {
	type grp struct {
		n  int
		fl []string
	}
	groups := map[string]*grp{}
	for _, r := range rs {
		by := map[string]map[string]bool{}
		size := map[string]int{}
		for _, l := range r.Hash {
			f := strings.Fields(l)
			if len(f) != 3 {
				continue
			}
			n, err := strconv.Atoi(f[1])
			if err != nil || n < dupbinMinFn {
				continue
			}
			if by[f[0]] == nil {
				by[f[0]] = map[string]bool{}
			}
			by[f[0]][f[2]] = true
			size[f[0]] = n
		}
		for h, names := range by {
			if len(names) < 2 {
				continue
			}
			key := strings.Join(sortedSet(names), ",")
			g := groups[key]
			if g == nil {
				g = &grp{n: size[h]}
				groups[key] = g
			}
			g.fl = append(g.fl, r.Flavour)
		}
	}
	out := map[string]setFinding{}
	for names, g := range groups {
		sort.Strings(g.fl)
		out["dupbin "+names] = setFinding{Why: fmt.Sprintf("%d functions of %d identical bytes in %s", strings.Count(names, ",")+1, g.n, strings.Join(g.fl, ","))}
	}
	return out
}

func checkDupbin(ctx context.Context, e *Env) ([]Finding, error) {
	t, err := treeOf(ctx, e)
	if err != nil {
		return nil, err
	}
	rs, err := analysisOf(ctx, e)
	if err != nil {
		return nil, err
	}
	return runSetBaseline(ctx, e, t, "dupbin", dupbinBaseline, dupbinFindings(rs),
		"share the code (one copy, the others call it): the functions compile to identical bytes")
}
