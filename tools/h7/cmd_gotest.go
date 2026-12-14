package main

import (
	"flag"
	"fmt"
	"os"
	"os/exec"
)

// `h7 test <go test args>` (#866): go test under the PC-wide seat (gate_lock.go), so agents' test runs queue behind each other
// and behind checks and gates instead of loading the machine at once. main() takes the lock; this runs go test in the current
// directory with the repo's GOTMPDIR and passes output and exit code through. realMain routes it before flag parsing.

func init() {
	register(&Cmd{
		Name:  "test",
		Short: "go test under the PC-wide lock (queues behind other check/gate/test runs)",
		Usage: "h7 test <go test args>",
		Help: `
Runs the Go toolchain's "go test" with the arguments given, in the current directory, with the project folder's GOTMPDIR, after
taking the same machine-wide lock as h7 check and h7 gate (waits, says who holds it). Output and exit code pass through.
Example: h7 test ./tools/h7 -run 'Lock|Budget'`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			return func(c *Ctx, pos []string) int { return runGoTest(c, pos) }
		},
	})
}

func runGoTest(c *Ctx, args []string) int {
	wd, _ := os.Getwd()
	prog, env := goTool(wd)
	if prog == "" {
		fmt.Fprintln(c.Err, "h7 test: no Go toolchain: put go on PATH or keep toolchain/go/bin in the project folder")
		return ExitTool
	}
	cmd := exec.Command(prog, append([]string{"test"}, args...)...)
	cmd.Env, cmd.Stdout, cmd.Stderr, cmd.Stdin = env, c.Out, c.Err, os.Stdin
	if err := cmd.Run(); err != nil {
		if ee, ok := err.(*exec.ExitError); ok {
			return ee.ExitCode()
		}
		fmt.Fprintf(c.Err, "h7 test: %v\n", err)
		return ExitTool
	}
	return ExitPass
}
