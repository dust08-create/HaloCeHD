// h7: the Halo720 gate, in Go (#734). One stdlib-only binary, one cmd_*.go per command and one check_*.go per
// check, each registered from init(). `h7 help` is the whole surface. Installed to toolchain/bin/h7.exe.
package main

import (
	"flag"
	"fmt"
	"io"
	"os"
	"strings"
)

func main() {
	args := os.Args[1:]
	if len(args) > 0 && heavyCmds[args[0]] && registry[args[0]] != nil && (len(args) == 1 || args[1] != "--help" && args[1] != "-h") {
		release := acquireGateLock(os.Stderr, args[0])
		code := realMain(args, os.Stdout, os.Stderr)
		release()
		os.Exit(code)
	}
	os.Exit(realMain(args, os.Stdout, os.Stderr))
}

// clk is the process clock; tests replace it.
var clk Clock = realClock{}

func realMain(args []string, out, errw io.Writer) int {
	c := &Ctx{Out: out, Err: errw}
	switch {
	case len(args) == 0 || args[0] == "--help" || args[0] == "-h" || len(args) == 1 && args[0] == "help":
		printRootHelp(out)
		return ExitPass
	case args[0] == "help":
		return printHelpFor(out, errw, args[1])
	case args[0] == "test" && (len(args) != 2 || args[1] != "--help" && args[1] != "-h"):
		return runGoTest(c, args[1:]) // go test's own flags are not h7's
	}
	cmd := registry[args[0]]
	if cmd == nil {
		fmt.Fprintf(errw, "h7: unknown command %q\n(see: h7 help)\n", args[0])
		return ExitRefused
	}
	fs := newCmdFlags(cmd)
	run := cmd.Run
	if cmd.Setup != nil {
		run = cmd.Setup(fs)
	}
	pos, err := parseIntermixed(fs, args[1:])
	switch {
	case err == flag.ErrHelp:
		printCmdHelp(out, cmd, fs)
		return ExitPass
	case err != nil:
		fmt.Fprintf(errw, "h7 %s: %v\n(see: h7 help %s)\n", cmd.Name, err, cmd.Name)
		return ExitRefused
	}
	return run(c, pos)
}

func allIDs() string {
	var ids []string
	for _, c := range checks {
		ids = append(ids, c.ID)
	}
	return strings.Join(ids, " ")
}
