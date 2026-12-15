package main

import (
	"fmt"
	"path"
	"strings"
)

// Change is one path the diff touches. Status is git's letter: A added, M modified, D deleted, T type change,
// R renamed (Path is the new name, Old the old), C copied.
type Change struct {
	Status byte
	Path   string
	Old    string
}

// parseNameStatus reads `git diff --name-status -z` output.
func parseNameStatus(b []byte) ([]Change, error) {
	toks := strings.Split(strings.TrimRight(string(b), "\x00"), "\x00")
	if len(toks) == 1 && toks[0] == "" {
		return nil, nil
	}
	var out []Change
	for i := 0; i < len(toks); {
		st := toks[i]
		if st == "" {
			return nil, fmt.Errorf("empty status in name-status output")
		}
		c := Change{Status: st[0]}
		n := 2
		if c.Status == 'R' || c.Status == 'C' {
			n = 3
		}
		if i+n > len(toks) {
			return nil, fmt.Errorf("truncated name-status output at %q", st)
		}
		if n == 3 {
			c.Old, c.Path = toks[i+1], toks[i+2]
		} else {
			c.Path = toks[i+1]
		}
		out = append(out, c)
		i += n
	}
	return out, nil
}

// matchGlob matches a slash path against a pattern. `*` and `?` stay inside one segment (path.Match rules);
// a `**` segment matches zero or more whole segments.
func matchGlob(pattern, name string) bool {
	return matchSegs(strings.Split(pattern, "/"), strings.Split(name, "/"))
}

func matchSegs(p, n []string) bool {
	for len(p) > 0 {
		if p[0] == "**" {
			for len(p) > 1 && p[1] == "**" {
				p = p[1:]
			}
			if len(p) == 1 {
				return true
			}
			for i := 0; i <= len(n); i++ {
				if matchSegs(p[1:], n[i:]) {
					return true
				}
			}
			return false
		}
		if len(n) == 0 || !matchOne(p[0], n[0]) {
			return false
		}
		p, n = p[1:], n[1:]
	}
	return len(n) == 0
}

// matchOne is path.Match on one segment, without its error case (a bad pattern matches nothing).
func matchOne(p, s string) bool {
	ok, err := path.Match(p, s)
	return err == nil && ok
}

// Decision says whether one check runs, and why (the JSON carries it).
type Decision struct {
	Check   *Check
	Run     bool
	Because string // ran_because when Run, skipped_because otherwise
}

// Select is the whole selection rule, a pure function: a named check always runs; with all, every check runs;
// else a check runs when it is Always, or when a non-deleted changed path matches one of its Inputs globs.
// Decisions come back in the order of checks.
func Select(checks []*Check, changes []Change, named []string, all bool) []Decision {
	isNamed := map[string]bool{}
	for _, n := range named {
		isNamed[n] = true
	}
	out := make([]Decision, 0, len(checks))
	for _, c := range checks {
		d := Decision{Check: c}
		switch {
		case isNamed[c.ID]:
			d.Run, d.Because = true, "named on the command line"
		case len(named) > 0:
			d.Because = "not named"
		case all:
			d.Run, d.Because = true, "--all"
		case c.Always:
			d.Run, d.Because = true, "always runs: "+c.AlwaysWhy
		default:
			hit := ""
			for _, ch := range changes {
				if ch.Status == 'D' {
					continue
				}
				for _, g := range c.Inputs {
					if matchGlob(g, ch.Path) {
						hit = ch.Path + " matches " + g
						break
					}
				}
				if hit != "" {
					break
				}
			}
			if hit != "" {
				d.Run, d.Because = true, "changed: "+hit
			} else {
				d.Because = "no changed path matches " + strings.Join(c.Inputs, ", ")
			}
		}
		out = append(out, d)
	}
	// a check that Needs another pulls it in
	for _, d := range out {
		if !d.Run || d.Check.Needs == "" {
			continue
		}
		for i := range out {
			if out[i].Check.ID == d.Check.Needs && !out[i].Run {
				out[i].Run, out[i].Because = true, "needed by "+d.Check.ID
			}
		}
	}
	return out
}
