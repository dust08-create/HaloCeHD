package main

import (
	"fmt"
	"os"
	"path/filepath"
)

// kernelMapPath is where the map of the kernel with this SHA-256 lives in the store ("" when there is no store folder).
func kernelMapPath(sha string) string {
	d := kernelStoreDir()
	if d == "" {
		return ""
	}
	return filepath.Join(d, sha+".map")
}

// errWeakTie is returned with the text when the map's timestamp is 0 (a reproducible link): the map was accepted on the load address and the symbol range.
var errWeakTie = fmt.Errorf("weak tie")

// mapUnreadable is a map file that could not be read (missing, no access): a refusal (exit 2), not a map of another build (exit 1).
type mapUnreadable struct{ error }

func reportMapError(c *Ctx, err error) int {
	if _, ok := err.(mapUnreadable); ok {
		fmt.Fprintf(c.Err, "h7 kernel: %v\n", err)
		return ExitRefused
	}
	fmt.Fprintf(c.Out, "FAIL: %v\n", err)
	return ExitFail
}

// readKernelMap reads the map file and checks it against the image; the text comes back, with errWeakTie when only the weak check could be made.
func readKernelMap(image []byte, path string) (string, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return "", mapUnreadable{err}
	}
	text := string(raw)
	weak, err := checkKernelMap(image, text)
	if err != nil {
		return "", fmt.Errorf("%s: %v", path, err)
	}
	if weak {
		return text, errWeakTie
	}
	return text, nil
}

// storeKernelMap stores the map beside the pinned kernel's image: refuses a map that is not this image's.
func storeKernelMap(c *Ctx, p *kernelPin, image []byte, path string) int {
	text, err := readKernelMap(image, path)
	weak := err == errWeakTie
	if err != nil && !weak {
		return reportMapError(c, err)
	}
	f := kernelMapPath(p.SHA)
	if f == "" {
		fmt.Fprintln(c.Err, "h7 kernel: no store folder (LOCALAPPDATA is not set)")
		return ExitRefused
	}
	if err := os.MkdirAll(filepath.Dir(f), 0o755); err != nil {
		fmt.Fprintf(c.Err, "h7 kernel: %v\n", err)
		return ExitRefused
	}
	if err := os.WriteFile(f, []byte(text), 0o644); err != nil {
		fmt.Fprintf(c.Err, "h7 kernel: %v\n", err)
		return ExitRefused
	}
	tie := "tied to the image by its TimeDateStamp"
	if weak {
		tie = "its timestamp is 0 (reproducible link): tied by load address and symbol range only"
	}
	fmt.Fprintf(c.Out, "PASS: the kernel's map is stored in %s (%s)\n", f, tie)
	return ExitPass
}
