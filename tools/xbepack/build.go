package main

import (
	"bytes"
	"crypto/sha256"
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

// Prog describes one loader program: its own directory (layout.h, imports.h, tramp.asm, <name>.ld, its C files) and the C files it shares
// from loader/common, in link order (the trampoline's object first).
type Prog struct {
	Name   string   // "probe0", "probe1": names the linker script and the ELF
	Src    string   // the program's directory
	Common string   // loader/common
	C      []string // C files in link order: a bare name is taken from Src unless it starts with "common/"
	Defs   []string // -D options
	Inc    []string // extra include directories (the generated expect.h of probe1)
}

// Probe0 is the program of #776; the two files built from it must stay byte for byte what the owner already ran.
func Probe0(srcDir string, jump bool) Prog {
	j := "0"
	if jump {
		j = "1"
	}
	return Prog{Name: "probe0", Src: srcDir, Common: filepath.Join(srcDir, "..", "common"), C: []string{"common/hw", "common/gfx", "main"}, Defs: []string{"-DPROBE_JUMP=" + j}}
}

// BuildELF compiles and links probe0 into dir/probe0.elf (jump selects the build with the countdown and dry jump).
func BuildELF(t Tools, srcDir, dir string, jump bool) (string, error) {
	return BuildProg(t, Probe0(srcDir, jump), dir)
}

// BuildProg compiles and links a program into dir/<name>.elf.
func BuildProg(t Tools, p Prog, dir string) (string, error) {
	lay, err := os.ReadFile(filepath.Join(p.Src, "layout.h"))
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
	if _, err := run(t.Nasm, "-f", "elf32", "-I", dir+string(filepath.Separator), "-o", tr, filepath.Join(p.Src, "tramp.asm")); err != nil {
		return "", err
	}
	objs = append(objs, tr)
	for _, c := range p.C {
		path := filepath.Join(p.Src, c+".c")
		if strings.HasPrefix(c, "common/") {
			path = filepath.Join(p.Common, strings.TrimPrefix(c, "common/")+".c")
		}
		o := filepath.Join(dir, filepath.Base(c)+".o")
		args := []string{"-std=gnu11", "-O2", "-Wall", "-Wextra", "-Werror", "-ffreestanding", "-fno-pic", "-fno-pie", "-fno-stack-protector",
			"-fno-asynchronous-unwind-tables", "-fno-builtin", "-fno-tree-loop-distribute-patterns",
			"-march=i686", "-mno-mmx", "-mno-sse", "-mno-sse2", "-mno-80387"}
		args = append(args, p.Defs...)
		args = append(args, "-I", p.Src, "-I", p.Common)
		for _, d := range p.Inc {
			args = append(args, "-I", d)
		}
		args = append(args, "-c", "-o", o, path)
		if _, err := run(t.CC, args...); err != nil {
			return "", err
		}
		objs = append(objs, o)
	}
	elfPath := filepath.Join(dir, p.Name+".elf")
	args := append([]string{"-m", "elf_i386", "-T", filepath.Join(p.Src, p.Name+".ld"), "-nostdlib", "-z", "max-page-size=0x1000", "-o", elfPath}, objs...)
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
func CheckNoSIMD(t Tools, elfPath string) error { return CheckNoSIMDExcept(t, elfPath, "", "") }

var symHeadRe = regexp.MustCompile(`^[0-9a-f]+ <([^>]+)>:`)

// CheckNoSIMDExcept is CheckNoSIMD with one exception: exactly one instruction `allowOp` (a bare mnemonic, such as fninit) inside the function allowSym.
// probe1's trampoline resets the FPU once, after the point of no return, because the kernel's entry contract asks for it; everything before that point
// leaves the host's FPU state alone. Any other x87, MMX or SSE instruction, and that mnemonic anywhere else, is still refused, and a build without the
// one the exception names is refused too.
func CheckNoSIMDExcept(t Tools, elfPath, allowSym, allowOp string) error {
	out, err := run(t.ObjDump, "-d", "-M", "intel", elfPath)
	if err != nil {
		return err
	}
	var bad []string
	cur, allowed := "", 0
	for _, l := range strings.Split(out, "\n") {
		if m := symHeadRe.FindStringSubmatch(l); m != nil {
			cur = m[1]
			continue
		}
		if !simdLine(l) {
			continue
		}
		if allowOp != "" && (cur == allowSym || strings.HasPrefix(cur, allowSym+".")) { // nasm's local labels (tramp_start.good) belong to it
			if parts := strings.SplitN(l, "\t", 3); len(parts) == 3 && strings.TrimSpace(parts[2]) == allowOp {
				allowed++
				continue
			}
		}
		bad = append(bad, strings.TrimSpace(l)+"   (in <"+cur+">)")
	}
	if allowOp != "" && allowed != 1 {
		bad = append(bad, fmt.Sprintf("expected exactly one %s in %s, found %d", allowOp, allowSym, allowed))
	}
	if len(bad) > 0 {
		if len(bad) > 5 {
			bad = bad[:5]
		}
		return fmt.Errorf("x87/MMX/SSE found in the output:\n%s", strings.Join(bad, "\n"))
	}
	return nil
}

// Probe1 is the program of #780: the loader that reads our kernel file and starts it. The generated expect.h (ExpectH) is found in incDir.
func Probe1(srcDir, incDir string) Prog {
	return Prog{Name: "probe1", Src: srcDir, Common: filepath.Join(srcDir, "..", "common"),
		C: []string{"common/hw", "common/gfx", "common/check", "kfile", "parts", "game", "stage", "main"}, Inc: []string{incDir}}
}

// Probe1Dry is the same program built with PROBE_DRY=1 (#780 level 2): it asks the host kernel for its partitions, shows them and writes a small result block
// the PC can read, and starts nothing.
func Probe1Dry(srcDir, incDir string) Prog {
	p := Probe1(srcDir, incDir)
	p.Defs = []string{"-DPROBE_DRY=1"}
	p.C = append(append([]string(nil), p.C...), "ata") // the drive-mode look (#786) is in the dry build only
	return p
}

// ExpectH is the header the build derives from the kernel file and the key block file: the size and the SHA-256 of each, which the loader compares with
// what it reads from the console's disk. It holds no byte of either file.
func ExpectH(kernel, keys []byte) string {
	var b strings.Builder
	b.WriteString("/* generated by tools/xbepack probe1: the size and SHA-256 of the kernel file and of the key block file, nothing else of them */\n")
	for _, f := range []struct {
		prefix string
		data   []byte
	}{{"EXPECT", kernel}, {"EXPECT_KEYS", keys}} {
		sum := sha256.Sum256(f.data)
		fmt.Fprintf(&b, "#define %s_SIZE %du\n#define %s_SHA256 ", f.prefix, len(f.data), f.prefix)
		for i, c := range sum {
			if i > 0 {
				b.WriteString(", ")
			}
			fmt.Fprintf(&b, "0x%02x", c)
		}
		b.WriteString("\n")
	}
	return b.String()
}

// BuildProbe1 compiles and links probe1 for one kernel file and key block file into dir/probe1.elf.
func BuildProbe1(t Tools, srcDir, dir string, kernel, keys []byte) (string, error) {
	if err := os.WriteFile(filepath.Join(dir, "expect.h"), []byte(ExpectH(kernel, keys)), 0o644); err != nil {
		return "", err
	}
	return BuildProg(t, Probe1(srcDir, dir), dir)
}

// BuildProbe1Dry compiles and links the dry build (Probe1Dry) into dir/probe1.elf. It reads neither file at run time; main.c still includes the generated
// expect.h, so the same two files are given.
func BuildProbe1Dry(t Tools, srcDir, dir string, kernel, keys []byte) (string, error) {
	if err := os.WriteFile(filepath.Join(dir, "expect.h"), []byte(ExpectH(kernel, keys)), 0o644); err != nil {
		return "", err
	}
	return BuildProg(t, Probe1Dry(srcDir, dir), dir)
}
