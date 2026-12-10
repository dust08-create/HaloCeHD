package main

import (
	"context"
	"time"
)

// no-python (D-proc-142..144, D-proc-233): every PC-side program is Go; no .py file may be added. Existing
// .py files stay until their port ticket; editing one is allowed, adding (or copying to) one is not.

func init() {
	registerCheck(&Check{
		ID:     "no-python",
		Short:  "no .py file is added (PC programs are Go)",
		Rule:   "D-proc-142..144, D-proc-233",
		Inputs: []string{"**/*.py"},
		Budget: 5 * time.Second,
		Run:    checkNoPython,
	})
}

func judgeNoPython(changes []Change) []Finding {
	var out []Finding
	for _, c := range changes {
		if (c.Status == 'A' || c.Status == 'C') && matchGlob("**/*.py", c.Path) {
			out = append(out, Finding{
				File: c.Path, Rule: "no-python", Msg: "added .py file",
				Fix: "delete it and write the tool in Go under tools/ (stdlib only; console code is C/asm), or ask the owner for a waiver line on the ticket",
			})
		}
	}
	return out
}

func checkNoPython(ctx context.Context, e *Env) ([]Finding, error) {
	return judgeNoPython(e.Changes), nil
}
