package hosttest

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestKiTrap0EEarlyCR2CaptureOnMain(t *testing.T) {
	b, err := os.ReadFile(filepath.Join("..", "..", "oxos", "kernel", "src", "core", "exceptions.cpp"))
	if err != nil {
		t.Fatalf("read exceptions.cpp: %v", err)
	}
	src := string(b)
	start := strings.Index(src, `extern "C" void KiDispatchTrap(`)
	if start < 0 {
		t.Fatal("KiDispatchTrap not found")
	}
	tail := src[start:]
	end := strings.Index(tail, "\n}\n")
	if end < 0 {
		t.Fatal("KiDispatchTrap closing brace not found")
	}
	fnBody := tail[:end+2]
	if got := strings.Count(fnBody, `mov %%cr2`); got != 1 {
		t.Fatalf("want exactly 1 CR2 read in KiDispatchTrap, got %d", got)
	}
	cr2Idx := strings.Index(fnBody, `mov %%cr2`)
	handlerIdx := strings.Index(fnBody, `TrapHandler`)
	stiIdx := strings.Index(fnBody, `sti`)
	if cr2Idx < 0 || handlerIdx < 0 || stiIdx < 0 || !(cr2Idx < handlerIdx && cr2Idx < stiIdx) {
		t.Fatalf("CR2 read (%d) must precede TrapHandler (%d) and sti (%d)", cr2Idx, handlerIdx, stiIdx)
	}
	for _, want := range []string{`KeBugCheckEx(0x0A, faultCr2,`, `record.ExceptionInformation[1] = faultCr2;`} {
		if !strings.Contains(fnBody, want) {
			t.Fatalf("missing %q in KiDispatchTrap", want)
		}
	}
}
