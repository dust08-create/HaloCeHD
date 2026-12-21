package main

import (
	"cmp"
	"encoding/binary"
	"fmt"
	"io"
	"os"
	"path/filepath"
)

const (
	dolbyVA, dolbyVSize  = 0x3A5FA0, 0x6D98
	overlayBaseWord      = 0x300
	configVA, configSz   = 0x3ACCD8, 0x60
	bootVA, bootSize     = 0x3A5FA0, 0x320
	loaderVA, loaderSize = 0x3A62C0, 0x580
	loaderScratch        = 0x600
)

var epOverlays = [][2]uint32{
	{0x3A6840, 0x2B3}, {0x3A7310, 0x844}, {0x3A9420, 0x652}, {0x3AAD68, 0x6D3}, {0x3AC8B8, 0x07D}, {0x3ACAB0, 0x08A},
}

type epPart struct {
	name string
	data []byte
}

func epParts(xbePath string) (parts []epPart, err error) {
	secs, err := loadXBE(xbePath)
	if err != nil {
		return nil, err
	}
	var sec []byte
	for _, s := range secs {
		if s.name == "DOLBY" {
			if s.va != dolbyVA || s.vsize != dolbyVSize {
				return nil, fmt.Errorf("ep: DOLBY at %#x size %#x, expected %#x", s.va, s.vsize, dolbyVA)
			}
			sec = make([]byte, s.vsize)
			copy(sec, s.data)
		}
	}
	if sec == nil {
		return nil, fmt.Errorf("ep: XBE has no DOLBY section")
	}
	add := func(name string, va, sz uint32) error {
		if va < dolbyVA || va-dolbyVA+sz > uint32(len(sec)) {
			return fmt.Errorf("ep: range %#x+%#x is outside DOLBY", va, sz)
		}
		parts = append(parts, epPart{name, sec[va-dolbyVA : va-dolbyVA+sz]})
		return nil
	}
	if err := cmp.Or(add("boot", bootVA, bootSize), add("loader", loaderVA, loaderSize)); err != nil {
		return nil, err
	}
	var totalOv uint32
	for i, o := range epOverlays {
		if err := add(fmt.Sprintf("ov%d", i), o[0], o[1]*4); err != nil {
			return nil, err
		}
		totalOv += o[1]
	}
	if err := add("config", configVA, configSz); err != nil {
		return nil, err
	}
	scratch := make([]byte, (overlayBaseWord+totalOv+configSz/4)*4)
	copy(scratch, parts[0].data)
	copy(scratch[loaderScratch:], parts[1].data)
	w := uint32(overlayBaseWord)
	for i, o := range epOverlays {
		copy(scratch[w*4:], parts[2+i].data)
		w += o[1]
	}
	copy(scratch[w*4:], parts[2+len(epOverlays)].data)
	return append(parts, epPart{"dolby", sec}, epPart{"ep_scratch", scratch}), nil
}

func epCheck(parts []epPart) error {
	by := map[string][]byte{}
	for _, p := range parts {
		by[p.name] = p.data
		for i := 0; p.name != "dolby" && i+4 <= len(p.data); i += 4 {
			if binary.LittleEndian.Uint32(p.data[i:]) >= 1<<24 {
				return fmt.Errorf("%s has a word above 24 bits", p.name)
			}
		}
	}
	if len(by["dolby"]) != dolbyVSize || len(by["boot"]) != bootSize || len(by["loader"]) != loaderSize || len(by["config"]) != configSz || configVA+configSz != dolbyVA+dolbyVSize {
		return fmt.Errorf("a part has the wrong size")
	}
	for i, o := range epOverlays {
		if uint32(len(by[fmt.Sprintf("ov%d", i)])) != o[1]*4 || o[0]+o[1]*4 > configVA {
			return fmt.Errorf("overlay %d invalid", i)
		}
	}
	return nil
}

func epCommand(out, errw io.Writer, xbePath, outDir string, check bool) int {
	xbePath = cmp.Or(xbePath, findUp("base/defaultHaloCE.xbe"), filepath.Join("base", "defaultHaloCE.xbe"))
	parts, err := epParts(xbePath)
	if err == nil && check {
		if err = epCheck(parts); err == nil {
			fmt.Fprintf(out, "ep check ok: DOLBY %#x+%#x, %d parts\n", dolbyVA, dolbyVSize, len(parts))
			return 0
		}
	}
	if err == nil {
		if outDir == "" {
			if p := findUp(filepath.Join("re", "ep")); p != "" {
				outDir = filepath.Join(p, "local")
			} else {
				outDir = filepath.Join("re", "ep", "local")
			}
		}
		if err = os.MkdirAll(outDir, 0o755); err == nil {
			for _, p := range parts {
				if err = os.WriteFile(filepath.Join(outDir, p.name+".bin"), p.data, 0o644); err != nil {
					break
				}
			}
		}
	}
	if err != nil {
		fmt.Fprintf(errw, "re: %s\n", err)
		return 1
	}
	fmt.Fprintf(out, "wrote %d files to %s (local only, gitignored)\n", len(parts), outDir)
	return 0
}
