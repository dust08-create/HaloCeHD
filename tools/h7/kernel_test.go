package main

import (
	"bytes"
	"fmt"
	"math/big"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"testing"
)

const testPinText = "# key\tvalue\n# a comment\nsize\t6\nsha256\t%s\nsource\tx\n"

func TestKernelPinParse(t *testing.T) {
	t.Parallel()
	k := []byte("kernel")
	p, err := parseKernelPin(strings.Replace(testPinText, "%s", sha256hex(k), 1))
	if err != nil {
		t.Fatal(err)
	}
	if p.Size != 6 || !p.matches(k) || p.matches([]byte("kernes")) || p.matches(k[:5]) {
		t.Errorf("pin %+v: matches the kernel, not a flipped byte, not a short file", p)
	}
	d := p.defines()
	if len(d) != 9 || d[0] != "KS_SIZE=6" || !strings.HasPrefix(d[1], "KS_H0=0x") || !strings.HasSuffix(d[8], "u") {
		t.Errorf("defines %v", d)
	}
	for _, bad := range []string{"# key\tvalue\nsize\t6\n", "# key\tvalue\nsha256\tab\nsize\t6\n", "# a\tb\nsize\t6\n"} {
		if _, err := parseKernelPin(bad); err == nil {
			t.Errorf("accepted %q", bad)
		}
	}
}

// the section the build adds is found by name, is not preloaded, sits after the cave and holds the bytes at its raw offset
func TestAddKernelSectionReadBack(t *testing.T) {
	t.Parallel()
	x, cave, err := addSection(miniXBE(), ".cave", 0x1800, 7, "exact")
	if err != nil {
		t.Fatal(err)
	}
	k := bytes.Repeat([]byte("0123456789abcdef"), 300) // 4800 B: a page multiple is not needed
	x, info, err := addKernel(x, k, "exact")
	if err != nil {
		t.Fatal(err)
	}
	sec, err := findKernelSection(x)
	if err != nil || sec == nil {
		t.Fatalf("section: %v %v", sec, err)
	}
	if sec.Flags != 0 || sec.VA != info.va || sec.Raw != info.raw || sec.VA < cave.va+cave.vs {
		t.Errorf("section %+v after the cave %+v", sec, cave)
	}
	got, err := sec.bytes(x, int64(len(k)))
	if err != nil || !bytes.Equal(got, k) {
		t.Errorf("read back differs: %v", err)
	}
	if _, err := sec.bytes(x, sec.RawSz+1); err == nil {
		t.Error("a read past the raw size is accepted")
	}
	if s, _ := findKernelSection(miniXBE()); s != nil {
		t.Error("a section is found in an image that has none")
	}
}

// the SHA-256 round constants typed into loader/common/check.c (the one SHA-256 of probe1, the swap and src/dev/kread.c, #827) are the first 32 fractional bits of
// the cube roots of the first 64 primes (FIPS 180-4 4.2.2), computed here exactly with integers; a typo would make the on-console check report a false mismatch
func TestKreadRoundConstants(t *testing.T) {
	t.Parallel()
	b, err := os.ReadFile(filepath.Join("..", "..", "loader", "common", "check.c"))
	if err != nil {
		t.Fatal(err)
	}
	s := string(b)
	i := strings.Index(s, "K256[64] = {")
	j := strings.Index(s[i:], "};")
	if i < 0 || j < 0 {
		t.Fatal("K256 table not found in check.c")
	}
	got := regexp.MustCompile(`0x([0-9a-f]{8})\b`).FindAllStringSubmatch(s[i:i+j], -1)
	if len(got) != 64 {
		t.Fatalf("%d constants, want 64", len(got))
	}
	n := 0
	for p := int64(2); n < 64; p++ {
		if !big.NewInt(p).ProbablyPrime(20) {
			continue
		}
		// floor(cbrt(p * 2^96)) = the integer part of cbrt(p) shifted left 32, with the 32 fractional bits below it
		v := new(big.Int).Lsh(big.NewInt(p), 96)
		lo, hi := big.NewInt(0), new(big.Int).Lsh(big.NewInt(1), 40)
		for lo.Cmp(hi) < 0 {
			mid := new(big.Int).Rsh(new(big.Int).Add(new(big.Int).Add(lo, hi), big.NewInt(1)), 1)
			if new(big.Int).Exp(mid, big.NewInt(3), nil).Cmp(v) <= 0 {
				lo = mid
			} else {
				hi = new(big.Int).Sub(mid, big.NewInt(1))
			}
		}
		want := fmt.Sprintf("%08x", new(big.Int).And(lo, big.NewInt(0xFFFFFFFF)).Uint64())
		if got[n][1] != want {
			t.Errorf("constant %d (prime %d): kread.c has %s, the cube root gives %s", n, p, got[n][1], want)
		}
		n++
	}
}
