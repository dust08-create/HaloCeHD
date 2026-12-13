package main

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
)

// The trampoline as a byte array (#827). The game's cave is built by h7 with nasm over src/halo720.asm and gcc over occ.c, and C cannot name an asm label of the
// cave, so the cave's C code carries the trampoline's bytes as data: loader/probe1/tramp_blob.h, made from tramp.asm by `xbepack tramp-blob` and kept in step by a
// test (TestTrampBlobIsCurrent). The trampoline is position independent (relative jumps and calls, every datum through EBX), so the flat binary is the same
// bytes as the .text of probe1's tramp.o between tramp_start and tramp_end (TestTrampBlobIsProbe1sText).

// TrampBlob assembles loader/probe1/tramp.asm (srcDir) as a flat binary in dir (layout.inc is written there from layout.h).
func TrampBlob(t Tools, srcDir, dir string) ([]byte, error) {
	lay, err := os.ReadFile(filepath.Join(srcDir, "layout.h"))
	if err != nil {
		return nil, err
	}
	inc, err := LayoutInc(string(lay))
	if err != nil {
		return nil, err
	}
	if err := os.WriteFile(filepath.Join(dir, "layout.inc"), []byte(inc), 0o644); err != nil {
		return nil, err
	}
	out := filepath.Join(dir, "tramp.bin")
	if _, err := run(t.Nasm, "-f", "bin", "-I", dir+string(filepath.Separator), "-o", out, filepath.Join(srcDir, "tramp.asm")); err != nil {
		return nil, err
	}
	return os.ReadFile(out)
}

// TrampBlobHeader is the C header: the bytes, 16 to a line, LF line ends.
func TrampBlobHeader(b []byte) string {
	var s strings.Builder
	s.WriteString("/* SPDX-License-Identifier: GPL-2.0-only\n")
	s.WriteString(" * generated from tramp.asm by `xbepack tramp-blob` (#827); do not edit. The trampoline's bytes for the game's cave (src/dev/swap.c); probe1 links tramp.asm itself. */\n")
	fmt.Fprintf(&s, "static const u8 swap_tramp[%d] = {\n", len(b))
	for i := 0; i < len(b); i += 16 {
		s.WriteString("   ")
		for j := i; j < i+16 && j < len(b); j++ {
			fmt.Fprintf(&s, " 0x%02X,", b[j])
		}
		s.WriteString("\n")
	}
	s.WriteString("};\n")
	return s.String()
}

func writeTrampBlob(src string) error {
	t, err := FindTools()
	if err != nil {
		return err
	}
	tmp, err := os.MkdirTemp("", "tramp-")
	if err != nil {
		return err
	}
	defer os.RemoveAll(tmp)
	b, err := TrampBlob(t, src, tmp)
	if err != nil {
		return err
	}
	out := filepath.Join(src, "tramp_blob.h")
	fmt.Printf("%s: %d bytes\n", out, len(b))
	return os.WriteFile(out, []byte(TrampBlobHeader(b)), 0o644)
}
