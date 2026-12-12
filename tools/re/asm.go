package main

import (
	"bytes"
	"encoding/binary"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"strings"
)

// asm: disassemble COUNT instructions at a virtual address of the local base xbe (never committed).
// The retired re.py used capstone; stdlib Go has no x86 decoder, so the listing comes from the
// toolchain's i686-elf-objdump (Intel syntax), reformatted to the old column layout.

type xbeSection struct {
	name  string
	va    uint32
	data  []byte
	vsize uint32
}

func loadXBE(path string) ([]xbeSection, error) {
	d, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	if len(d) < 0x124 {
		return nil, fmt.Errorf("asm: %s is not an xbe", path)
	}
	le := binary.LittleEndian
	base := le.Uint32(d[0x104:])
	ns := le.Uint32(d[0x11C:])
	sh := int64(le.Uint32(d[0x120:])) - int64(base)
	var secs []xbeSection
	for i := int64(0); i < int64(ns); i++ {
		o := sh + i*56
		if o < 0 || o+24 > int64(len(d)) {
			return nil, fmt.Errorf("asm: bad section table in %s", path)
		}
		va, ra, rs, nm := le.Uint32(d[o+4:]), le.Uint32(d[o+12:]), le.Uint32(d[o+16:]), le.Uint32(d[o+20:])
		no := int64(nm) - int64(base)
		if no < 0 || no >= int64(len(d)) || int64(ra)+int64(rs) > int64(len(d)) {
			return nil, fmt.Errorf("asm: bad section table in %s", path)
		}
		end := bytes.IndexByte(d[no:], 0)
		if end < 0 {
			return nil, fmt.Errorf("asm: bad section name in %s", path)
		}
		secs = append(secs, xbeSection{string(d[no : no+int64(end)]), va, d[ra : ra+rs], le.Uint32(d[o+8:])})
	}
	return secs, nil
}

var objdumpLine = regexp.MustCompile(`^\s*([0-9a-f]+):\t([0-9a-f ]+?)\s*(?:\t(.*))?$`)

// intelSpacing turns objdump's "[eax*4+0x209030]" into the capstone layout "[eax*4 + 0x209030]".
func intelSpacing(s string) string {
	var sb strings.Builder
	depth := 0
	for i := 0; i < len(s); i++ {
		switch c := s[i]; {
		case c == '[':
			depth++
			sb.WriteByte(c)
		case c == ']':
			depth--
			sb.WriteByte(c)
		case depth > 0 && (c == '+' || c == '-'):
			sb.WriteString(" " + string(c) + " ")
		case c == ',':
			sb.WriteString(", ")
		default:
			sb.WriteByte(c)
		}
	}
	t := strings.ToLower(sb.String())
	t = dsAbs.ReplaceAllString(t, "[$1]") // objdump prints ds:0xADDR where capstone has [0xADDR]
	// A 32-bit negative is rewritten only for a plain immediate operand: never inside [..]
	// (address or displacement) and never for a branch target.
	mnem, _, _ := strings.Cut(t, " ")
	branch := mnem == "call" || strings.HasPrefix(mnem, "j") || strings.HasPrefix(mnem, "loop")
	var res strings.Builder
	last, d := 0, 0
	for _, loc := range immediate.FindAllStringIndex(t, -1) {
		for _, c := range t[last:loc[0]] {
			if c == '[' {
				d++
			} else if c == ']' {
				d--
			}
		}
		res.WriteString(t[last:loc[0]])
		res.WriteString(capstoneNumber(t[loc[0]:loc[1]], d == 0 && !branch))
		last = loc[1]
	}
	res.WriteString(t[last:])
	t = res.String()
	if !strings.Contains(t, " ") {
		t += " " // capstone's "mnemonic op_str" always leaves a trailing space
	}
	return t
}

var dsAbs = regexp.MustCompile(`ds:(0x[0-9a-f]+)`)

var immediate = regexp.MustCompile(`\b0x([0-9a-f]+)\b`)

// capstoneNumber prints 0..9 in decimal, larger in hex, and a 32-bit negative as -N, like capstone.
func capstoneNumber(s string, imm bool) string {
	v, ok := parseHex(s)
	if !ok {
		return s
	}
	neg := ""
	if imm && v >= 0xffffff00 && v <= 0xffffffff {
		v, neg = 0x100000000-v, "-"
	}
	if v <= 9 {
		return fmt.Sprintf("%s%d", neg, v)
	}
	return fmt.Sprintf("%s%#x", neg, v)
}

func disassemble(db *Database, addr string, count int, xbePath string) ([]string, error) {
	a, ok := address(addr)
	if !ok || count < 1 {
		return nil, fmt.Errorf("asm: need a hex address and a positive count: %s %d", addr, count)
	}
	if xbePath == "" {
		if p := findUp("base/defaultHaloCE.xbe"); p != "" {
			xbePath = p
		} else {
			xbePath = filepath.Join("base", "defaultHaloCE.xbe")
		}
	}
	if st, err := os.Stat(xbePath); err != nil || st.IsDir() {
		return nil, fmt.Errorf("asm: no xbe at %s (base/ is local only)", xbePath)
	}
	secs, err := loadXBE(xbePath)
	if err != nil {
		return nil, err
	}
	var sec *xbeSection
	for i := range secs {
		if uint64(secs[i].va) <= a && a < uint64(secs[i].va)+uint64(len(secs[i].data)) {
			sec = &secs[i]
			break
		}
	}
	if sec == nil {
		return nil, fmt.Errorf("asm: %#x is not inside a raw xbe section", a)
	}
	var out []string
	var owner row
	for _, f := range db.functions {
		e, ok := address(f["entry"])
		if !ok {
			continue
		}
		size, _ := parseDec(f["size"])
		if e <= a && a < e+size {
			owner = f
			break
		}
	}
	if owner != nil {
		e, _ := address(owner["entry"])
		out = append(out, fmt.Sprintf("; section %s; in %s +%#x", sec.name, db.label(owner["entry"]), a-e))
	} else {
		out = append(out, fmt.Sprintf("; section %s; no known function contains %#x", sec.name, a))
	}
	objdump, err := findObjdump()
	if err != nil {
		return nil, err
	}
	off := a - uint64(sec.va)
	end := off + uint64(count)*15
	if end > uint64(len(sec.data)) {
		end = uint64(len(sec.data))
	}
	tmp, err := os.CreateTemp("", "re-asm-*.bin")
	if err != nil {
		return nil, err
	}
	defer os.Remove(tmp.Name())
	tmp.Write(sec.data[off:end])
	tmp.Close()
	cmd := exec.Command(objdump, "-D", "-z", "-b", "binary", "-m", "i386", "-M", "intel", fmt.Sprintf("--adjust-vma=%#x", a), tmp.Name())
	raw, err := cmd.Output()
	if err != nil {
		return nil, fmt.Errorf("asm: objdump failed: %v", err)
	}
	type ins struct {
		addr  uint64
		bytes string
		text  string
	}
	var list []ins
	for _, line := range strings.Split(strings.ReplaceAll(string(raw), "\r", ""), "\n") {
		m := objdumpLine.FindStringSubmatch(line)
		if m == nil {
			continue
		}
		hexb := strings.ReplaceAll(m[2], " ", "")
		if m[3] == "" && len(list) > 0 { // continuation of a long instruction's bytes
			list[len(list)-1].bytes += hexb
			continue
		}
		v, _ := parseHex(m[1])
		list = append(list, ins{v, hexb, m[3]})
	}
	bad := false
	for k, i := range list {
		if k >= count {
			break
		}
		text := strings.Join(strings.Fields(strings.ReplaceAll(i.text, "\t", " ")), " ")
		out = append(out, fmt.Sprintf("%08x  %-20s %s", i.addr, i.bytes, intelSpacing(text)))
		if strings.HasPrefix(text, "(bad)") {
			bad = true
		}
	}
	if bad {
		out = append(out, "; warning: (bad) in the listing; the decode may be desynced after it (data or a wrong start address)")
	}
	return out, nil
}

func findObjdump() (string, error) {
	name := "i686-elf-objdump"
	if runtime.GOOS == "windows" {
		name += ".exe"
	}
	if p, err := exec.LookPath(name); err == nil {
		return p, nil
	}
	if p := findUp(filepath.Join("toolchain", "bin", name)); p != "" {
		return p, nil
	}
	return "", fmt.Errorf("asm: %s not found (toolchain/bin)", name)
}
