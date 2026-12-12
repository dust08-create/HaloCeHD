package main

import (
	"crypto/sha256"
	"encoding/binary"
	"testing"
)

// kfile_check and keys_check on the real code: every refusal is shown with a file that has exactly that one fault, and the hash mismatch is the real
// SHA-256 of the real bytes.
const (
	rcOK, rcSize, rcHash, rcHeader, rcNoKeys = 0, 1, 2, 3, 4
)

func TestProbe1KfileCheck(t *testing.T) {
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

func TestProbe1KeysCheck(t *testing.T) {
	p := buildP1(t, synthKernel(synthImage, 6))
	c := p.machine(t)
	const fbuf, ebuf = 0x00900000, 0x00F00000
	check := func(file []byte, expSize uint32, expSum [32]byte) int {
		copy(c.mem[fbuf:], file)
		c.w32(ebuf, expSize)
		copy(c.mem[ebuf+4:], expSum[:])
		rc, err := c.call(p.fn(t, "keys_check"), fbuf, uint32(len(file)), ebuf)
		if err != nil {
			t.Fatal(err)
		}
		return int(rc)
	}
	good := synthKeys(4, 77)
	gsum := sha256.Sum256(good)
	if rc := check(good, uint32(len(good)), gsum); rc != rcOK {
		t.Fatalf("a good key file: rc %d", rc)
	}
	if rc := check(good[:len(good)-4], uint32(len(good)), gsum); rc != rcSize {
		t.Errorf("a truncated key file: rc %d, want %d", rc, rcSize)
	}
	flip := append([]byte(nil), good...)
	flip[10] ^= 1
	if rc := check(flip, uint32(len(good)), gsum); rc != rcHash {
		t.Errorf("one flipped bit: rc %d, want %d", rc, rcHash)
	}
	shape := func(name string, f func(b []byte) []byte) {
		b := f(append([]byte(nil), good...))
		if rc := check(b, uint32(len(b)), sha256.Sum256(b)); rc != rcNoKeys {
			t.Errorf("%s: rc %d, want %d", name, rc, rcNoKeys)
		}
	}
	shape("marker wrong", func(b []byte) []byte { copy(b[32:], "OXBX"); return b })
	shape("count does not fit the length", func(b []byte) []byte { binary.LittleEndian.PutUint32(b[36:], 5); return b })
	shape("count huge", func(b []byte) []byte { binary.LittleEndian.PutUint32(b[36:], 0x7FFFFFFF); return b })
	shape("count zero", func(b []byte) []byte { binary.LittleEndian.PutUint32(b[36:], 0); return b })
	tooBig := synthKeys(0x400/40+1, 78)
	if rc := check(tooBig, uint32(len(tooBig)), sha256.Sum256(tooBig)); rc != rcSize {
		t.Errorf("a key file past the limit: rc %d, want %d", rc, rcSize)
	}
	tooSmall := synthKeys(0, 79)[:36]
	if rc := check(tooSmall, uint32(len(tooSmall)), sha256.Sum256(tooSmall)); rc != rcSize {
		t.Errorf("a key file under the minimum: rc %d, want %d", rc, rcSize)
	}
}
