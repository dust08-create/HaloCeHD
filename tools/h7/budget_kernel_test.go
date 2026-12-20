package main

import (
	"bytes"
	"os"
	"strings"
	"testing"

	"halo720/tools/ratchet"
)

// TestKernelPinMeasure: parseKernelPin extracts the kernel size for oxos/kernel/bytes (#990).
func TestKernelPinMeasure(t *testing.T) {
	sha := strings.Repeat("a", 64)
	pin := "# key\tvalue\nsize\t302592\nsha256\t" + sha + "\n"
	for _, c := range []struct {
		name, tsv string
		n         int64
		ok        bool
	}{
		{"pin", pin, 302592, true},
		{"crlf", "# key\tvalue\r\nsize\t300000\r\nsha256\t" + sha + "\r\n", 300000, true},
		{"no size row", "# key\tvalue\nsha256\t" + sha + "\n", 0, false},
		{"commented", "# key\tvalue\n# size\t1\nsha256\t" + sha + "\n", 0, false},
		{"not a number", "# key\tvalue\nsize\t30x\nsha256\t" + sha + "\n", 0, false},
		{"empty", "", 0, false},
		{"with_dev_pin_measures_release", "# key\tvalue\nsize\t270000\nsha256\t" + sha + "\ndev_size\t280000\ndev_sha256\t" + strings.Repeat("b", 64) + "\n", 270000, true},
		{"dev_size_without_sha", "# key\tvalue\nsize\t270000\nsha256\t" + sha + "\ndev_size\t280000\n", 0, false},
		{"dev_sha_without_size", "# key\tvalue\nsize\t270000\nsha256\t" + sha + "\ndev_sha256\t" + strings.Repeat("b", 64) + "\n", 0, false},
	} {
		p, err := parseKernelPin(c.tsv)
		if ok := err == nil; ok != c.ok || (ok && p.Size != c.n) {
			t.Errorf("%s: parseKernelPin = %v, %v, want %d, %v", c.name, p, err, c.n, c.ok)
		}
	}
}

// TestTargetsKernelRow: targets.tsv carries the kernel row and still parses (#990).
func TestTargetsKernelRow(t *testing.T) {
	b, err := os.ReadFile("data/targets.tsv")
	if err == nil {
		_, err = ratchet.ParseTargets(b)
	}
	if err != nil || !bytes.Contains(b, []byte("\noxos/kernel/bytes\t")) {
		t.Fatalf("targets.tsv: no parsable oxos/kernel/bytes row (%v)", err)
	}
}
