package main

import (
	"encoding/binary"
	"fmt"
	"io"
	"os"
	"path/filepath"
)

// ep: extract the stock Encode Processor (EP) program parts from the XBE section DOLBY (was
// tools/dsp/extract_ep.py). The output is copyrighted game bytes: a local, gitignored folder (re/ep/local).
//
// Parts (little-endian u32 words, one 24-bit DSP word per u32, the format dsp56300-disasm reads as u32le):
//   boot.bin 200 words (XBE 0x3A5FA0, scratch byte 0), loader.bin 352 words (0x3A62C0, scratch 0x600),
//   ov0..ov5.bin the overlays (table at 0x19C2EB), config.bin 24 words (0x3ACCD8), dolby.bin the whole
//   section (vsize 0x6D98, zero padded), ep_scratch.bin the scratch image as the loader lays it out.

const (
	dolbyVA          = 0x3A5FA0
	dolbyVSize       = 0x6D98
	overlayBaseWord  = 0x300 // loader 0x19C539: edi = 0x300, scratch byte 0xC00
	configVA         = 0x3ACCD8
	configSize       = 0x60
	bootVA, bootSize = 0x3A5FA0, 0x320
	loaderVA         = 0x3A62C0
	loaderSize       = 0x580
	loaderScratch    = 0x600
)

type epOverlay struct{ va, words uint32 }

var epOverlays = []epOverlay{
	{0x3A6840, 0x2B3}, {0x3A7310, 0x844}, {0x3A9420, 0x652}, {0x3AAD68, 0x6D3}, {0x3AC8B8, 0x07D}, {0x3ACAB0, 0x08A},
}

type epPart struct {
	name string
	data []byte
}

// epParts cuts the DOLBY section of the xbe at path into the named parts, in the order they are written.
func epParts(xbePath string) ([]epPart, error) {
	secs, err := loadXBE(xbePath)
	if err != nil {
		return nil, err
	}
	var sec []byte
	found := false
	for _, s := range secs {
		if s.name != "DOLBY" {
			continue
		}
		found = true
		if s.va != dolbyVA || s.vsize != dolbyVSize {
			return nil, fmt.Errorf("ep: DOLBY at %#x size %#x, expected %#x / %#x", s.va, s.vsize, dolbyVA, dolbyVSize)
		}
		sec = make([]byte, s.vsize)
		copy(sec, s.data)
	}
	if !found {
		return nil, fmt.Errorf("ep: XBE has no DOLBY section")
	}
	cut := func(va, size uint32) ([]byte, error) {
		if va < dolbyVA || va-dolbyVA+size > uint32(len(sec)) {
			return nil, fmt.Errorf("ep: range %#x+%#x is outside DOLBY", va, size)
		}
		return sec[va-dolbyVA : va-dolbyVA+size], nil
	}
	var parts []epPart
	add := func(name string, va, size uint32) error {
		b, err := cut(va, size)
		parts = append(parts, epPart{name, b})
		return err
	}
	if err := add("boot", bootVA, bootSize); err != nil {
		return nil, err
	}
	if err := add("loader", loaderVA, loaderSize); err != nil {
		return nil, err
	}
	totalOv := uint32(0)
	for i, o := range epOverlays {
		if err := add(fmt.Sprintf("ov%d", i), o.va, o.words*4); err != nil {
			return nil, err
		}
		totalOv += o.words
	}
	if err := add("config", configVA, configSize); err != nil {
		return nil, err
	}
	parts = append(parts, epPart{"dolby", sec})
	scratch := make([]byte, (overlayBaseWord+totalOv+configSize/4)*4)
	copy(scratch, parts[0].data)
	copy(scratch[loaderScratch:], parts[1].data)
	w := uint32(overlayBaseWord)
	for i, o := range epOverlays {
		copy(scratch[w*4:], parts[2+i].data)
		w += o.words
	}
	copy(scratch[w*4:], parts[2+len(epOverlays)].data)
	parts = append(parts, epPart{"ep_scratch", scratch})
	return parts, nil
}

// epCheck verifies sizes, layout and that every DSP word is 24 bits.
func epCheck(parts []epPart) error {
	by := map[string][]byte{}
	for _, p := range parts {
		by[p.name] = p.data
	}
	if len(by["dolby"]) != dolbyVSize || len(by["boot"]) != bootSize || len(by["loader"]) != loaderSize || len(by["config"]) != configSize {
		return fmt.Errorf("a part has the wrong size")
	}
	for i, o := range epOverlays {
		if uint32(len(by[fmt.Sprintf("ov%d", i)])) != o.words*4 {
			return fmt.Errorf("overlay %d has the wrong size", i)
		}
		if o.va+o.words*4 > configVA {
			return fmt.Errorf("overlay %d runs into the config block", i)
		}
	}
	if configVA+configSize != dolbyVA+dolbyVSize {
		return fmt.Errorf("the config block does not end DOLBY")
	}
	for _, p := range parts {
		if p.name == "dolby" {
			continue
		}
		for i := 0; i+4 <= len(p.data); i += 4 {
			if binary.LittleEndian.Uint32(p.data[i:]) >= 1<<24 {
				return fmt.Errorf("%s has a word above 24 bits", p.name)
			}
		}
	}
	return nil
}

// epCommand runs `re ep`: write the parts to out, or with check only verify them.
func epCommand(out, errw io.Writer, xbePath, outDir string, check bool) int {
	if xbePath == "" {
		if p := findUp("base/defaultHaloCE.xbe"); p != "" {
			xbePath = p
		} else {
			xbePath = filepath.Join("base", "defaultHaloCE.xbe")
		}
	}
	parts, err := epParts(xbePath)
	if err == nil && check {
		if err = epCheck(parts); err == nil {
			fmt.Fprintf(out, "ep check ok: DOLBY %#x+%#x, %d parts\n", dolbyVA, dolbyVSize, len(parts))
			return 0
		}
	}
	if err != nil {
		fmt.Fprintf(errw, "re: %s\n", err)
		return 1
	}
	if outDir == "" {
		outDir = filepath.Join("re", "ep", "local")
		if p := findUp(filepath.Join("re", "ep")); p != "" {
			outDir = filepath.Join(p, "local")
		}
	}
	if err := os.MkdirAll(outDir, 0o755); err != nil {
		fmt.Fprintf(errw, "re: %s\n", err)
		return 1
	}
	for _, p := range parts {
		if err := os.WriteFile(filepath.Join(outDir, p.name+".bin"), p.data, 0o644); err != nil {
			fmt.Fprintf(errw, "re: %s\n", err)
			return 1
		}
	}
	fmt.Fprintf(out, "wrote %d files to %s (local only, gitignored)\n", len(parts), outDir)
	return 0
}
