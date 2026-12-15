package main

import (
	"encoding/binary"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// synthPE is a minimal PE image (a made-up one: no real kernel bytes): the DOS header, the signature, TimeDateStamp, the PE32 magic, ImageBase and SizeOfImage.
func synthPE(stamp, base, size uint32) []byte {
	b := make([]byte, 0x200)
	const lf = 0x80
	binary.LittleEndian.PutUint32(b[0x3c:], lf)
	copy(b, "MZ")
	copy(b[lf:], "PE\x00\x00")
	binary.LittleEndian.PutUint32(b[lf+8:], stamp)
	binary.LittleEndian.PutUint16(b[lf+24:], 0x10b) // PE32
	binary.LittleEndian.PutUint32(b[lf+24+28:], base)
	binary.LittleEndian.PutUint32(b[lf+24+56:], size)
	binary.LittleEndian.PutUint32(b[lf+24+92:], 16) // data directories
	binary.LittleEndian.PutUint16(b[lf+6:], 1)    // one section: .text, VirtualSize 0x100
	binary.LittleEndian.PutUint16(b[lf+20:], 0xe0) // SizeOfOptionalHeader
	tab := lf + 24 + 0xe0
	copy(b[tab:], ".text")
	binary.LittleEndian.PutUint32(b[tab+8:], 0x100)
	return b
}

// synthMap is the shape of an lld-link map (made up: two functions and a data symbol).
func synthMap(stamp string, base string, addrs ...string) string {
	return synthMapLen(stamp, base, 0x100, addrs...)
}

// synthMapLen is synthMap with the length of the .text segment given
func synthMapLen(stamp string, base string, textLen uint32, addrs ...string) string {
	var sb strings.Builder
	sb.WriteString(" synth.dbg\n\n Timestamp is " + stamp + " (test)\n\n Preferred load address is " + base + "\n\n")
	fmt.Fprintf(&sb, " Start         Length     Name                   Class\n 0001:00000000 %08xH .text                   CODE\n\n", textLen)
	sb.WriteString("  Address         Publics by Value              Rva+Base               Lib:Object\n\n")
	for i, a := range addrs {
		fmt.Fprintf(&sb, " 0001:%08x       _Sym%d@4        %s     a.obj\n", i*16, i, a)
	}
	return sb.String()
}

func TestCheckKernelMapStamp(t *testing.T) {
	t.Parallel()
	img := synthPE(0xAA1C7BAB, 0x80010000, 0x1000)
	weak, err := checkKernelMap(img, synthMap("aa1c7bab", "0000000080010000", "0000000080010010"))
	if err != nil || weak {
		t.Errorf("matching stamp: weak=%v err=%v", weak, err)
	}
	_, err = checkKernelMap(img, synthMap("aa1c7bac", "0000000080010000", "0000000080010010"))
	if err == nil || !strings.Contains(err.Error(), "another build") {
		t.Errorf("a stamp mismatch must be refused: %v", err)
	}
}

func TestCheckKernelMapRepro(t *testing.T) {
	t.Parallel()
	img := synthPE(0xAA1C7BAB, 0x80010000, 0x1000)
	weak, err := checkKernelMap(img, synthMap("00000000", "0000000080010000", "0000000080010010", "0000000080010fff"))
	if err != nil || !weak {
		t.Errorf("repro map inside the image: weak=%v err=%v", weak, err)
	}
	for name, m := range map[string]string{
		"symbol past the end": synthMap("00000000", "0000000080010000", "0000000080011000"),
		"symbol below base":   synthMap("00000000", "0000000080010000", "000000008000ffff"),
		"other load address":  synthMap("00000000", "0000000080020000", "0000000080020010"),
		"no symbols":          synthMap("00000000", "0000000080010000"),
		// a sibling build: same base, same image size, symbols inside, but a longer .text
		"text longer": synthMapLen("00000000", "0000000080010000", 0x180, "0000000080010010"),
		"not a map":           "hello\n",
	} {
		if _, err := checkKernelMap(img, m); err == nil {
			t.Errorf("%s: accepted", name)
		}
	}
	if _, err := checkKernelMap([]byte("short"), synthMap("00000000", "0000000080010000", "0000000080010010")); err == nil {
		t.Error("a non-PE image accepted")
	}
}

// h7 kernel FILE --map MAP stores <sha>.map beside <sha>.bin; a map of another build is refused and nothing is stored
func TestKernelCommandStoresMap(t *testing.T) {
	img := synthPE(0x11223344, 0x80010000, 0x1000)
	root := t.TempDir()
	store := t.TempDir()
	t.Setenv("LOCALAPPDATA", store)
	t.Setenv("H7_KERNEL", "")
	pin := fmt.Sprintf("# key\tvalue\nsize\t%d\nsha256\t%s\n", len(img), sha256hex(img))
	if err := os.MkdirAll(filepath.Join(root, "src", "recipe"), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(root, "src", "recipe", "kernel.tsv"), []byte(pin), 0o644); err != nil {
		t.Fatal(err)
	}
	kf := filepath.Join(root, "k.bin")
	good := filepath.Join(root, "good.map")
	bad := filepath.Join(root, "bad.map")
	os.WriteFile(kf, img, 0o644)
	os.WriteFile(good, []byte(synthMap("11223344", "0000000080010000", "0000000080010010")), 0o644)
	os.WriteFile(bad, []byte(synthMap("11223345", "0000000080010000", "0000000080010010")), 0o644)
	sha := sha256hex(img)
	mp := filepath.Join(store, "h7", "kernel", sha+".map")

	var out, errb strings.Builder
	if code := realMain([]string{"kernel", kf, "--map", bad, "--root", root}, &out, &errb); code != ExitFail {
		t.Fatalf("a map of another build: exit %d, %s %s", code, out.String(), errb.String())
	}
	if _, err := os.Stat(mp); err == nil {
		t.Error("the refused map was stored")
	}
	out.Reset()
	if code := realMain([]string{"kernel", kf, "--map", filepath.Join(root, "missing.map"), "--root", root}, &out, &errb); code != ExitRefused {
		t.Fatalf("a missing map file: exit %d, want %d (refused, not a failed check)", code, ExitRefused)
	}
	out.Reset()
	if code := realMain([]string{"kernel", kf, "--map", good, "--root", root}, &out, &errb); code != ExitPass {
		t.Fatalf("the right map: exit %d, %s %s", code, out.String(), errb.String())
	}
	got, err := os.ReadFile(mp)
	if err != nil || !strings.Contains(string(got), "Timestamp is 11223344") {
		t.Errorf("stored map: %v", err)
	}
	// a reproducible link (timestamp 0) is accepted on the weak check, and says so
	out.Reset()
	os.WriteFile(good, []byte(synthMap("00000000", "0000000080010000", "0000000080010010")), 0o644)
	if code := realMain([]string{"kernel", kf, "--map", good, "--root", root}, &out, &errb); code != ExitPass || !strings.Contains(out.String(), "load address and symbol range only") {
		t.Fatalf("repro map: exit %d, %s", code, out.String())
	}
	// the map alone (no FILE) is added to the stored kernel
	out.Reset()
	os.Remove(mp)
	if code := realMain([]string{"kernel", "--map", good, "--root", root}, &out, &errb); code != ExitPass {
		t.Fatalf("map for the stored kernel: exit %d, %s %s", code, out.String(), errb.String())
	}
	if _, err := os.Stat(mp); err != nil {
		t.Error("map not stored for the stored kernel")
	}
}
