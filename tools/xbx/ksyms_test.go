package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// a made-up lld-link map (no real kernel bytes or names): two code symbols, one data symbol, a decorated C++ name
const synthKernelMap = ` synth.dbg

 Timestamp is 00000000 (Repro mode)

 Preferred load address is 0000000080010000

 Start         Length     Name                   Class
 0001:00000000 00000200H .text                   CODE
 0002:00000000 00000100H .data                   DATA

  Address         Publics by Value              Rva+Base               Lib:Object

 0001:00000000       _KeFoo@8                   0000000080010380     a.obj
 0001:00000040       ?Bar@hw@x@@YAXXZ           00000000800103c0     b.obj
 0002:00000010       ?g_stats@hw@x@@3UH720Stats@12@A 0000000080012010     c.obj
 0002:00000020       _lowone                    0000000000001000     d.obj
`

func TestParseKernelMap(t *testing.T) {
	s := parseKernelMap(sc(synthKernelMap))
	if len(s) != 3 {
		t.Fatalf("symbols: %+v (an address under the image base is not the kernel's)", s)
	}
	if s[0].Name != "_KeFoo@8" || s[0].Addr != 0x80010380 || s[0].Kind != "code" || s[0].Src != "kernel" {
		t.Errorf("first: %+v", s[0])
	}
	if s[2].Kind != "data" || s[2].Addr != 0x80012010 {
		t.Errorf("data symbol: %+v", s[2])
	}
}

const (
	shaA = "f55d7036a1902e058dc4b5f32df3c2d9d0a48dde4af46ffcb518061803da765a"
	shaB = "0badc0de00000000000000000000000000000000000000000000000000000000"
)

func TestKernelMapFor(t *testing.T) {
	dir := t.TempDir()
	os.WriteFile(filepath.Join(dir, shaA+".map"), []byte(synthKernelMap), 0o644)
	os.WriteFile(filepath.Join(dir, shaA+".bin"), []byte("x"), 0o644)
	os.WriteFile(filepath.Join(dir, shaB+".map"), []byte(synthKernelMap), 0o644)

	// ks_idw picks the matching store entry, not the pin
	p, sha, why, err := kernelMapFor(dir, shaA, 0x0badc0de, true)
	if err != nil || sha != shaB || !strings.Contains(why, "store entry matching ks_idw 0x0badc0de") || filepath.Base(p) != shaB+".map" {
		t.Errorf("idw match: %v %s %q", err, sha, why)
	}
	// no entry for that idw: an error (never the pin's map for another kernel), even though the pin has one
	_, _, _, err = kernelMapFor(dir, shaA, 0x12345678, true)
	if err == nil || !strings.Contains(err.Error(), "map for ks_idw 0x12345678 is not stored") || !strings.Contains(err.Error(), "h7 kernel FILE --map MAP") {
		t.Errorf("idw miss: %v", err)
	}
	// two entries with the same prefix: an error that lists them
	shaB2 := "0badc0de11111111111111111111111111111111111111111111111111111111"
	os.WriteFile(filepath.Join(dir, shaB2+".map"), []byte(synthKernelMap), 0o644)
	_, _, _, err = kernelMapFor(dir, shaA, 0x0badc0de, true)
	if err == nil || !strings.Contains(err.Error(), shaB+".map") || !strings.Contains(err.Error(), shaB2+".map") || !strings.Contains(err.Error(), "matches 2 maps") {
		t.Errorf("ambiguous idw: %v", err)
	}
	os.Remove(filepath.Join(dir, shaB2+".map"))
	// no idw: the pin
	_, sha, why, err = kernelMapFor(dir, shaA, 0, false)
	if err != nil || sha != shaA || !strings.Contains(why, "no ks_idw given") {
		t.Errorf("no idw: %v %s %q", err, sha, why)
	}
	// the pin has no map: the error names the fix
	_, _, _, err = kernelMapFor(dir, strings.Repeat("ab", 32), 0, false)
	if err == nil || !strings.Contains(err.Error(), "h7 kernel FILE --map MAP") {
		t.Errorf("pin without map: %v", err)
	}
	if _, _, _, err = kernelMapFor(dir, "", 0, false); err == nil {
		t.Error("no pin and no idw must be an error")
	}
	if _, _, _, err = kernelMapFor("", shaA, 0, false); err == nil {
		t.Error("no store folder must be an error")
	}
}

// xbx sym --kernel resolves a name and an address through the stored map and says which kernel it used; a plain address under 0x80010000 is not the kernel's
func TestSymKernelEndToEnd(t *testing.T) {
	store := t.TempDir()
	t.Setenv("LOCALAPPDATA", store)
	d := filepath.Join(store, "h7", "kernel")
	os.MkdirAll(d, 0o755)
	os.WriteFile(filepath.Join(d, shaB+".map"), []byte(synthKernelMap), 0o644)

	var out, errb strings.Builder
	rc := realMain([]string{"sym", "--kernel", "--idw", "0x0badc0de", "KeFoo", "0x80010384", "0x80012018"}, &out, &errb)
	if rc != 0 {
		t.Fatalf("exit %d: %s %s", rc, out.String(), errb.String())
	}
	o := out.String()
	for _, want := range []string{"kernel sha256 0badc0de", "store entry matching ks_idw 0x0badc0de", "0x80010380  _KeFoo@8  [kernel code]", "0x80010384 = _KeFoo@8+0x4", "0x80012018 = ?g_stats@hw@x@@3UH720Stats@12@A+0x8  [kernel data]"} {
		if !strings.Contains(o, want) {
			t.Errorf("output lacks %q:\n%s", want, o)
		}
	}
	// the data symbol is found by the part of its name
	out.Reset()
	if rc := realMain([]string{"sym", "--kernel", "--idw", "0x0badc0de", "H720Stats"}, &out, &errb); rc != 0 || !strings.Contains(out.String(), "0x80012010") {
		t.Errorf("substring: %d %s", rc, out.String())
	}
	// an idw that is not a hex word is refused before anything is read
	if rc := realMain([]string{"sym", "--kernel", "--idw", "zz", "x"}, &out, &errb); rc != ExitRefused {
		t.Errorf("bad idw: exit %d", rc)
	}
}

// a range over 32 bytes no longer truncates silently: the text says how to get all of it, and --full prints it
func TestDescribeBytesLongRange(t *testing.T) {
	b := make([]byte, 40)
	for i := range b {
		b[i] = byte(i)
	}
	short := describeBytes(b)
	if !strings.Contains(short, "40 bytes") || !strings.Contains(short, "--full") || strings.Contains(short, "2021222324") {
		t.Errorf("truncated text must say so and how to get all: %s", short)
	}
	all := describeBytesN(b, true)
	if !strings.Contains(all, "2627") || strings.Contains(all, "...") {
		t.Errorf("--full must print every byte: %s", all)
	}
}
