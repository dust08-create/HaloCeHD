package main

import (
	"crypto/sha256"
	"encoding/binary"
	"testing"
)

// kfile_check on the real code: every refusal is shown with a file that has exactly that one fault, and the hash mismatch is the real
// SHA-256 of the real bytes.
const (
	rcOK, rcSize, rcHash, rcHeader = 0, 1, 2, 3
)

func TestProbe1KfileCheck(t *testing.T) {
	t.Parallel()
	if testing.Short() {
		t.Skip("long: run without -short")
	}
	p := buildP1(t, synthKernel(synthImage, 6))
	c := p.machine(t)
	const fbuf, ebuf, kbuf = 0x00900000, 0x00F00000, 0x00F01000
	check := func(file []byte, expSize uint32, expSum [32]byte) (int, [2]uint32) {
		copy(c.mem[fbuf:], file)
		c.w32(ebuf, expSize)
		copy(c.mem[ebuf+4:], expSum[:])
		c.w32(kbuf, 0)
		c.w32(kbuf+4, 0)
		rc, err := c.call(p.fn(t, "kfile_check"), fbuf, uint32(len(file)), ebuf, kbuf)
		if err != nil {
			t.Fatal(err)
		}
		return int(rc), [2]uint32{c.r32(kbuf), c.r32(kbuf + 4)}
	}
	good := synthKernel(synthImage, 6)
	gsum := sha256.Sum256(good)
	rc, info := check(good, uint32(len(good)), gsum)
	if rc != rcOK || info != [2]uint32{synthImage, 0x80010000 + synthEntry} {
		t.Fatalf("a good file: rc %d info %#x", rc, info)
	}
	mutate := func(f func(b []byte) []byte) []byte { b := append([]byte(nil), good...); return f(b) }
	// the size and the hash are compared with what the build compiled in, so those faults keep the old expectation
	if rc, _ := check(good[:len(good)-4], uint32(len(good)), gsum); rc != rcSize {
		t.Errorf("a truncated file: rc %d, want %d", rc, rcSize)
	}
	if rc, _ := check(append(append([]byte(nil), good...), 0), uint32(len(good)), gsum); rc != rcSize {
		t.Errorf("a longer file: rc %d, want %d", rc, rcSize)
	}
	if rc, _ := check(good[:0x800], 0x800, sha256.Sum256(good[:0x800])); rc != rcSize {
		t.Errorf("a file under one page: rc %d, want %d", rc, rcSize)
	}
	flip := mutate(func(b []byte) []byte { b[synthImage/2] ^= 1; return b })
	if rc, _ := check(flip, uint32(len(good)), gsum); rc != rcHash {
		t.Errorf("one flipped bit in the image: rc %d, want %d (hash)", rc, rcHash)
	}
	flipEnd := mutate(func(b []byte) []byte { b[len(b)-1] ^= 0x80; return b })
	if rc, _ := check(flipEnd, uint32(len(good)), gsum); rc != rcHash {
		t.Errorf("one flipped bit in the last byte: rc %d, want %d (hash)", rc, rcHash)
	}
	if rc, _ := check(make([]byte, len(good)), uint32(len(good)), gsum); rc != rcHash {
		t.Errorf("an all-zero file: rc %d, want %d", rc, rcHash)
	}
	// header faults: the expectation is that of the faulty file itself, so only the header check can refuse it
	faulty := func(name string, f func(b []byte) []byte) {
		b := mutate(f)
		if rc, _ := check(b, uint32(len(b)), sha256.Sum256(b)); rc != rcHeader {
			t.Errorf("%s: rc %d, want %d", name, rc, rcHeader)
		}
	}
	put := func(b []byte, off int, v uint32) []byte { binary.LittleEndian.PutUint32(b[off:], v); return b }
	faulty("no PE signature", func(b []byte) []byte { return put(b, 0x80, 0x4551) })
	faulty("e_lfanew outside the file", func(b []byte) []byte { return put(b, 0x3C, uint32(len(b))) })
	faulty("e_lfanew inside the DOS header", func(b []byte) []byte { return put(b, 0x3C, 0x20) })
	faulty("ImageBase is not 0x80010000", func(b []byte) []byte { return put(b, 0x80+0x34, 0x80020000) })
	faulty("SizeOfImage past the file", func(b []byte) []byte { return put(b, 0x80+0x50, uint32(len(b))+4) })
	faulty("SizeOfImage short of the file", func(b []byte) []byte { return put(b, 0x80+0x50, uint32(len(b))-4) })
	faulty("entry point outside the image", func(b []byte) []byte { return put(b, 0x80+0x28, synthImage) })
	faulty("entry point zero", func(b []byte) []byte { return put(b, 0x80+0x28, 0) })
}
