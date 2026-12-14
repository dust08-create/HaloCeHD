package main

import (
	"context"
	"flag"
	"io"
	"sort"
	"time"
)

// Check is one rule the gate enforces. One check_*.go file defines one and registers it from init().
type Check struct {
	ID    string
	Short string // one complete phrase for `h7 checks`
	Rule  string // the owner decision or ticket the check enforces (D-proc-103, ...)
	// Inputs are the globs of changed paths that select this check (`**` = any directories).
	Inputs []string
	// Always runs the check whatever the diff is; AlwaysWhy says why (shown in the JSON).
	Always    bool
	AlwaysWhy string
	Budget    time.Duration // the check's expected wall time, shown by `h7 checks`; nothing judges it (#873)
	// Needs names a check that must finish first: the runner waits for it before it starts this one's clock, selects
	// it whenever this one runs, and skips this one when that check did not leave its result (e.Stage).
	Needs string
	// Run judges the change. It must honour ctx (every child process goes through Env.Git / runCmd).
	// A non-nil error means the check could not judge (TOOL), not that it found a problem.
	Run func(ctx context.Context, e *Env) ([]Finding, error)
}

var checks []*Check

func registerCheck(c *Check) {
	for _, o := range checks {
		if o.ID == c.ID {
			panic("h7: check registered twice: " + c.ID)
		}
	}
	if c.Budget <= 0 {
		panic("h7: check without a budget: " + c.ID)
	}
	if !c.Always && len(c.Inputs) == 0 {
		panic("h7: check selected by nothing: " + c.ID)
	}
	checks = append(checks, c)
	sort.Slice(checks, func(i, j int) bool { return checks[i].ID < checks[j].ID })
}

// Ctx is what a command gets from the dispatcher.
type Ctx struct {
	Out io.Writer
	Err io.Writer
}

// Cmd is one command: one cmd_*.go file registers one from init().
type Cmd struct {
	Name  string
	Short string // one complete short phrase for the `h7 help` screen
	Usage string
	Help  string // what it does, flags, exit codes, an example
	Setup func(fs *flag.FlagSet) func(c *Ctx, pos []string) int
}

var registry = map[string]*Cmd{}

func register(c *Cmd) {
	if _, dup := registry[c.Name]; dup {
		panic("h7: command registered twice: " + c.Name)
	}
	registry[c.Name] = c
}

func sortedNames() []string {
	names := make([]string, 0, len(registry))
	for n := range registry {
		names = append(names, n)
	}
	sort.Strings(names)
	return names
}

// parseIntermixed parses flags that may come before, between or after positional arguments.
func parseIntermixed(fs *flag.FlagSet, args []string) ([]string, error) {
	var pos []string
	for {
		if err := fs.Parse(args); err != nil {
			return nil, err
		}
		args = fs.Args()
		if len(args) == 0 {
			return pos, nil
		}
		pos = append(pos, args[0])
		args = args[1:]
	}
}
