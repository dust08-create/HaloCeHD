// xbx: the console driver. One binary, one file per command (cmd_*.go), each file
// registers its name, arguments, help and run function. Go standard library only.
package main

import (
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"strings"
	"time"
)

func main() { os.Exit(realMain(os.Args[1:], os.Stdout, os.Stderr)) }

const rootHelp = `xbx - drive the Halo720 console from the PC. One command per call; no daemon.

Usage:
  xbx [global flags] COMMAND [command flags] [args]
  xbx help [COMMAND]        (or: xbx COMMAND --help)

Global flags (anywhere on the line):
  --ticket N     ticket number; or set env XBX_TICKET. Needed by seat take/release.
  --json         print one JSON object instead of text
  --timeout D    give-up time for console commands, e.g. 20s (default: data/timings.tsv default_timeout_s)

Exit codes:
  0  ok
  1  failed (tried and did not work)
  2  refused with nothing sent (bad arguments, seat held by someone else, time cap reached)
  3  console down (no answer)

Runtime state lives in the project's agent/ folder: seat.lock, xbx.log.tsv. Tunables live in
tools/xbx/data/*.tsv. Every command appends one line to agent/xbx.log.tsv (see: xbx log --help).

Commands:
`

func realMain(args []string, out, errw io.Writer) int {
	c := &Ctx{Out: out, Err: errw, Ticket: os.Getenv("XBX_TICKET")}
	rest, err := stripGlobals(c, args)
	if err != nil {
		fmt.Fprintf(errw, "xbx: %v\n(see: xbx --help)\n", err)
		return ExitRefused
	}
	if c.Ticket != "" && !allDigits(c.Ticket) {
		fmt.Fprintf(errw, "xbx: ticket %q must be digits, e.g. --ticket 625\n", c.Ticket)
		return ExitRefused
	}
	if len(rest) == 0 || rest[0] == "--help" || rest[0] == "-h" {
		printRootHelp(out)
		return ExitOK
	}
	if rest[0] == "help" {
		if len(rest) == 1 {
			printRootHelp(out)
			return ExitOK
		}
		return printHelpFor(out, errw, rest[1:])
	}
	cmd, args2 := resolve(rest)
	if cmd == nil {
		return unknown(out, errw, rest)
	}
	fs := flag.NewFlagSet(cmd.Name, flag.ContinueOnError)
	fs.SetOutput(io.Discard)
	run := cmd.Setup(fs)
	pos, err := parseIntermixed(fs, args2)
	if errors.Is(err, flag.ErrHelp) {
		printCmdHelp(out, cmd, fs)
		return ExitOK
	}
	if err != nil {
		fmt.Fprintf(errw, "xbx %s: %v\n(see: xbx %s --help)\n", cmd.Name, err, cmd.Name)
		return ExitRefused
	}
	start := time.Now()
	code := run(c, pos)
	if cmd.Name != "log" { // reading the log does not write to it
		e := nowEntry(c.Ticket, cmd.Name, code, time.Since(start), c.Detail)
		if err := appendLog(e); err != nil {
			fmt.Fprintf(errw, "xbx: warning: %v\n", err)
		}
	}
	return code
}

// stripGlobals takes --ticket, --json, --timeout out of args (they may sit anywhere).
func stripGlobals(c *Ctx, args []string) ([]string, error) {
	var rest []string
	for i := 0; i < len(args); i++ {
		a := args[i]
		name, val, hasVal := strings.Cut(strings.TrimLeft(a, "-"), "=")
		if !strings.HasPrefix(a, "-") || a == "-" {
			rest = append(rest, a)
			continue
		}
		switch name {
		case "json":
			c.JSON = true
			if hasVal && val == "false" {
				c.JSON = false
			}
		case "ticket", "timeout":
			if !hasVal {
				if i+1 >= len(args) {
					return nil, fmt.Errorf("--%s needs a value", name)
				}
				i++
				val = args[i]
			}
			if name == "ticket" {
				c.Ticket = strings.TrimPrefix(val, "#")
			} else {
				d, err := time.ParseDuration(val)
				if err != nil || d <= 0 {
					return nil, fmt.Errorf("--timeout %q: want a duration like 20s", val)
				}
				c.Timeout = d
			}
		default:
			rest = append(rest, a)
		}
	}
	return rest, nil
}

// resolve finds the command: a two-word name first ("seat take"), then one word.
func resolve(rest []string) (*Cmd, []string) {
	if len(rest) >= 2 {
		if c, ok := registry[rest[0]+" "+rest[1]]; ok {
			return c, rest[2:]
		}
	}
	if c, ok := registry[rest[0]]; ok {
		return c, rest[1:]
	}
	return nil, nil
}

func allDigits(s string) bool {
	for _, r := range s {
		if r < '0' || r > '9' {
			return false
		}
	}
	return s != ""
}

func unknown(out, errw io.Writer, rest []string) int {
	var sub []string
	for _, n := range sortedNames() {
		if strings.HasPrefix(n, rest[0]+" ") {
			sub = append(sub, n)
		}
	}
	for _, a := range rest[1:] {
		if len(sub) > 0 && (a == "--help" || a == "-h") {
			fmt.Fprintf(out, "xbx %s: subcommands\n", rest[0])
			for _, n := range sub {
				fmt.Fprintf(out, "  %-14s %s\n", n, registry[n].Summary)
			}
			fmt.Fprintf(out, "xbx %s SUB --help gives the details.\n", rest[0])
			return ExitOK
		}
	}
	if len(sub) > 0 {
		fmt.Fprintf(errw, "xbx %s: pick one of: %s\n", rest[0], strings.Join(sub, ", "))
	} else {
		fmt.Fprintf(errw, "xbx: unknown command %q (see: xbx --help)\n", strings.Join(rest, " "))
	}
	return ExitRefused
}

func printRootHelp(w io.Writer) {
	fmt.Fprint(w, rootHelp)
	for _, n := range sortedNames() {
		fmt.Fprintf(w, "  %-14s %s\n", n, registry[n].Summary)
	}
	fmt.Fprintln(w, "\nxbx COMMAND --help gives the arguments, an example and the exit codes of one command.")
}

func printHelpFor(out, errw io.Writer, rest []string) int {
	cmd, _ := resolve(rest)
	if cmd == nil {
		return unknown(out, errw, append(append([]string{}, rest...), "--help"))
	}
	fs := flag.NewFlagSet(cmd.Name, flag.ContinueOnError)
	fs.SetOutput(io.Discard)
	cmd.Setup(fs)
	printCmdHelp(out, cmd, fs)
	return ExitOK
}

func printCmdHelp(w io.Writer, cmd *Cmd, fs *flag.FlagSet) {
	fmt.Fprintf(w, "%s\n\nUsage:\n  %s\n\n%s\n", cmd.Summary, cmd.Usage, strings.TrimSpace(cmd.Help))
	n := 0
	fs.VisitAll(func(*flag.Flag) { n++ })
	if n > 0 {
		fmt.Fprintln(w, "\nFlags:")
		fs.SetOutput(w)
		fs.PrintDefaults()
		fs.SetOutput(io.Discard)
	}
	fmt.Fprintln(w, "\nGlobal flags: --ticket N, --json, --timeout D. Exit codes: 0 ok, 1 failed, 2 refused (nothing sent), 3 console down.")
}
