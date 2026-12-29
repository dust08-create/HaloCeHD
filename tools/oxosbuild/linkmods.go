package main

import (
	"bytes"
	"encoding/binary"
	"fmt"
	"maps"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
)

// runIn runs a command in dir; its output is returned (and shown on failure).
func runIn(dir, name string, args ...string) (string, error) {
	cmd := exec.Command(name, args...)
	cmd.Dir = dir
	var buf bytes.Buffer
	cmd.Stdout, cmd.Stderr = &buf, &buf
	if err := cmd.Run(); err != nil {
		return buf.String(), fmt.Errorf("%s %s: %w\n%s", filepath.Base(name), strings.Join(args[:min(len(args), 4)], " "), err, buf.String())
	}
	return buf.String(), nil
}

var mapLine = regexp.MustCompile(`^\s*[0-9a-f]{4}:[0-9a-f]{8}\s+(\S+)\s+([0-9a-f]{16})\s`)

// kernelMapSymbols is {name: address} of the kernel map's public symbols.
func kernelMapSymbols(path string) (map[string]uint64, error) {
	b, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	syms := map[string]uint64{}
	for _, line := range strings.Split(string(b), "\n") {
		if m := mapLine.FindStringSubmatch(line); m != nil {
			v, _ := strconv.ParseUint(m[2], 16, 64)
			syms[m[1]] = v
		}
	}
	return syms, nil
}

type addrRange struct{ start, end uint64 }

// discardableRanges: the kernel image's discardable (boot-only) sections, as addresses.
func discardableRanges(exe string) ([]addrRange, error) {
	b, err := os.ReadFile(exe)
	if err != nil {
		return nil, err
	}
	p, err := parsePE(exe, b)
	if err != nil {
		return nil, err
	}
	var r []addrRange
	for _, s := range p.sections {
		if binary.LittleEndian.Uint32(b[s.hdr+36:])&0x02000000 != 0 { // IMAGE_SCN_MEM_DISCARDABLE
			r = append(r, addrRange{uint64(p.imageBase()) + uint64(s.va), uint64(p.imageBase()) + uint64(s.va) + uint64(s.vsize)})
		}
	}
	return r, nil
}

// neededSymbols are the symbols the objects use and do not define.
func neededSymbols(dir, nm string, objects []string) ([]string, error) {
	cmd := exec.Command(nm, objects...)
	cmd.Dir = dir
	out, err := cmd.Output()
	if err != nil {
		return nil, fmt.Errorf("%s: %w", nm, err)
	}
	defined, undefined := map[string]bool{}, map[string]bool{}
	for _, line := range strings.Split(string(out), "\n") {
		f := strings.Fields(line)
		var typ, name string
		switch len(f) {
		case 2:
			typ, name = f[0], f[1]
		case 3:
			typ, name = f[1], f[2]
		default:
			continue
		}
		if len(typ) != 1 || !(typ[0] >= 'A' && typ[0] <= 'Z' || typ[0] >= 'a' && typ[0] <= 'z') {
			continue
		}
		if typ == "U" {
			undefined[name] = true
		} else {
			defined[name] = true
		}
	}
	var r []string
	for _, n := range slices.Sorted(maps.Keys(undefined)) {
		if !defined[n] {
			r = append(r, n)
		}
	}
	return r, nil
}

// linkKernelModules links the kernel modules into one image against a built kernel. They run at their own fixed address (base) and call the kernel
// directly: every symbol their objects use but do not define is looked up in the kernel's map and given to the modules' link as an absolute symbol at the
// kernel's address. A symbol the kernel does not have, or one in its boot-only sections (freed before the first title), stops the build. The entry point
// is XkKernelModulesEntry. Port of tools/link_kernel_modules.py; the ELF copy of the debug info (GNU objcopy) is not made.
type modulesLink struct {
	Dir                     string // working folder of the tools
	Kernel, Map, Out        string
	Base                    uint32
	Linker, CC, Objcopy, Nm string
	Objects                 []string
}

func (l modulesLink) run() error {
	kernel, err := kernelMapSymbols(l.Map)
	if err != nil {
		return err
	}
	boot, err := discardableRanges(l.Kernel)
	if err != nil {
		return err
	}
	need, err := neededSymbols(l.Dir, l.Nm, l.Objects)
	if err != nil {
		return err
	}
	var lines, errs []string
	for _, name := range need {
		addr, ok := kernel[name]
		if !ok {
			errs = append(errs, name+": not in the kernel")
			continue
		}
		inBoot := false
		for _, r := range boot {
			inBoot = inBoot || r.start <= addr && addr < r.end
		}
		if inBoot {
			errs = append(errs, name+": in the kernel's boot-only memory (freed before the first title)")
			continue
		}
		lines = append(lines, fmt.Sprintf("    .globl \"%s\"\n    .set \"%s\", %#x\n", name, name, addr))
	}
	if len(errs) > 0 {
		return fmt.Errorf("the kernel modules use\n  %s", strings.Join(errs, "\n  "))
	}
	work, err := os.MkdirTemp("", "oxosbuild-mods")
	if err != nil {
		return err
	}
	defer os.RemoveAll(work)
	src, symbols := filepath.Join(work, "kernel_symbols.S"), filepath.Join(work, "kernel_symbols.obj")
	if err := os.WriteFile(src, []byte("// The kernel's addresses for the kernel modules (oxosbuild).\n"+strings.Join(lines, "")), 0o644); err != nil {
		return err
	}
	if _, err := runIn(l.Dir, l.CC, "--target=i386-pc-win32", "-c", src, "-o", symbols); err != nil {
		return err
	}
	stem := strings.TrimSuffix(l.Out, filepath.Ext(l.Out))
	debug := stem + ".dbg.exe"
	args := append([]string{"/DRIVER", "/NODEFAULTLIB", "/ENTRY:XkKernelModulesEntry", "/SUBSYSTEM:NATIVE", fmt.Sprintf("/BASE:%#x", l.Base), "/FIXED", "/ALIGN:0x20",
		"/FILEALIGN:0x20", "/MERGE:.rdata=.text", "/MERGE:.bss=.data", "/SAFESEH:NO", "/Brepro", "/DEBUG:DWARF", "/OPT:REF", "/OPT:ICF",
		"/MAP:" + stem + ".map", "/OUT:" + debug}, l.Objects...)
	if _, err := runIn(l.Dir, l.Linker, append(args, symbols)...); err != nil {
		return err
	}
	// The image is the link stripped of its debug info.
	if _, err := runIn(l.Dir, l.Objcopy, "--strip-all", debug, l.Out); err != nil {
		return err
	}
	fmt.Printf("%s: kernel modules at %#x, %d kernel symbols\n", l.Out, l.Base, len(lines))
	return nil
}
