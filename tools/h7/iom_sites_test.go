package main

import (
	"encoding/binary"
	"math"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"testing"
)

// #791: src/dev/io_meas.c (the --det-ctr measuring build of the disk reading threads) writes bytes into the stock code at run time, and
// bins the read times in PM-timer ticks. These tests hold both to the facts they rest on: the bucket limits are the ten times of the ticket
// in ticks of 3,579,545 Hz, and every patch site holds the stock bytes the code expects (the second needs the local stock xbe and skips without it).

func TestIomThresholds(t *testing.T) {
	src, err := os.ReadFile(filepath.Join("..", "..", "src", "dev", "io_meas.c"))
	if err != nil {
		t.Fatal(err)
	}
	m := regexp.MustCompile(`iom_thr\[IOM_NB - 1u\] = \{([^}]*)\}`).FindSubmatch(src)
	if m == nil {
		t.Fatal("iom_thr table not found in io_meas.c")
	}
	var got []int
	for _, f := range strings.Split(string(m[1]), ",") {
		f = strings.TrimSuffix(strings.TrimSpace(f), "u")
		v, err := strconv.Atoi(f)
		if err != nil {
			t.Fatalf("iom_thr entry %q: %v", f, err)
		}
		got = append(got, v)
	}
	ms := []float64{0.5, 1, 2, 4, 8, 12, 16, 20, 24, 40}
	if len(got) != len(ms) {
		t.Fatalf("iom_thr has %d limits, want %d", len(got), len(ms))
	}
	for i, v := range ms {
		if want := int(math.Round(v * 3579.545)); got[i] != want {
			t.Errorf("limit %d (%g ms): %d ticks, want %d", i, v, got[i], want)
		}
	}
}

func TestIomSitesStock(t *testing.T) {
	root, _ := filepath.Abs(filepath.Join("..", ".."))
	d, err := os.ReadFile(stockXBEPath(root))
	if err != nil {
		t.Skip("no stock xbe: set H7_BASE_XBE or use a checkout inside the project folder")
	}
	_, _, secs, err := xbeSections(d)
	if err != nil {
		t.Fatal(err)
	}
	at := func(va uint32, n int) []byte {
		for _, s := range secs {
			if va >= s.words[1] && va+uint32(n) <= s.words[1]+s.words[4] {
				o := int(s.words[3] + va - s.words[1])
				return d[o : o+n]
			}
		}
		t.Fatalf("VA 0x%x is in no section", va)
		return nil
	}
	eq := func(va uint32, want ...byte) {
		t.Helper()
		if g := at(va, len(want)); string(g) != string(want) {
			t.Errorf("0x%X: % X, want % X", va, g, want)
		}
	}
	call := func(va, to uint32) {
		t.Helper()
		b := at(va, 5)
		if b[0] != 0xE8 {
			t.Errorf("0x%X: opcode %02X, want E8", va, b[0])
			return
		}
		if tgt := va + 5 + binary.LittleEndian.Uint32(b[1:]); tgt != to {
			t.Errorf("0x%X: call to 0x%X, want 0x%X", va, tgt, to)
		}
	}
	eq(0x14E5D, 0x55, 0x8B, 0xEC, 0x83, 0xEC, 0x10) // iom_hook: the 6 bytes it replaces (JMP + NOP)
	eq(0x14E63, 0x53)                               // iom_orig jumps here (push ebx)
	eq(0xBB0D4, 0x84, 0xDB, 0x74, 0x07, 0x6A, 0x01) // limiter loop: test bl,bl; je +7; push 1
	call(0xBB0DA, 0x12EBB)                          // ... call Sleep
	eq(0xBB0DF, 0xA1)                               // the je target
	call(0x2C959, 0x1B7F30)                         // video wait: call BinkWait
	eq(0x2C953, 0xA1, 0x98, 0x31, 0x2E, 0x00, 0x50) // mov eax,[0x2E3198]; push eax
	eq(0x12AA3, 0xFF, 0x15, 0x40, 0x66, 0x1D, 0x00) // SwitchToThread: call [NtYieldExecution thunk]
}
