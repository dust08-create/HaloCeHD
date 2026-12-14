package main

import (
	"flag"
	"fmt"
	"io"
)

func init() {
	register(&Cmd{
		Name:  "checks",
		Short: "list the registered checks: id, rule, inputs, budget",
		Usage: "h7 checks",
		Help: `
Lists every check with the rule it enforces, the globs of changed paths that select it (or "always"), and its budget.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			return func(c *Ctx, pos []string) int { printChecks(c.Out); return ExitPass }
		},
	})
}

func printChecks(w io.Writer) {
	for _, c := range checks { // kept sorted by registerCheck
		sel := "always (" + c.AlwaysWhy + ")"
		if !c.Always {
			sel = fmt.Sprint(c.Inputs)
		}
		fmt.Fprintf(w, "%-13s %s\n  rule %s; selected by %s; expected %.0fs\n", c.ID, c.Short, c.Rule, sel, c.Budget.Seconds())
	}
}
