package main

import (
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"sort"
	"strings"
	"time"
)

// Exit codes (the contract every command keeps).
const (
	ExitOK      = 0 // done
	ExitFailed  = 1 // tried and failed
	ExitRefused = 2 // refused, nothing was sent to the console
	ExitDown    = 3 // the console did not answer
)

// Ctx is what a command gets from the dispatcher.
type Ctx struct {
	Ticket   string
	JSON     bool
	Timeout  time.Duration // 0 = not given: use DefaultTimeout()
	Out      io.Writer
	Err      io.Writer
	Detail   string // set by the command: one short phrase for the log line
	BootNote string // set when the console restarted since xbx last looked
}

// Cmd is one command: one file registers one of these from init().
type Cmd struct {
	Name    string // "seat take"
	Summary string // one line for the command list
	Usage   string // "xbx seat take [flags]"
	Help    string // what it does, arguments, an example, exit codes
	// Setup registers the command's own flags on fs and returns the run function.
	// pos are the non-flag arguments. The return value is the exit code.
	Setup func(fs *flag.FlagSet) func(c *Ctx, pos []string) int
}

var registry = map[string]*Cmd{}

func register(c *Cmd) {
	if _, dup := registry[c.Name]; dup {
		panic("xbx: command registered twice: " + c.Name)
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

// Printf writes to the command's stdout.
func (c *Ctx) Printf(format string, a ...any) { fmt.Fprintf(c.Out, format, a...) }

// Errorf writes to stderr.
func (c *Ctx) Errorf(format string, a ...any) { fmt.Fprintf(c.Err, format, a...) }

// Emit prints v as one JSON object with --json, else the text.
func (c *Ctx) Emit(v any, text string) {
	if c.JSON {
		b, err := json.MarshalIndent(v, "", "  ")
		if err != nil {
			fmt.Fprintf(c.Err, "xbx: json: %v\n", err)
			return
		}
		fmt.Fprintf(c.Out, "%s\n", b)
		return
	}
	fmt.Fprint(c.Out, text)
	if !strings.HasSuffix(text, "\n") {
		fmt.Fprintln(c.Out)
	}
}

// Refuse reports a refusal (exit 2: nothing was sent).
func (c *Ctx) Refuse(code, msg string, extra map[string]any) int {
	if c.JSON {
		m := map[string]any{"ok": false, "refused": code, "message": msg}
		for k, v := range extra {
			m[k] = v
		}
		c.Emit(m, "")
	} else {
		fmt.Fprintf(c.Err, "xbx: refused (%s): %s\n", code, msg)
	}
	return ExitRefused
}

// Fail reports a failure (exit 1).
func (c *Ctx) Fail(msg string) int {
	if c.JSON {
		c.Emit(map[string]any{"ok": false, "error": msg}, "")
	} else {
		fmt.Fprintf(c.Err, "xbx: %s\n", msg)
	}
	return ExitFailed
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
