// re: compact offline queries over the GhidraExport directory and the git-authored RE ledger
// (re/names.tsv). Go standard library only. Same subcommands and output as the retired re.py.
package main

import (
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
)

const usage = `re: compact offline queries over a GhidraExport directory

usage: re [options] COMMAND [options] [ARGS]

commands
  fn TARGET        function summary: name, signature, trust, comment, callers, callees, decomp
  xrefs TARGET     incoming and outgoing references (TARGET may be any data/string address)
  callers TARGET   distinct functions calling TARGET
  callees TARGET   distinct functions TARGET calls
  find TEXT        function names and string text containing TEXT (case-insensitive)
  stats            export snapshot metadata
  asm ADDR [N]     disassemble N (default 24) instructions at ADDR of the local base xbe
  lint             run the RE ledger check (h7 check relint)
  ep               write the stock EP (DSP) program parts of the local xbe to re/ep/local (--check: verify only)

options (before or after the command)
  --export DIR     export directory (default: re/export of the checkout, or of HaloCeHD)
  --knowledge DIR  directory holding names.tsv (default: the export's parent)
  --full           no output caps
  --lines N        decompilation lines for fn (default 40)
  --xbe FILE       asm and ep: xbe to read (default base/defaultHaloCE.xbe)
  --out DIR        ep only: output folder (default re/ep/local, local and gitignored)
  --check          ep only: verify the parts, write nothing
`

func main() { os.Exit(realMain(os.Args[1:], os.Stdout, os.Stderr)) }

// findUp returns rel under the first folder, walking up from the working directory, that has it,
// also looking in a HaloCeHD checkout beside that folder (worktrees keep no export or base/).
func findUp(rel string) string {
	dir, err := os.Getwd()
	if err != nil {
		return ""
	}
	for {
		for _, p := range []string{filepath.Join(dir, rel), filepath.Join(dir, "HaloCeHD", rel)} {
			if _, err := os.Stat(p); err == nil {
				return p
			}
		}
		parent := filepath.Dir(dir)
		if parent == dir {
			return ""
		}
		dir = parent
	}
}

func parseDec(s string) (uint64, bool) {
	v, err := strconv.ParseUint(strings.TrimSpace(s), 10, 64)
	return v, err == nil
}

type options struct {
	export, knowledge, xbe string
	full, check            bool
	out                    string
	lines                  int
	linesSet               bool
}

func realMain(args []string, out, errw io.Writer) int {
	var o options
	var pos []string
	fail := func(msg string) int {
		fmt.Fprintf(errw, "re: %s\n(see: re --help)\n", msg)
		return 2
	}
	for i := 0; i < len(args); i++ {
		a := args[i]
		if a == "-h" || a == "--help" || a == "help" && len(pos) == 0 {
			io.WriteString(out, usage)
			return 0
		}
		if !strings.HasPrefix(a, "--") {
			pos = append(pos, a)
			continue
		}
		name, val, hasVal := strings.Cut(a, "=")
		take := func() (string, bool) {
			if hasVal {
				return val, true
			}
			if i+1 < len(args) {
				i++
				return args[i], true
			}
			return "", false
		}
		switch name {
		case "--check":
			o.check = true
		case "--full":
			o.full = true
		case "--export", "--knowledge", "--xbe", "--lines", "--out":
			v, ok := take()
			if !ok {
				return fail(name + " needs a value")
			}
			switch name {
			case "--export":
				o.export = v
			case "--knowledge":
				o.knowledge = v
			case "--out":
				o.out = v
			case "--xbe":
				o.xbe = v
			default:
				n, err := strconv.Atoi(v)
				if err != nil {
					return fail("--lines needs an integer, got " + v)
				}
				if n < 0 {
					return fail("--lines must be nonnegative")
				}
				o.lines, o.linesSet = n, true
			}
		default:
			return fail("unknown option " + name)
		}
	}
	if len(pos) == 0 {
		return fail("a command is required: fn xrefs callers callees find stats asm lint ep")
	}
	command, rest := pos[0], pos[1:]
	lines := 40
	if o.linesSet {
		lines = o.lines
	} else if o.full {
		lines = -1
	}
	switch command {
	case "fn", "xrefs", "callers", "callees", "find":
		if len(rest) != 1 {
			return fail(command + " needs exactly one TARGET")
		}
	case "stats", "lint", "ep":
		if len(rest) != 0 {
			return fail(command + " takes no arguments")
		}
	case "asm":
		if len(rest) < 1 || len(rest) > 2 {
			return fail("asm needs ADDR and an optional count")
		}
	default:
		return fail("unknown command " + command)
	}
	if command == "ep" {
		return epCommand(out, errw, o.xbe, o.out, o.check)
	}
	if command == "lint" {
		return lint(out, errw)
	}
	exp := o.export
	if exp == "" {
		exp = findUp(filepath.Join("re", "export"))
		if exp == "" {
			exp = filepath.Join("re", "export")
		}
	}
	db, err := newDatabase(exp, o.knowledge)
	if err != nil {
		if o.export == "" {
			err = fmt.Errorf("using export %s (default, found by walking up from the working directory; use --export DIR): %v", exp, err)
		}
		fmt.Fprintf(errw, "re: %s\n", compact(err.Error()))
		return 1
	}
	var result []string
	if command == "asm" {
		count := 24
		if len(rest) == 2 {
			n, e := strconv.Atoi(rest[1])
			if e != nil {
				return fail("asm count must be an integer, got " + rest[1])
			}
			count = n
		}
		result, err = disassemble(db, rest[0], count, o.xbe)
	} else {
		target := ""
		if len(rest) > 0 {
			target = rest[0]
		}
		result, err = db.query(command, target, lines)
	}
	if o.full || command == "asm" {
		for _, l := range result {
			fmt.Fprintln(out, l)
		}
	} else {
		if err != nil && len(result) <= 60 {
			result = nil
		}
		if len(result) > 60 {
			result = append(result[:59:59], "... output capped at 60 lines; use --full")
			err = nil
		}
		for _, l := range result {
			fmt.Fprintln(out, l)
		}
	}
	if err != nil {
		fmt.Fprintf(errw, "re: %s\n", compact(err.Error()))
		return 1
	}
	return 0
}

// lint hands over to the h7 gate's relint check (the ledger lint is a Go check there).
func lint(out, errw io.Writer) int {
	name := "h7"
	if runtime.GOOS == "windows" {
		name += ".exe"
	}
	h7, err := exec.LookPath(name)
	if err != nil {
		if exe, e := os.Executable(); e == nil {
			if p := filepath.Join(filepath.Dir(exe), name); fileExists(p) {
				h7, err = p, nil
			}
		}
	}
	if err != nil {
		fmt.Fprintln(errw, "re: no h7 binary on PATH or beside re (toolchain/bin/h7.exe); run: h7 check relint")
		return 1
	}
	cmd := exec.Command(h7, "check", "relint")
	cmd.Stdout, cmd.Stderr = out, errw
	// h7 judges the repository it runs in: use the root where re/names.tsv was found, not the cwd.
	if names := findUp(filepath.Join("re", "names.tsv")); names != "" {
		cmd.Dir = filepath.Dir(filepath.Dir(names))
	}
	if err := cmd.Run(); err != nil {
		if ee, ok := err.(*exec.ExitError); ok {
			return ee.ExitCode()
		}
		fmt.Fprintf(errw, "re: %v\n", err)
		return 1
	}
	return 0
}

func fileExists(p string) bool { _, err := os.Stat(p); return err == nil }
