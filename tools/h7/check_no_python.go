package main

import (
	"context"
	"path"
	"strings"
	"time"
)

// no-python (D-proc-142..144, D-proc-233): every PC-side program is Go; no Python file may be added. Existing
// Python files stay until their port ticket; editing one, or moving one Python file to another Python name, is
// allowed; adding one, copying to one, or renaming a non-Python file to one is not. Case does not matter
// (X.PY is Python on Windows); the suffixes are .py, .pyw and .pyi.

func init() {
	registerCheck(&Check{
		ID:     "no-python",
		Short:  "no .py, .pyw or .pyi file is added (PC programs are Go)",
		Rule:   "D-proc-142..144, D-proc-233",
		Inputs: []string{"**/*.[pP][yY]", "**/*.[pP][yY][wWiI]"},
		Budget: 5 * time.Second,
		Run:    checkNoPython,
	})
}

func isPython(p string) bool {
	switch strings.ToLower(path.Ext(p)) {
	case ".py", ".pyw", ".pyi":
		return true
	}
	return false
}

func judgeNoPython(changes []Change) []Finding {
	var out []Finding
	for _, c := range changes {
		if !isPython(c.Path) || strings.HasPrefix(c.Path, "oxos/") {
			continue // oxos/ is the GPL fork's own source (D-arch-297, #820): its Python tools stay as upstream wrote them
		}
		added := c.Status == 'A' || c.Status == 'C' || (c.Status == 'R' && !isPython(c.Old))
		if added {
			out = append(out, Finding{
				File: c.Path, Rule: "no-python", Msg: "added Python file",
				Fix: "delete it and write the tool in Go under tools/ (stdlib only; console code is C/asm), or ask the owner for a waiver line on the ticket",
			})
		}
	}
	return out
}

func checkNoPython(ctx context.Context, e *Env) ([]Finding, error) {
	return judgeNoPython(e.Changes), nil
}
