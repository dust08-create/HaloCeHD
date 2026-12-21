package main

import (
	"cmp"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"slices"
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

func findUp(rel string) string {
	dir, err := os.Getwd()
	if err != nil {
		return ""
	}
	for {
		for _, p := range []string{filepath.Join(dir, rel), filepath.Join(dir, "HaloCeHD", rel)} {
			if fileExists(p) {
				return p
			}
		}
		if p := filepath.Dir(dir); p != dir {
			dir = p
		} else {
			return ""
		}
	}
}

func parseDec(s string) (uint64, bool) {
	v, err := strconv.ParseUint(strings.TrimSpace(s), 10, 64)
	return v, err == nil
}

func fileExists(p string) bool { _, err := os.Stat(p); return err == nil }

func realMain(args []string, out, errw io.Writer) int {
	var export, knowledge, xbe, outDir string
	var full, check, linesSet bool
	lines := 40
	var pos []string
	fail := func(msg string) int {
		fmt.Fprintf(errw, "re: %s\n(see: re --help)\n", msg)
		return 2
	}
	for i := 0; i < len(args); i++ {
		a := args[i]
		if a == "-h" || a == "--help" || (a == "help" && len(pos) == 0) {
			_, _ = io.WriteString(out, usage)
			return 0
		}
		if !strings.HasPrefix(a, "--") {
			pos = append(pos, a)
			continue
		}
		name, val, hasVal := strings.Cut(a, "=")
		switch name {
		case "--check":
			check = true
		case "--full":
			full = true
		case "--export", "--knowledge", "--xbe", "--lines", "--out":
			if !hasVal {
				if i+1 >= len(args) {
					return fail(name + " needs a value")
				}
				i++
				val = args[i]
			}
			switch name {
			case "--export":
				export = val
			case "--knowledge":
				knowledge = val
			case "--out":
				outDir = val
			case "--xbe":
				xbe = val
			default:
				n, err := strconv.Atoi(val)
				if err != nil || n < 0 {
					return fail("--lines needs a nonnegative integer")
				}
				lines, linesSet = n, true
			}
		default:
			return fail("unknown option " + name)
		}
	}
	if len(pos) == 0 {
		return fail("a command is required")
	}
	cmd, rest := pos[0], pos[1:]
	if !linesSet && full {
		lines = -1
	}
	switch {
	case slices.Contains([]string{"fn", "xrefs", "callers", "callees", "find"}, cmd):
		if len(rest) != 1 {
			return fail(cmd + " needs one TARGET")
		}
	case slices.Contains([]string{"stats", "lint", "ep"}, cmd):
		if len(rest) != 0 {
			return fail(cmd + " takes no arguments")
		}
	case cmd == "asm":
		if len(rest) < 1 || len(rest) > 2 {
			return fail("asm needs ADDR [N]")
		}
	default:
		return fail("unknown command " + cmd)
	}
	if cmd == "ep" {
		return epCommand(out, errw, xbe, outDir, check)
	}
	if cmd == "lint" {
		return lint(out, errw)
	}
	exp := cmp.Or(export, findUp(filepath.Join("re", "export")), filepath.Join("re", "export"))
	db, err := newDatabase(exp, knowledge)
	if err != nil {
		msg := compact(err.Error())
		if export == "" {
			msg += " (export " + exp + "; pass --export DIR)"
		}
		fmt.Fprintf(errw, "re: %s\n", msg)
		return 1
	}
	var res []string
	if cmd == "asm" {
		cnt := 24
		if len(rest) == 2 {
			if cnt, err = strconv.Atoi(rest[1]); err != nil {
				return fail("asm count must be an integer")
			}
		}
		res, err = disassemble(db, rest[0], cnt, xbe)
	} else {
		tgt := ""
		if len(rest) > 0 {
			tgt = rest[0]
		}
		res, err = db.query(cmd, tgt, lines)
	}
	if !full && cmd != "asm" {
		if err != nil && len(res) <= 60 {
			res = nil
		}
		if len(res) > 60 {
			res, err = append(res[:59:59], "... output capped at 60 lines; use --full"), nil
		}
	}
	for _, l := range res {
		fmt.Fprintln(out, l)
	}
	if err != nil {
		fmt.Fprintf(errw, "re: %s\n", compact(err.Error()))
		return 1
	}
	return 0
}

func lint(out, errw io.Writer) int {
	name := "h7"
	if runtime.GOOS == "windows" {
		name += ".exe"
	}
	h7, err := exec.LookPath(name)
	if err != nil {
		if exe, e := os.Executable(); e == nil && fileExists(filepath.Join(filepath.Dir(exe), name)) {
			h7, err = filepath.Join(filepath.Dir(exe), name), nil
		}
	}
	if err != nil {
		fmt.Fprintln(errw, "re: no h7 binary found; run: h7 check relint")
		return 1
	}
	c := exec.Command(h7, "check", "relint")
	c.Stdout, c.Stderr = out, errw
	if names := findUp(filepath.Join("re", "names.tsv")); names != "" {
		c.Dir = filepath.Dir(filepath.Dir(names))
	}
	if err := c.Run(); err != nil {
		if ee, ok := err.(*exec.ExitError); ok {
			return ee.ExitCode()
		}
		fmt.Fprintf(errw, "re: %v\n", err)
		return 1
	}
	return 0
}
