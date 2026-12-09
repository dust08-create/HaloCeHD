package h7dump

import (
	"os"
	"testing"
)

// TestRealDump reads a dump pulled from the console (xbx crash pull --dumps). Game memory is copyrighted and never committed
// (#152), so the test runs only when H7D_REAL names a file; MAPNAME_VA (optional, default 0x2DE9E4) is where the map name lives.
func TestRealDump(t *testing.T) {
	p := os.Getenv("H7D_REAL")
	if p == "" {
		t.Skip("H7D_REAL not set: no real dump to read")
	}
	d, err := OpenFile(p)
	if err != nil {
		t.Fatal(err)
	}
	defer d.Close()
	if len(d.PTs) == 0 {
		t.Fatal("the dump holds no page table: the process's VAs cannot be read")
	}
	b, ok := d.ReadVirt(0x10000, 4) // the XBE header of the running image
	if !allOK(ok) || string(b) != "XBEH" {
		t.Fatalf("image header at 0x10000: %q %v", b, ok)
	}
	if len(d.Frames(8)) == 0 {
		t.Fatal("no frames in the backtrace")
	}
	var n int
	for pg := uint32(0); pg < d.Hdr.Top; pg++ {
		if c := d.Class(pg); c == PCVerified || c == PCStash || c == PCStashUnv {
			n++
		}
	}
	if uint32(n) != d.Hdr.NData {
		t.Fatalf("stored pages %d, header says %d", n, d.Hdr.NData)
	}
	t.Logf("dump %s: %d pages RAM, %d stored, %d page tables, %d frames", d.Hdr.ID, d.Hdr.Top, n, len(d.PTs), len(d.Frames(8)))
}
