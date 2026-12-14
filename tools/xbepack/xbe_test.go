package main

import (
	"bytes"
	"crypto/sha1"
	"encoding/binary"
	"strings"
	"testing"
)

func sampleImage() Image {
	text := bytes.Repeat([]byte{0x90}, 0x1234)
	text[0] = 0xC3
	data := make([]byte, 0x40)
	for i := range data {
		data[i] = byte(i)
	}
	return Image{
		Base:    0x10000,
		Title:   "PROBE0 TEST",
		TitleID: 0x50524F42,
		Sections: []Section{
			{Name: ".text", VA: 0x11000, Data: text, VSize: uint32(len(text)), Flags: secExec | secPreload},
			{Name: ".data", VA: 0x14000, Data: data, VSize: 0x300, Flags: secWritable | secPreload},
		},
		Entry:     0x11000,
		Thunk:     0x14000,
		DebugPath: "t.xbe",
	}
}

func TestPackParseRoundTrip(t *testing.T) {
	t.Parallel()
	img := sampleImage()
	b, err := Pack(img)
	if err != nil {
		t.Fatal(err)
	}
	p, err := Parse(b)
	if err != nil {
		t.Fatal(err)
	}
	if p.Base != 0x10000 || p.HdrSize != 0x1000 {
		t.Errorf("base %#x headers %#x", p.Base, p.HdrSize)
	}
	if p.Entry != img.Entry || p.Thunk != img.Thunk {
		t.Errorf("entry %#x thunk %#x read back, want %#x %#x", p.Entry, p.Thunk, img.Entry, img.Thunk)
	}
	if p.Title != "PROBE0 TEST" || p.TitleID != 0x50524F42 || p.KernelLib != "XBOXKRNL" {
		t.Errorf("title %q id %#x lib %q", p.Title, p.TitleID, p.KernelLib)
	}
	if p.Flags != 0 {
		t.Errorf("init flags %#x: the probe asks for no utility drive, no 64 MB limit", p.Flags)
	}
	if len(p.Sections) != 2 {
		t.Fatalf("%d sections", len(p.Sections))
	}
	for i, s := range p.Sections {
		w := img.Sections[i]
		if s.Name != w.Name || s.VA != w.VA || s.VSize != w.VSize || s.Flags != w.Flags || !bytes.Equal(s.Data, w.Data) {
			t.Errorf("section %d read back as %+v", i, s)
		}
		if s.RawAddr%pageSize != 0 || s.RawAddr < 0x1000 {
			t.Errorf("section %s raw address %#x not on a page above the header", s.Name, s.RawAddr)
		}
		// The digest, computed here from its definition (SHA-1 of the 4-byte size, then the bytes), not through SectionDigest.
		h := sha1.New()
		var n [4]byte
		binary.LittleEndian.PutUint32(n[:], uint32(len(w.Data)))
		h.Write(n[:])
		h.Write(w.Data)
		if !bytes.Equal(s.DigestInFile[:], h.Sum(nil)) {
			t.Errorf("section %s digest differs", s.Name)
		}
	}
	// image size covers the end of the last section (.data VA 0x14000 + 0x300), rounded to a page, from the base
	if p.ImageSize != 0x5000 {
		t.Errorf("image size %#x", p.ImageSize)
	}
	// the entry and thunk are stored encoded, not plain
	if binary.LittleEndian.Uint32(b[0x128:]) == img.Entry || binary.LittleEndian.Uint32(b[0x158:]) == img.Thunk {
		t.Error("entry or thunk stored in the clear")
	}
	if binary.LittleEndian.Uint32(b[0x110:]) != 0x178 || binary.LittleEndian.Uint32(b[0x178:]) != 0x1D0 {
		t.Error("image header or certificate size field wrong")
	}
	if len(b)%pageSize != 0 {
		t.Errorf("file length %#x not page aligned", len(b))
	}
}

func TestPackRefuses(t *testing.T) {
	t.Parallel()
	cases := map[string]func(*Image){
		"entry outside":   func(i *Image) { i.Entry = 0x90000 },
		"thunk outside":   func(i *Image) { i.Thunk = 0x1000 },
		"VA not page":     func(i *Image) { i.Sections[0].VA = 0x11010 },
		"VA in header":    func(i *Image) { i.Sections[0].VA = 0x10000 },
		"vsize below raw": func(i *Image) { i.Sections[1].VSize = 1 },
		"title too long":  func(i *Image) { i.Title = strings.Repeat("A", 40) },
		"no sections":     func(i *Image) { i.Sections = nil },
	}
	for name, mut := range cases {
		img := sampleImage()
		mut(&img)
		if _, err := Pack(img); err == nil {
			t.Errorf("%s: Pack accepted it", name)
		}
	}
}

func TestParseRefusesJunk(t *testing.T) {
	t.Parallel()
	if _, err := Parse([]byte("nope")); err == nil {
		t.Error("short junk accepted")
	}
	b, _ := Pack(sampleImage())
	b[0] = 'Z'
	if _, err := Parse(b); err == nil {
		t.Error("bad magic accepted")
	}
	b, _ = Pack(sampleImage())
	if _, err := Parse(b[:0x300]); err == nil {
		t.Error("truncated file accepted")
	}
}
