package main

import (
	"bytes"
	"encoding/binary"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// fakeXBE writes a minimal xbe whose only section is DOLBY, each u32 word holding its own index.
func fakeXBE(t *testing.T, va, vsize uint32) string {
	t.Helper()
	le := binary.LittleEndian
	d := make([]byte, 0x400+dolbyVSize)
	const base = 0x10000
	le.PutUint32(d[0x104:], base)
	le.PutUint32(d[0x11C:], 1)
	le.PutUint32(d[0x120:], base+0x200)
	le.PutUint32(d[0x200+4:], va)
	le.PutUint32(d[0x200+8:], vsize)
	le.PutUint32(d[0x200+12:], 0x400)
	le.PutUint32(d[0x200+16:], dolbyVSize)
	le.PutUint32(d[0x200+20:], base+0x300)
	copy(d[0x300:], "DOLBY\x00")
	for i := 0; i < dolbyVSize/4; i++ {
		le.PutUint32(d[0x400+4*i:], uint32(i))
	}
	p := filepath.Join(t.TempDir(), "x.xbe")
	if err := os.WriteFile(p, d, 0o644); err != nil {
		t.Fatal(err)
	}
	return p
}

func TestEpExtractsTheLoaderParts(t *testing.T) {
	x := fakeXBE(t, dolbyVA, dolbyVSize)
	out := filepath.Join(t.TempDir(), "local")
	var o, e bytes.Buffer
	if rc := realMain([]string{"--xbe", x, "--out", out, "ep"}, &o, &e); rc != 0 {
		t.Fatalf("rc %d %s", rc, e.String())
	}
	if !strings.Contains(o.String(), "wrote 11 files") {
		t.Errorf("%s", o.String())
	}
	// the loader part starts at word (0x3A62C0-0x3A5FA0)/4 = 200 and sits at scratch byte 0x600
	loader, _ := os.ReadFile(filepath.Join(out, "loader.bin"))
	if len(loader) != loaderSize || binary.LittleEndian.Uint32(loader) != 200 {
		t.Errorf("loader: %d bytes, first word %d", len(loader), binary.LittleEndian.Uint32(loader))
	}
	sc, _ := os.ReadFile(filepath.Join(out, "ep_scratch.bin"))
	if binary.LittleEndian.Uint32(sc[loaderScratch:]) != 200 {
		t.Error("the loader is not at scratch byte 0x600")
	}
	// overlay 0 starts at scratch word 0x300 and is the XBE words from (0x3A6840-0x3A5FA0)/4
	if got, want := binary.LittleEndian.Uint32(sc[overlayBaseWord*4:]), uint32((0x3A6840-dolbyVA)/4); got != want {
		t.Errorf("overlay 0 first word %d, want %d", got, want)
	}
	if st, err := os.Stat(filepath.Join(out, "dolby.bin")); err != nil || st.Size() != dolbyVSize {
		t.Errorf("dolby.bin: %v", err)
	}
}

func TestEpCheckAndRefusals(t *testing.T) {
	var o, e bytes.Buffer
	if rc := realMain([]string{"--xbe", fakeXBE(t, dolbyVA, dolbyVSize), "--check", "ep"}, &o, &e); rc != 0 || !strings.Contains(o.String(), "ep check ok") {
		t.Errorf("check: %d %s %s", rc, o.String(), e.String())
	}
	e.Reset()
	if rc := realMain([]string{"--xbe", fakeXBE(t, 0x1000, dolbyVSize), "--check", "ep"}, &o, &e); rc != 1 || !strings.Contains(e.String(), "expected") {
		t.Errorf("wrong DOLBY address: %d %s", rc, e.String())
	}
	e.Reset()
	if rc := realMain([]string{"--xbe", filepath.Join(t.TempDir(), "none.xbe"), "ep"}, &o, &e); rc != 1 {
		t.Errorf("missing xbe: %d", rc)
	}
}
