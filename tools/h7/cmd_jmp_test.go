package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"flag"
	"fmt"
	"hash/crc32"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
)

// jmpFixture is a synthetic stock xbe and a mod of it: header edits, a middle hook, a lone byte, and an
// appended tail over two 64 KiB chunks. Every edited byte differs from stock.
func jmpFixture() (stock, mod []byte) {
	stock = make([]byte, 8192)
	for i := range stock {
		stock[i] = byte(i*7 + 3)
	}
	mod = bytes.Clone(stock)
	for i := range 16 {
		mod[i] ^= 0xFF
	}
	copy(mod[4096:], []byte{0xE8, 0x11, 0x22, 0x33, 0x44})
	mod[8000] ^= 0xFF
	for i := range 150_000 {
		mod = append(mod, byte(i*13+1))
	}
	return stock, mod
}

func TestJmpRoundTrip(t *testing.T) {
	stock, mod := jmpFixture()
	text, err := generateJMP(stock, mod, "dust08", "Halo720: test")
	if err != nil {
		t.Fatal(err)
	}
	lines := strings.Split(text, "\n")
	wantHeader := []string{
		"#Jay's Magic Patcher (www.jayxbox.com)",
		"system=Xbox",
		"game-title=Halo: Combat Evolved",
		"region=NTSC-U",
		fmt.Sprintf("version=4D530004 (MS-004) {%08X}", crc32.ChecksumIEEE(stock)),
		"author=dust08",
		"notes=Halo720: test",
	}
	for i, want := range wantHeader {
		if lines[i] != want {
			t.Errorf("header line %d = %q, want %q", i, lines[i], want)
		}
	}
	if n := strings.Count(text, "\nAPPEND:"); n != 3 {
		t.Errorf("APPEND records = %d, want 3 (150000 B in 64 KiB chunks)", n)
	}
	for _, tc := range []struct{ name, text string }{{"LF", text}, {"CRLF", strings.ReplaceAll(text, "\n", "\r\n")}} {
		applied, err := applyJMP(stock, tc.text)
		if err != nil {
			t.Fatalf("%s: %v", tc.name, err)
		}
		if !bytes.Equal(applied, mod) || sha256.Sum256(applied) != sha256.Sum256(mod) {
			t.Errorf("%s: applied patch does not reproduce mod (%d B, want %d B)", tc.name, len(applied), len(mod))
		}
	}
}

// No offset record may carry an unmodified stock byte, and the APPEND records together are exactly the tail.
func TestJmpNoStockBytes(t *testing.T) {
	stock, mod := jmpFixture()
	text, err := generateJMP(stock, mod, "dust08", "Halo720")
	if err != nil {
		t.Fatal(err)
	}
	var tail []byte
	records := 0
	for _, line := range strings.Split(text, "\n") {
		off, data, ok := strings.Cut(line, ":")
		if !ok || strings.HasPrefix(line, "#") || strings.Contains(line, "=") {
			continue
		}
		b, err := hex.DecodeString(data)
		if err != nil {
			t.Fatalf("record %q: %v", line, err)
		}
		if off == "APPEND" {
			tail = append(tail, b...)
			continue
		}
		records++
		n, err := strconv.ParseUint(off, 0, 64)
		if err != nil {
			t.Fatalf("record %q: %v", line, err)
		}
		for i, v := range b {
			if stock[n+uint64(i)] == v {
				t.Errorf("record %s carries unmodified stock byte at 0x%X", off, n+uint64(i))
			}
			if mod[n+uint64(i)] != v {
				t.Errorf("record %s byte at 0x%X is not the mod byte", off, n+uint64(i))
			}
		}
	}
	if records != 3 {
		t.Errorf("offset records = %d, want 3 exact runs (header, hook, lone byte)", records)
	}
	if !bytes.Equal(tail, mod[len(stock):]) {
		t.Errorf("APPEND bytes = %d B, want the %d B tail", len(tail), len(mod)-len(stock))
	}
}

func TestJmpIdenticalAndErrors(t *testing.T) {
	stock, mod := jmpFixture()
	text, err := generateJMP(stock, stock, "dust08", "Halo720")
	if err != nil {
		t.Fatal(err)
	}
	if strings.Contains(text, "APPEND:") || strings.Contains(text, "\n0x") {
		t.Errorf("identical mod produced patch records:\n%s", text)
	}
	if applied, err := applyJMP(stock, text); err != nil || !bytes.Equal(applied, stock) {
		t.Errorf("identical round trip: %v, equal=%v", err, bytes.Equal(applied, stock))
	}
	if _, err := generateJMP(stock, mod[:len(stock)-1], "dust08", "Halo720"); err == nil {
		t.Error("mod shorter than stock: want error")
	}
	if _, err := generateJMP(stock, mod, "dust08", "two\nlines"); err == nil {
		t.Error("notes with a newline: want error")
	}
	good, err := generateJMP(stock, mod, "dust08", "Halo720")
	if err != nil {
		t.Fatal(err)
	}
	other := bytes.Clone(stock)
	other[100] ^= 0xFF
	if _, err := applyJMP(other, good); err == nil {
		t.Error("applying to a stock with a different CRC32: want error")
	}
	for name, bad := range map[string]string{
		"no crc":         "system=Xbox\n0x00000000:AA\n",
		"bad crc":        strings.Replace(good, fmt.Sprintf("{%08X}", crc32.ChecksumIEEE(stock)), "{DEADBEEF}", 1),
		"odd hex":        good + "0x00000000:ABC\n",
		"empty record":   good + "APPEND:\n",
		"out of range":   good + fmt.Sprintf("0x%08X:AABB\n", len(stock)-1),
		"overlap":        good + "0x00000000:AABB\n",
		"garbage record": good + "not a record\n",
	} {
		if _, err := applyJMP(stock, bad); err == nil {
			t.Errorf("%s: want error", name)
		}
	}
}

func TestJmpCommand(t *testing.T) {
	stock, mod := jmpFixture()
	dir := t.TempDir()
	stockPath, modPath, outPath := filepath.Join(dir, "stock.xbe"), filepath.Join(dir, "mod.xbe"), filepath.Join(dir, "out.jmp")
	for path, b := range map[string][]byte{stockPath: stock, modPath: mod} {
		if err := os.WriteFile(path, b, 0o644); err != nil {
			t.Fatal(err)
		}
	}
	run := func(args ...string) (int, string) {
		fs := flag.NewFlagSet("jmp", flag.ContinueOnError)
		var out, errb bytes.Buffer
		code := registry["jmp"].Setup(fs)(&Ctx{Out: &out, Err: &errb}, args)
		return code, errb.String()
	}
	// The dispatcher parses flags before Setup's closure runs; mimic it by parsing into the same FlagSet.
	runParsed := func(args ...string) int {
		fs := flag.NewFlagSet("jmp", flag.ContinueOnError)
		fn := registry["jmp"].Setup(fs)
		pos, err := parseIntermixed(fs, args)
		if err != nil {
			t.Fatal(err)
		}
		var out, errb bytes.Buffer
		return fn(&Ctx{Out: &out, Err: &errb}, pos)
	}
	if code, _ := run(); code != ExitRefused {
		t.Errorf("no flags: exit %d, want %d", code, ExitRefused)
	}
	if code := runParsed("--stock", stockPath, "--mod", modPath, "--out", stockPath); code != ExitRefused {
		t.Errorf("--out overwriting --stock: exit %d, want %d", code, ExitRefused)
	}
	if code := runParsed("--stock", stockPath, "--mod", modPath, "--out", outPath); code != ExitPass {
		t.Fatalf("valid run: exit %d, want %d", code, ExitPass)
	}
	b, err := os.ReadFile(outPath)
	if err != nil {
		t.Fatal(err)
	}
	applied, err := applyJMP(stock, string(b))
	if err != nil || !bytes.Equal(applied, mod) {
		t.Errorf("written .JMP does not reproduce mod: %v", err)
	}
}
