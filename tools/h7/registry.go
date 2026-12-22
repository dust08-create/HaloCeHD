package main

import (
	"cmp"
	"context"
	"flag"
	"io"
	"maps"
	"slices"
	"strings"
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
	// Core checks never expire (D-proc-290): the gate runs them even when the log shows no FAIL for 50 merge runs.
	Core bool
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
	if !c.Always && len(c.Inputs) == 0 {
		panic("h7: check selected by nothing: " + c.ID)
	}
	checks = append(checks, c)
	slices.SortFunc(checks, func(a, b *Check) int { return cmp.Compare(a.ID, b.ID) })
}

// Ctx is what a command gets from the dispatcher.
type Ctx struct {
	Out io.Writer
	Err io.Writer
}

func exitf(w io.Writer, code int, format string, a ...any) int {
	xfp(w, format+"\n", a...)
	return code
}

// Cmd is one command: one cmd_*.go file registers one from init().
type Cmd struct {
	Name  string
	Short string // one complete short phrase for the `h7 help` screen
	Usage string
	Help  string // what it does, flags, exit codes, an example
	Setup func(fs *flag.FlagSet) func(c *Ctx, pos []string) int
	Run   func(c *Ctx, pos []string) int
}

var registry = map[string]*Cmd{}

func register(c *Cmd) {
	if _, dup := registry[c.Name]; dup {
		panic("h7: command registered twice: " + c.Name)
	}
	registry[c.Name] = c
}

func trimS(b []byte) string { return strings.TrimSpace(string(b)) }

func sortedNames() []string {
	return slices.Sorted(maps.Keys(registry))
}

// parseIntermixed parses flags that may come before, between or after positional arguments;
// arguments after `--` are passed through verbatim without further flag parsing.
func parseIntermixed(fs *flag.FlagSet, args []string) ([]string, error) {
	var pos, tail []string
	if i := slices.Index(args, "--"); i >= 0 {
		args, tail = args[:i], args[i+1:]
	}
	for {
		if err := fs.Parse(args); err != nil {
			return nil, err
		}
		args = fs.Args()
		if len(args) == 0 {
			return append(pos, tail...), nil
		}
		pos = append(pos, args[0])
		args = args[1:]
	}
}
