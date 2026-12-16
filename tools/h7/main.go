// h7: the Halo720 gate, in Go (#734). One stdlib-only binary, one cmd_*.go per command and one check_*.go per
// check, each registered from init(). `h7 help` is the whole surface. Installed to toolchain/bin/h7.exe.
package main

import (
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"strings"
)

func main() {
	if len(os.Args) > 1 && heavyCmds[os.Args[1]] {
		release := acquireGateLock(os.Stderr, os.Args[1])
		code := realMain(os.Args[1:], os.Stdout, os.Stderr)
		release()
		os.Exit(code)
	}
	os.Exit(realMain(os.Args[1:], os.Stdout, os.Stderr))
}

// clk is the process clock; tests replace it.
var clk Clock = realClock{}

func realMain(args []string, out, errw io.Writer) int {
	c := &Ctx{Out: out, Err: errw}
	if len(args) == 0 || args[0] == "--help" || args[0] == "-h" {
		printRootHelp(out)
		return ExitPass
	}
	if args[0] == "help" {
		if len(args) == 1 {
			printRootHelp(out)
			return ExitPass
		}
		return printHelpFor(out, errw, args[1])
	}
	if args[0] == "test" && !(len(args) == 2 && (args[1] == "--help" || args[1] == "-h")) {
		return runGoTest(c, args[1:]) // go test's own flags are not h7's
	}
	cmd := registry[args[0]]
	if cmd == nil {
		fmt.Fprintf(errw, "h7: unknown command %q\n%s\n", args[0], "(see: h7 help)")
		return ExitRefused
	}
	fs := flag.NewFlagSet(cmd.Name, flag.ContinueOnError)
	fs.SetOutput(io.Discard)
	run := cmd.Run
	if cmd.Setup != nil {
		run = cmd.Setup(fs)
	}
	pos, err := parseIntermixed(fs, args[1:])
	if errors.Is(err, flag.ErrHelp) {
		printCmdHelp(out, cmd, fs)
		return ExitPass
	}
	if err != nil {
		fmt.Fprintf(errw, "h7 %s: %v\n(see: h7 help %s)\n", cmd.Name, err, cmd.Name)
		return ExitRefused
	}
	return run(c, pos)
}

func allIDs() string {
	ids := make([]string, len(checks))
	for i, c := range checks {
		ids[i] = c.ID
	}
	return strings.Join(ids, " ")
}
