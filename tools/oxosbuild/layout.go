package main

import (
	"bytes"
	"errors"
	"fmt"
	"maps"
	"os"
	"os/exec"
	"path"
	"regexp"
	"slices"
	"strconv"
	"strings"
)

// The kernel layout check after the link (was tools/check_kernel_layout.py, same rules; #831):
//  1. Boot-only memory (spec/oxos_internal/18): the boot-only sections (.xka data, .xkb code) are freed before the first title starts, so kept code must not
//     use them. Every global symbol the map places in a boot-only section must be absent from every other object, except the boot objects (BOOT_OBJS) and the
//     boot-only functions kept code calls during a cold boot (BOOT_ENTRIES), both read from kernel/Makefile.
//  2. The quick-reboot copy of .data (arch/entry.S, KI_DATA_COPY_SIZE): the initialised part of .data must fit.
//  3. The title-start call (spec/oxos_internal/23): exactly one `call [0x00010128]` below 0x8003AF90, outside the boot-only sections, and none of the two
//     other calls dashboards search for.
//  4. Tables a bus master reads by physical address must not cross a 64 KB boundary (the IDE PRD table).
//  5. No static constructors (a .CRT section): the kernel never runs them.

const (
	titleScanEnd = 0x8003AF90
	maxLayoutImg = 64 << 20 // a PE section placed beyond this is a fault, not an allocation
)

var (
	titleCall  = []byte{0xff, 0x15, 0x28, 0x01, 0x01, 0x00}
	otherCalls = [][]byte{{0xff, 0x15, 0x10, 0x00, 0x00, 0x80}, {0xff, 0x15, 0x0c, 0x00, 0x00, 0x80}}
	// no64KCrossing: name below namespace xk -> bytes.
	no64KCrossing = map[string]uint64{"hardware::ide::PrdTable": 33 * 8}

	reBootSection = regexp.MustCompile(`^\s*([0-9a-f]{4}):[0-9a-f]{8} [0-9a-f]{8}H (\.xka|\.xkb)\S*`)
	reXkfSection  = regexp.MustCompile(`^\s*([0-9a-f]{4}):[0-9a-f]{8} [0-9a-f]{8}H (\.xkf_(?:dvd|exf|vdv))\S*`)
	// xkfAllow lists the resident/peer objects permitted to reference symbols inside each conditional .xkf_* section (guarded by XkfHas*).
	xkfAllow = map[string][]string{
		".xkf_exf": {"volume_exfat.obj", "directory_exfat.obj", "mount.obj", "volume.obj", "dispatch.obj", "init.obj"},
		".xkf_vdv": {"virtual_disc.obj", "init.obj"},
		".xkf_dvd": {"dvd_drive.obj", "xdvdfs.obj", "mount.obj", "virtual_disc.obj", "init.obj"},
	}
	reMapSymbol   = regexp.MustCompile(`^\s*([0-9a-f]{4}):[0-9a-f]{8}\s+(\S+)\s+[0-9a-f]{16}\s+(?:\S+\s+)*?(\S+\.obj)\s*$`)
	reMapAddr     = regexp.MustCompile(`^\s*[0-9a-f]{4}:[0-9a-f]{8}\s+(\S+)\s+([0-9a-f]{16})\s`)
	reQualified   = regexp.MustCompile(`^\?([A-Za-z0-9_]+)@((?:[A-Za-z0-9_]+@)+)@`)
	rePlainName   = regexp.MustCompile(`^[?_]*([A-Za-z0-9_]*)`)
	reNmLine      = regexp.MustCompile(`^(.+?\.obj):(?:[0-9a-f]+)?\s+([A-Z])\s+(\S+)$`)
)

// layoutConfig is what `oxosbuild layout` needs.
type layoutConfig struct {
	Exe, Map    string   // the linked kernel (stripped or not) and its map
	Nm          string   // llvm-nm
	Dir         string   // working folder of nm; Objects are relative to it
	BootObjs    []string // object file names (splash.obj ...)
	BootEntries []string // boot-only functions kept code may call, as namespace::name below xk
	DataCopy    uint32   // KI_DATA_COPY_SIZE
	Objects     []string // the kernel's objects
}

// layoutQualifiedName is the name of a namespaced C++ symbol below namespace xk ("?Name@storage@xk@@..." -> "storage::Name"), else "".
func layoutQualifiedName(symbol string) string {
	m := reQualified.FindStringSubmatch(symbol)
	if m == nil {
		return ""
	}
	scopes := strings.Split(strings.TrimRight(m[2], "@"), "@")
	slices.Reverse(scopes)
	if scopes[0] == "xk" {
		scopes = scopes[1:]
	}
	return strings.Join(append(scopes, m[1]), "::")
}

func mapLines(file string) ([]string, error) {
	b, err := os.ReadFile(file)
	if err != nil {
		return nil, err
	}
	return strings.Split(strings.ReplaceAll(string(b), "\r", ""), "\n"), nil
}

// bootOnlyUsers returns how many boot-only symbols the map has and the lines for those used by objects that may not use them.
func bootOnlyUsers(c *layoutConfig, lines []string) (int, []string, error) {
	boot := map[string]bool{}
	for _, o := range c.BootObjs {
		boot[o] = true
	}
	entries := map[string]bool{}
	for _, e := range c.BootEntries {
		entries[e] = true
	}
	sections := map[string]bool{}
	bootSyms := map[string]string{}
	for _, line := range lines {
		if m := reBootSection.FindStringSubmatch(line); m != nil {
			sections[m[1]] = true
			continue
		}
		m := reMapSymbol.FindStringSubmatch(line)
		if m != nil && sections[m[1]] && !entries[rePlainName.FindStringSubmatch(m[2])[1]] && !entries[layoutQualifiedName(m[2])] {
			bootSyms[m[2]] = m[3]
		}
	}
	used := map[string]map[string]bool{}
	if len(c.Objects) > 0 && len(bootSyms) > 0 {
		cmd := exec.Command(c.Nm, append([]string{"-A"}, c.Objects...)...)
		cmd.Dir = c.Dir
		var stderr bytes.Buffer
		cmd.Stderr = &stderr
		out, err := cmd.Output()
		if err != nil {
			return 0, nil, fmt.Errorf("%s -A: %w\n%s", c.Nm, err, stderr.String())
		}
		for _, line := range strings.Split(strings.ReplaceAll(string(out), "\r", ""), "\n") {
			if m := reNmLine.FindStringSubmatch(line); m != nil {
				if _, ok := bootSyms[m[3]]; ok {
					if used[m[3]] == nil {
						used[m[3]] = map[string]bool{}
					}
					used[m[3]][m[1]] = true
				}
			}
		}
	}
	var bad []string
	for _, sym := range slices.Sorted(maps.Keys(bootSyms)) {
		owner := bootSyms[sym]
		for _, o := range slices.Sorted(maps.Keys(used[sym])) {
			if b := path.Base(strings.ReplaceAll(o, "\\", "/")); b != owner && !boot[b] {
				bad = append(bad, fmt.Sprintf("  %s (boot-only, from %s) is used by %s", sym, owner, o))
			}
		}
	}
	return len(bootSyms), bad, nil
}

// xkfErrors enforces 4 KB page alignment, zero page-aliasing, and guarded caller rules for .xkf_dvd/.xkf_exf/.xkf_vdv (#1413).
func xkfErrors(c *layoutConfig, p *pe, lines []string) ([]string, uint32, error) {
	base := p.imageBase()
	type rng struct {
		name   string
		lo, hi uint64
	}
	var xkfs, others []rng
	var xkfPages uint32
	var errs []string
	for _, s := range p.sections {
		lo, hi := uint64(base)+uint64(s.va), uint64(base)+uint64(s.va)+uint64(s.vsize)
		if _, ok := xkfAllow[s.name]; ok {
			if s.va&0xFFF != 0 || s.vsize == 0 || s.vsize&0xFFF != 0 {
				errs = append(errs, fmt.Sprintf("%s [%#x..%#x) is not 4 KB page-aligned", s.name, lo, hi))
			}
			xkfs = append(xkfs, rng{s.name, lo, hi})
			xkfPages += (s.vsize + 0xFFF) >> 12
		} else if s.vsize != 0 {
			others = append(others, rng{s.name, lo &^ 0xFFF, (hi + 0xFFF) &^ 0xFFF})
		}
	}
	for i, a := range xkfs {
		for _, b := range xkfs[i+1:] {
			if a.lo < b.hi && b.lo < a.hi {
				errs = append(errs, fmt.Sprintf("%s overlaps %s on a 4 KB page", a.name, b.name))
			}
		}
		for _, o := range others {
			if a.lo < o.hi && o.lo < a.hi {
				errs = append(errs, fmt.Sprintf("%s shares a 4 KB page with %s", a.name, o.name))
			}
		}
	}
	secGrp := map[string]string{}
	xkfSyms := map[string]string{}
	xkfBounds := map[string]uint64{}
	for _, line := range lines {
		if m := reXkfSection.FindStringSubmatch(line); m != nil {
			secGrp[m[1]] = m[2]
		} else if m := reMapSymbol.FindStringSubmatch(line); m != nil && secGrp[m[1]] != "" {
			xkfSyms[m[2]] = secGrp[m[1]]
		}
		if m := reMapAddr.FindStringSubmatch(line); m != nil && strings.HasPrefix(m[1], "_xkf_") {
			if v, err := strconv.ParseUint(m[2], 16, 64); err == nil {
				xkfBounds[m[1]] = v
			}
		}
	}
	for _, pair := range [][2]string{{"_xkf_dvd_start", "_xkf_dvd_end"}, {"_xkf_exfat_start", "_xkf_exfat_end"}, {"_xkf_vdvd_start", "_xkf_vdvd_end"}} {
		lo, ok1 := xkfBounds[pair[0]]
		hi, ok2 := xkfBounds[pair[1]]
		if (ok1 || ok2) && (!ok1 || !ok2 || lo&0xFFF != 0 || hi&0xFFF != 0 || hi <= lo) {
			errs = append(errs, fmt.Sprintf("%s..%s [%#x..%#x) is not 4 KB page-aligned", pair[0], pair[1], lo, hi))
		}
	}
	if len(c.Objects) > 0 && len(xkfSyms) > 0 {
		cmd := exec.Command(c.Nm, append([]string{"-A"}, c.Objects...)...)
		cmd.Dir = c.Dir
		out, err := cmd.Output()
		if err != nil {
			return nil, 0, fmt.Errorf("%s -A: %w", c.Nm, err)
		}
		for _, line := range strings.Split(strings.ReplaceAll(string(out), "\r", ""), "\n") {
			if m := reNmLine.FindStringSubmatch(line); m != nil && m[2] == "U" {
				if grp := xkfSyms[m[3]]; grp != "" {
					if b := path.Base(strings.ReplaceAll(m[1], "\\", "/")); !slices.Contains(xkfAllow[grp], b) {
						errs = append(errs, fmt.Sprintf("  %s (%s) referenced outside guarded wrappers by %s", m[3], grp, m[1]))
					}
				}
			}
		}
	}
	return errs, xkfPages, nil
}

// crossingErrors lists the tables of no64KCrossing that cross a 64 KB boundary, or are not in the map.
func crossingErrors(lines []string) []string {
	found := map[string]uint64{}
	for _, line := range lines {
		if m := reMapAddr.FindStringSubmatch(line); m != nil {
			if n := layoutQualifiedName(m[1]); n != "" {
				if _, ok := no64KCrossing[n]; ok {
					if v, err := strconv.ParseUint(m[2], 16, 64); err == nil {
						found[n] = v
					}
				}
			}
		}
	}
	var errs []string
	for _, n := range slices.Sorted(maps.Keys(no64KCrossing)) {
		size := no64KCrossing[n]
		a, ok := found[n]
		switch {
		case !ok:
			errs = append(errs, fmt.Sprintf("%s is not in the map (renamed? update no64KCrossing)", n))
		case a>>16 != (a+size-1)>>16:
			errs = append(errs, fmt.Sprintf("%s at %#x (%#x bytes) crosses a 64 KB boundary, which its bus master cannot read across", n, a, size))
		}
	}
	return errs
}

// titleCallErrors checks the title-start call; calls are the addresses found.
func titleCallErrors(p *pe) (errs []string, calls []uint32, err error) {
	base := p.imageBase()
	hs := p.sizeOfHeaders()
	if int(hs) > len(p.data) {
		return nil, nil, errors.New("SizeOfHeaders out of range")
	}
	if base > titleScanEnd {
		return nil, nil, fmt.Errorf("image base %#x above the title-call scan range", base)
	}
	image := append([]byte{}, p.data[:hs]...)
	type rng struct{ lo, hi uint64 }
	var bootR []rng
	for _, s := range p.sections {
		end := uint64(s.va) + uint64(s.vsize)
		if end > maxLayoutImg {
			return nil, nil, fmt.Errorf("section %s ends at %#x, beyond the %#x limit", s.name, end, maxLayoutImg)
		}
		if uint64(len(image)) < end {
			image = append(image, make([]byte, end-uint64(len(image)))...)
		}
		n := min(s.rawsz, s.vsize)
		copy(image[s.va:], p.data[s.rawpt:uint64(s.rawpt)+uint64(n)])
		if s.name == ".xka" || s.name == ".xkb" {
			bootR = append(bootR, rng{uint64(base) + uint64(s.va), uint64(base) + end})
		}
	}
	window := image[:min(len(image), int(titleScanEnd-base+5))]
	find := func(pat []byte) []uint32 {
		var hits []uint32
		for off := 0; ; {
			i := bytes.Index(window[off:], pat)
			if i < 0 {
				return hits
			}
			hits = append(hits, base+uint32(off+i))
			off += i + 1
		}
	}
	hex := func(a []uint32) string {
		s := make([]string, len(a))
		for i, v := range a {
			s[i] = fmt.Sprintf("%#x", v)
		}
		return "[" + strings.Join(s, ", ") + "]"
	}
	calls = find(titleCall)
	if len(calls) != 1 {
		errs = append(errs, fmt.Sprintf("%d title-start calls (FF 15 28 01 01 00) below %#x: %s, need exactly one (src/titles/title_loader.cpp titles::TitleThread)",
			len(calls), titleScanEnd, hex(calls)))
	} else {
		for _, r := range bootR {
			if r.lo <= uint64(calls[0]) && uint64(calls[0]) < r.hi {
				errs = append(errs, fmt.Sprintf("the title-start call at %#x is in a boot-only section", calls[0]))
				break
			}
		}
	}
	for _, o := range otherCalls {
		if h := find(o); len(h) > 0 {
			errs = append(errs, fmt.Sprintf("% x found at %s: dashboards would patch it", o, hex(h)))
		}
	}
	return errs, calls, nil
}

// checkLayout runs every rule; a fault comes back as an error listing all of them. The first result is the summary to print on success.
func checkLayout(c *layoutConfig) (string, error) {
	exe, err := os.ReadFile(c.Exe)
	if err != nil {
		return "", err
	}
	p, err := parsePE(c.Exe, exe)
	if err != nil {
		return "", err
	}
	lines, err := mapLines(c.Map)
	if err != nil {
		return "", err
	}
	var errs []string
	count, bad, err := bootOnlyUsers(c, lines)
	if err != nil {
		return "", err
	}
	if len(bad) > 0 {
		errs = append(errs, "boot-only code or data used by kept code (make it static, or move it out of the boot-only file):\n"+strings.Join(bad, "\n"))
	}
	var data, crt *peSection
	for i := range p.sections {
		switch p.sections[i].name {
		case ".data":
			if data == nil {
				data = &p.sections[i]
			}
		case ".CRT":
			if crt == nil {
				crt = &p.sections[i]
			}
		}
	}
	if data == nil {
		return "", fmt.Errorf("%s: no .data section", c.Exe)
	}
	init := min((uint64(data.rawsz)+0xF)&^0xF, uint64(data.vsize)) // as the BIOS packer flattens it
	if init > uint64(c.DataCopy) {
		errs = append(errs, fmt.Sprintf("the initialised .data is %#x bytes, more than the quick-reboot copy holds (%#x, KI_DATA_COPY_SIZE in src/arch/entry.S)", init, c.DataCopy))
	}
	if crt != nil && crt.vsize != 0 {
		errs = append(errs, fmt.Sprintf("static constructors (%d bytes of .CRT): the kernel never runs them, so those variables would stay zero; initialise them with constants (no function calls)", crt.vsize))
	}
	callErrs, calls, err := titleCallErrors(p)
	if err != nil {
		return "", err
	}
	errs = append(errs, callErrs...)
	errs = append(errs, crossingErrors(lines)...)
	xkfErrs, xkfPages, err := xkfErrors(c, p, lines)
	if err != nil {
		return "", err
	}
	errs = append(errs, xkfErrs...)
	if len(errs) > 0 {
		return "", errors.New("kernel layout check failed:\n" + strings.Join(errs, "\n"))
	}
	// The kept image runs from the base to the first boot-only .xka section.
	end, pages, spare := p.imageBase(), uint32(0), uint32(0)
	for _, s := range p.sections {
		if s.name == ".xka" {
			end = p.imageBase() + s.va
			pages = (s.va + 0xFFF) >> 12
			spare = (pages << 12) - s.va
			break
		}
	}
	return fmt.Sprintf("kernel layout: %d boot-only symbols, none used by kept code; %d reclaimable .xkf_* pages; .data initialiser %#x of %#x bytes; title-start call at %#x; DMA tables inside 64 KB regions\n"+
		"kept image: ends at %#x, %d pages, %d bytes spare in the last page (one more page costs a title a page)", count, xkfPages, init, c.DataCopy, calls[0], end, pages, spare), nil
}

var (
	reMakeAny  = regexp.MustCompile(`^(BOOT_OBJS|BOOT_ENTRIES)\s*(\+=|\?=|::=|:=|=)\s*(.*)$`)
	reDataCopy = regexp.MustCompile(`(?m)^#define KI_DATA_COPY_SIZE (0x[0-9A-Fa-f]+)`)
)

// layoutFromTree reads what the Makefile passed the Python check: BOOT_OBJS and BOOT_ENTRIES (kernel/Makefile; lists grow by `X := $(X),more`) and
// KI_DATA_COPY_SIZE (kernel/src/arch/entry.S).
func layoutFromTree(kdir string, c *layoutConfig) error {
	mk, err := os.ReadFile(kdir + "/Makefile")
	if err != nil {
		return err
	}
	lists := map[string]string{}
	for _, line := range strings.Split(strings.ReplaceAll(string(mk), "\r", ""), "\n") {
		if m := reMakeAny.FindStringSubmatch(line); m != nil {
			name, op, val := m[1], m[2], strings.TrimSpace(m[3])
			if op != ":=" {
				return fmt.Errorf("kernel/Makefile: %s uses %q; layout.go reads only `:=` lines (update tools/oxosbuild/layout.go)", name, op)
			}
			rest, hasPrefix := strings.CutPrefix(val, "$("+name+"),")
			if strings.HasSuffix(val, "\\") || strings.Contains(val, "#") || strings.Contains(rest, "$(") {
				return fmt.Errorf("kernel/Makefile: %s line %q has a continuation, comment or variable layout.go does not read (update tools/oxosbuild/layout.go)", name, line)
			}
			if hasPrefix {
				rest = lists[name] + "," + rest
			}
			lists[name] = strings.TrimPrefix(rest, ",")
		}
	}
	for _, s := range strings.Split(lists["BOOT_OBJS"], ",") {
		if s != "" {
			c.BootObjs = append(c.BootObjs, s)
		}
	}
	for _, s := range strings.Split(lists["BOOT_ENTRIES"], ",") {
		if s != "" {
			c.BootEntries = append(c.BootEntries, s)
		}
	}
	if len(c.BootObjs) == 0 || len(c.BootEntries) == 0 {
		return errors.New("kernel/Makefile: no BOOT_OBJS or BOOT_ENTRIES (renamed? update tools/oxosbuild/layout.go)")
	}
	asm, err := os.ReadFile(kdir + "/src/arch/entry.S")
	if err != nil {
		return err
	}
	m := reDataCopy.FindSubmatch(asm)
	if m == nil {
		return errors.New("src/arch/entry.S: no KI_DATA_COPY_SIZE")
	}
	v, err := strconv.ParseUint(string(m[1]), 0, 32)
	c.DataCopy = uint32(v)
	return err
}
