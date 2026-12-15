package main

import (
	"os"
	"path/filepath"
	"runtime"
	"strings"
)

// The program for a build tool: a port of git:archive/gate-pre-h7:gate/crates/build/src/toolpath.rs (#393), so `h7 build` runs the very
// compilers the old build tool ran. kind is one of cc, ld, objcopy, nm, nasm, ar. Order: the env var H720_<KIND>; on
// Windows the cross toolchain in H720_TOOLCHAIN (a SET but empty variable is the directory "", not the default) or,
// unset, the first toolchain/bin above the current directory and then above this program, as <prefix>-<tool>.exe for
// the prefixes i686-elf- and i386-elf- (nasm: PATH, then %LOCALAPPDATA%\bin\NASM, then Program Files); else the bare
// name (gcc, ld, ...), the Linux default.

// toolProbe is what the lookup reads from the machine; the tests give it a fake one.
type toolProbe struct {
	env     func(string) (string, bool)
	isFile  func(string) bool
	onPath  func(string) bool
	starts  []string // where a toolchain/bin is looked for above: the current directory, then this program
	windows bool
}

func realProbe() toolProbe {
	var starts []string
	if wd, err := os.Getwd(); err == nil {
		starts = append(starts, wd)
	}
	if exe, err := os.Executable(); err == nil {
		starts = append(starts, exe)
	}
	return toolProbe{env: os.LookupEnv, isFile: fileExists, onPath: onPathExe, starts: starts, windows: runtime.GOOS == "windows"}
}

// toolProg is the program for build tool kind (toolpath.rs `resolve`).
func toolProg(kind string, p toolProbe) string {
	if v, ok := p.env("H720_" + strings.ToUpper(kind)); ok && strings.TrimSpace(v) != "" {
		return v
	}
	bare := kind
	if kind == "cc" {
		bare = "gcc"
	}
	if !p.windows {
		return bare
	}
	if kind == "nasm" {
		if p.onPath("nasm") {
			return "nasm"
		}
		cands := []string{`C:\Program Files\NASM\nasm.exe`}
		if l, _ := p.env("LOCALAPPDATA"); l != "" {
			cands = append([]string{l + `\bin\NASM\nasm.exe`}, cands...)
		}
		for _, f := range cands {
			if p.isFile(f) {
				return f
			}
		}
		return "nasm"
	}
	dir, set := p.env("H720_TOOLCHAIN")
	if !set {
		dir = defaultToolchainDir(p)
	}
	for _, prefix := range []string{"i686-elf-", "i386-elf-"} {
		if f := filepath.Join(dir, prefix+bare+".exe"); p.isFile(f) {
			return f
		}
	}
	return bare
}

// defaultToolchainDir is the first parent of the current directory (then of this program) that holds a
// toolchain/bin with the cross gcc; C:\h720\toolchain\bin when none does.
func defaultToolchainDir(p toolProbe) string {
	for _, start := range p.starts {
		for a := start; ; a = filepath.Dir(a) {
			d := filepath.Join(a, "toolchain", "bin")
			if p.isFile(filepath.Join(d, "i686-elf-gcc.exe")) || p.isFile(filepath.Join(d, "i386-elf-gcc.exe")) {
				return d
			}
			if filepath.Dir(a) == a {
				break
			}
		}
	}
	return `C:\h720\toolchain\bin`
}

// onPathExe reports whether name (with an executable extension on Windows) is a file in a directory of PATH.
func onPathExe(name string) bool {
	exts := []string{""}
	if runtime.GOOS == "windows" {
		exts = []string{".exe", ".cmd", ".bat"}
	}
	for _, d := range filepath.SplitList(os.Getenv("PATH")) {
		for _, e := range exts {
			if fileExists(filepath.Join(d, name+e)) {
				return true
			}
		}
	}
	return false
}

// toolCC is the compiler program for `h7 info`: the one lookup, on the machine's own probe.
func toolCC(lookup func(string) (string, bool)) string {
	p := realProbe()
	p.env = lookup
	return toolProg("cc", p)
}
