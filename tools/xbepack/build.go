package main

import (
	"bytes"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"strconv"
	"strings"
)

// The probe0 build (#776): nasm for the trampoline, the cross gcc for the C, the cross ld, then the packer. Sources are
// loader/probe0; nothing under src/ is read, so the game's release, playtest and dev images are untouched.

var defineRe = regexp.MustCompile(`^#define\s+([A-Z0-9_]+)\s+(0x[0-9A-Fa-f]+|[0-9]+)\b`)

// LayoutDefines reads the numeric `#define NAME VALUE` lines of layout.h.
func LayoutDefines(h string) (names []string, vals map[string]uint64, err error) {
	vals = map[string]uint64{}
	for _, l := range strings.Split(h, "\n") {
		m := defineRe.FindStringSubmatch(strings.TrimSpace(l))
		if m == nil {
			continue
		}
		v, e := strconv.ParseUint(m[2], 0, 64)
		if e != nil {
			return nil, nil, fmt.Errorf("%s: %v", m[1], e)
		}
		if _, dup := vals[m[1]]; dup {
			return nil, nil, fmt.Errorf("%s defined twice", m[1])
		}
		names = append(names, m[1])
		vals[m[1]] = v
	}
	return names, vals, nil
}

// LayoutInc turns layout.h into the nasm include: one %define per number.
func LayoutInc(h string) (string, error) {
	names, vals, err := LayoutDefines(h)
	if err != nil {
		return "", err
	}
	var b strings.Builder
	b.WriteString("; generated from layout.h by tools/xbepack; do not edit\n")
	for _, n := range names {
		fmt.Fprintf(&b, "%%define %s 0x%X\n", n, vals[n])
	}
	return b.String(), nil
}

func exeName(n string) string {
	if runtime.GOOS == "windows" {
		return n + ".exe"
	}
	return n
}

// toolchainBin finds toolchain/bin: H720_TOOLCHAIN, else the first one above the current directory or this program.
func toolchainBin() (string, error) {
	if d, ok := os.LookupEnv("H720_TOOLCHAIN"); ok && d != "" {
		return d, nil
	}
	var starts []string
	if wd, err := os.Getwd(); err == nil {
		starts = append(starts, wd)
	}
	if exe, err := os.Executable(); err == nil {
		starts = append(starts, filepath.Dir(exe))
	}
	for _, s := range starts {
		for a := s; ; a = filepath.Dir(a) {
			c := filepath.Join(a, "toolchain", "bin")
			if _, err := os.Stat(filepath.Join(c, exeName("i686-elf-gcc"))); err == nil {
				return c, nil
			}
			if filepath.Dir(a) == a {
				break
			}
		}
	}
	return "", errors.New("no toolchain/bin with i686-elf-gcc above here; set H720_TOOLCHAIN")
}

// Tools are the programs the build runs.
type Tools struct{ CC, LD, ObjDump, Nasm string }

// FindTools resolves them.
func FindTools() (Tools, error) {
	bin, err := toolchainBin()
	if err != nil {
		return Tools{}, err
	}
	t := Tools{
		CC:      filepath.Join(bin, exeName("i686-elf-gcc")),
		LD:      filepath.Join(bin, exeName("i686-elf-ld")),
		ObjDump: filepath.Join(bin, exeName("i686-elf-objdump")),
	}
	if v := os.Getenv("H720_NASM"); v != "" {
		t.Nasm = v
	} else if p, err := exec.LookPath("nasm"); err == nil {
		t.Nasm = p
	} else if l := os.Getenv("LOCALAPPDATA"); l != "" {
		t.Nasm = filepath.Join(l, "bin", "NASM", exeName("nasm"))
	}
	for _, p := range []string{t.CC, t.LD, t.ObjDump, t.Nasm} {
		if _, err := os.Stat(p); err != nil {
			return Tools{}, fmt.Errorf("tool missing: %s", p)
		}
	}
	return t, nil
}

func run(name string, args ...string) (string, error) {
	var out bytes.Buffer
	c := exec.Command(name, args...)
	c.Stdout, c.Stderr = &out, &out
	err := c.Run()
	if err != nil {
		return out.String(), fmt.Errorf("%s %s: %v\n%s", filepath.Base(name), strings.Join(args, " "), err, out.String())
	}
	return out.String(), nil
}

// BuildELF compiles and links probe0 into dir/probe0.elf (jump selects the build with the countdown and dry jump).
func BuildELF(t Tools, srcDir, dir string, jump bool) (string, error) {
	lay, err := os.ReadFile(filepath.Join(srcDir, "layout.h"))
	if err != nil {
		return "", err
	}
	inc, err := LayoutInc(string(lay))
	if err != nil {
		return "", err
	}
	if err := os.WriteFile(filepath.Join(dir, "layout.inc"), []byte(inc), 0o644); err != nil {
		return "", err
	}
	var objs []string
	tr := filepath.Join(dir, "tramp.o")
	if _, err := run(t.Nasm, "-f", "elf32", "-I", dir+string(filepath.Separator), "-o", tr, filepath.Join(srcDir, "tramp.asm")); err != nil {
		return "", err
	}
	objs = append(objs, tr)
	j := "0"
	if jump {
		j = "1"
	}
	for _, c := range []string{"hw", "gfx", "main"} {
		o := filepath.Join(dir, c+".o")
		_, err := run(t.CC, "-std=gnu11", "-O2", "-Wall", "-Wextra", "-Werror", "-ffreestanding", "-fno-pic", "-fno-pie", "-fno-stack-protector",
			"-fno-asynchronous-unwind-tables", "-fno-builtin", "-fno-tree-loop-distribute-patterns",
			"-march=i686", "-mno-mmx", "-mno-sse", "-mno-sse2", "-mno-80387", "-DPROBE_JUMP="+j, "-I", srcDir,
			"-c", "-o", o, filepath.Join(srcDir, c+".c"))
		if err != nil {
			return "", err
		}
		objs = append(objs, o)
	}
	elfPath := filepath.Join(dir, "probe0.elf")
	args := append([]string{"-m", "elf_i386", "-T", filepath.Join(srcDir, "probe0.ld"), "-nostdlib", "-z", "max-page-size=0x1000", "-o", elfPath}, objs...)
	if _, err := run(t.LD, args...); err != nil {
		return "", err
	}
	return elfPath, nil
}

var simdRe = regexp.MustCompile(`\b(xmm[0-9]+|ymm[0-9]+|mm[0-7]|st\([0-7]\)|st)\b`)

// simdLine says whether one objdump -d line (address, tab, bytes, tab, instruction) is an x87, MMX or SSE instruction: an instruction name
// starting with f (every x87 mnemonic does, and no integer one does), or an mm, xmm, ymm or st register operand.
func simdLine(l string) bool {
	parts := strings.SplitN(l, "\t", 3)
	if len(parts) < 3 {
		return false
	}
	f := strings.Fields(parts[2])
	for len(f) > 0 && (f[0] == "lock" || strings.HasPrefix(f[0], "rep") || f[0] == "data16" || f[0] == "addr16") {
		f = f[1:]
	}
	if len(f) == 0 {
		return false
	}
	if strings.HasPrefix(f[0], "f") || strings.HasPrefix(f[0], "emms") {
		return true
	}
	return simdRe.MatchString(strings.Join(f[1:], " "))
}

// CheckNoSIMD disassembles the linked file and reports any x87, MMX or SSE instruction or register. A real check of the output.
func CheckNoSIMD(t Tools, elfPath string) error {
	out, err := run(t.ObjDump, "-d", "-M", "intel", elfPath)
	if err != nil {
		return err
	}
	var bad []string
	for _, l := range strings.Split(out, "\n") {
		if simdLine(l) {
			bad = append(bad, strings.TrimSpace(l))
		}
	}
	if len(bad) > 0 {
		if len(bad) > 5 {
			bad = bad[:5]
		}
		return fmt.Errorf("x87/MMX/SSE found in the output:\n%s", strings.Join(bad, "\n"))
	}
	return nil
}
