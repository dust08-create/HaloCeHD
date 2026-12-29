package hosttest

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestAsmAllocExceptionsRetired(t *testing.T) {
	root := filepath.Join("..", "..")
	excB, err := os.ReadFile(filepath.Join(root, "tools", "h7", "data", "mem_exceptions.tsv"))
	if err != nil {
		t.Fatal(err)
	}
	for _, fn := range []string{"src/asm/10_core_hooks.asm", "src/asm/80_data.asm"} {
		if strings.Contains(string(excB), fn) {
			t.Fatalf("%s must be removed from mem_exceptions.tsv", fn)
		}
	}
	for _, fn := range []string{"src/asm/00_header.asm", "src/asm/10_core_hooks.asm", "src/asm/80_data.asm"} {
		raw, err := os.ReadFile(filepath.Join(root, filepath.FromSlash(fn)))
		if err != nil {
			t.Fatal(err)
		}
		for _, sym := range []string{"ptr_MmAllocateContiguous", "ORDINAL_MmAllocateContiguous"} {
			if strings.Contains(string(raw), sym) {
				t.Fatalf("%s must not reference dead symbol %q", fn, sym)
			}
		}
	}
}
