package main

import (
	"bytes"
	"cmp"
	"encoding/binary"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"strings"
)

type xbeSection struct {
	name      string
	va, vsize uint32
	data      []byte
}

func loadXBE(path string) (secs []xbeSection, err error) {
	d, err := os.ReadFile(path)
	if err != nil || len(d) < 0x124 {
		return nil, cmp.Or(err, fmt.Errorf("asm: %s is not an xbe", path))
	}
	le := binary.LittleEndian
	base, ns := int64(le.Uint32(d[0x104:])), int64(le.Uint32(d[0x11C:]))
	sh := int64(le.Uint32(d[0x120:])) - base
	for i := range ns {
		o := sh + i*56
		if o < 0 || o+24 > int64(len(d)) {
			return nil, fmt.Errorf("asm: bad section table in %s", path)
		}
		va, vs, ra, rs, nm := le.Uint32(d[o+4:]), le.Uint32(d[o+8:]), le.Uint32(d[o+12:]), le.Uint32(d[o+16:]), int64(le.Uint32(d[o+20:]))-base
		if nm < 0 || nm >= int64(len(d)) || int64(ra)+int64(rs) > int64(len(d)) {
			return nil, fmt.Errorf("asm: bad section table in %s", path)
		}
		end := bytes.IndexByte(d[nm:], 0)
		if end < 0 {
			return nil, fmt.Errorf("asm: bad section name in %s", path)
		}
		secs = append(secs, xbeSection{string(d[nm : nm+int64(end)]), va, vs, d[ra : ra+rs]})
	}
	return secs, nil
}

var (
	objdumpLine = regexp.MustCompile(`^\s*([0-9a-f]+):\t([0-9a-f ]+?)\s*(?:\t(.*))?$`)
	dsAbs       = regexp.MustCompile(`ds:(0x[0-9a-f]+)`)
	immediate   = regexp.MustCompile(`\b0x([0-9a-f]+)\b`)
)

func intelSpacing(s string) string {
	var sb, res strings.Builder
	depth := 0
	for i := range len(s) {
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
	t := dsAbs.ReplaceAllString(strings.ToLower(sb.String()), "[$1]")
	mnem, _, _ := strings.Cut(t, " ")
	branch := mnem == "call" || strings.HasPrefix(mnem, "j") || strings.HasPrefix(mnem, "loop")
	last, d := 0, 0
	for _, loc := range immediate.FindAllStringIndex(t, -1) {
		d += strings.Count(t[last:loc[0]], "[") - strings.Count(t[last:loc[0]], "]")
		res.WriteString(t[last:loc[0]] + capstoneNumber(t[loc[0]:loc[1]], d == 0 && !branch))
		last = loc[1]
	}
	t = res.String() + t[last:]
	if !strings.Contains(t, " ") {
		t += " "
	}
	return t
}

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

func disassemble(db *Database, addr string, count int, xbePath string) (out []string, err error) {
	a, ok := address(addr)
	if !ok || count < 1 {
		return nil, fmt.Errorf("asm: need a hex address and a positive count: %s %d", addr, count)
	}
	xbePath = cmp.Or(xbePath, findUp("base/defaultHaloCE.xbe"), filepath.Join("base", "defaultHaloCE.xbe"))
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
	hdr := fmt.Sprintf("; section %s; no known function contains %#x", sec.name, a)
	for _, f := range db.functions {
		e, ok := address(f["entry"])
		sz, _ := parseDec(f["size"])
		if ok && e <= a && a < e+sz {
			hdr = fmt.Sprintf("; section %s; in %s +%#x", sec.name, db.label(f["entry"]), a-e)
			break
		}
	}
	out = append(out, hdr)
	objdump, err := findObjdump()
	if err != nil {
		return nil, err
	}
	off := a - uint64(sec.va)
	tmp, err := os.CreateTemp("", "re-asm-*.bin")
	if err != nil {
		return nil, err
	}
	defer os.Remove(tmp.Name())
	_, _ = tmp.Write(sec.data[off:min(off+uint64(count)*15, uint64(len(sec.data)))])
	tmp.Close()
	raw, err := exec.Command(objdump, "-D", "-z", "-b", "binary", "-m", "i386", "-M", "intel", fmt.Sprintf("--adjust-vma=%#x", a), tmp.Name()).Output()
	if err != nil {
		return nil, fmt.Errorf("asm: objdump failed: %v", err)
	}
	type ins struct {
		addr        uint64
		bytes, text string
	}
	var list []ins
	for _, ln := range strings.Split(strings.ReplaceAll(string(raw), "\r", ""), "\n") {
		if m := objdumpLine.FindStringSubmatch(ln); m != nil {
			hb := strings.ReplaceAll(m[2], " ", "")
			if m[3] == "" && len(list) > 0 {
				list[len(list)-1].bytes += hb
			} else {
				v, _ := parseHex(m[1])
				list = append(list, ins{v, hb, m[3]})
			}
		}
	}
	bad := false
	for _, i := range list[:min(count, len(list))] {
		text := strings.Join(strings.Fields(strings.ReplaceAll(i.text, "\t", " ")), " ")
		out = append(out, fmt.Sprintf("%08x  %-20s %s", i.addr, i.bytes, intelSpacing(text)))
		bad = bad || strings.HasPrefix(text, "(bad)")
	}
	if bad {
		out = append(out, "; warning: (bad) in the listing; the decode may be desynced after it")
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
	return "", fmt.Errorf("asm: %s not found", name)
}
