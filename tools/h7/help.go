package main

import (
	"flag"
	"fmt"
	"io"
	"strings"
)

// h7 help: the whole tool surface on one screen; `h7 help CMD` (or CMD --help) the details.

const exitHelp = "Exit: 0 PASS, 1 FAIL, 2 REFUSED (nothing judged), 4 TOOL (a needed tool is missing, or the whole gate passed 600 s)."

func printRootHelp(w io.Writer) {
	fmt.Fprintln(w, "h7 - the Halo720 gate. One verdict line, then one line per failure with its fix. h7 help COMMAND gives the details.")
	fmt.Fprintln(w, "Author pass: h7 check (working tree, only the checks the diff selects). Merge verdict: h7 gate (committed HEAD, dirty tracked tree refused).")
	fmt.Fprintln(w, exitHelp)
	fmt.Fprintln(w, "\ncommands")
	for _, n := range sortedNames() {
		fmt.Fprintf(w, "  %-8s %s\n", n, registry[n].Short)
	}
	fmt.Fprintln(w, "\nchecks (h7 checks lists each with its rule, inputs and expected wall)")
	for _, c := range checks {
		fmt.Fprintf(w, "  %-13s %s\n", c.ID, c.Short)
	}
	fmt.Fprintln(w, "\nflags (check and gate): -C DIR repo, --base REF (default origin/main), --json, -v one line per check, --all run every check.")
	fmt.Fprintln(w, "Install: go build -o toolchain/bin/h7.exe ./tools/h7   Test: go test ./tools/h7/...")
}

func newCmdFlags(cmd *Cmd) *flag.FlagSet {
	fs := flag.NewFlagSet(cmd.Name, flag.ContinueOnError)
	fs.SetOutput(io.Discard)
	return fs
}

func printHelpFor(out, errw io.Writer, name string) int {
	cmd := registry[name]
	if cmd == nil {
		fmt.Fprintf(errw, "h7: unknown command %q (see: h7 help)\n", name)
		return ExitRefused
	}
	fs := newCmdFlags(cmd)
	if cmd.Setup != nil {
		cmd.Setup(fs)
	}
	printCmdHelp(out, cmd, fs)
	return ExitPass
}

func printCmdHelp(w io.Writer, c *Cmd, fs *flag.FlagSet) {
	fmt.Fprintf(w, "%s\n\n%s\n", c.Usage, strings.TrimSpace(c.Help))
	var flags []string
	fs.VisitAll(func(f *flag.Flag) {
		def := ""
		if f.DefValue != "" && f.DefValue != "false" {
			def = " (default " + f.DefValue + ")"
		}
		flags = append(flags, fmt.Sprintf("  --%-8s %s%s", f.Name, f.Usage, def))
	})
	if len(flags) > 0 {
		fmt.Fprintf(w, "\nflags\n%s\n", strings.Join(flags, "\n"))
	}
	fmt.Fprintf(w, "\n%s\n", exitHelp)
}
