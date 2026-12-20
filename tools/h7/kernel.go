package main

import (
	"bytes"
	"encoding/binary"
	"encoding/hex"
	"flag"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
)

// The kernel pin (#806 S1, D-arch-296, D-arch-299, D-arch-305): src/recipe/kernel.tsv names the one kernel image every flavour carries as
// data in the section H7KRNL (flags 0: not preloaded, not writable, not executable), appended after the cave. The pin holds the size and the
// SHA-256 of the file, never its bytes (the repository is public). The bytes come from a local store: H7_KERNEL=FILE, else
// %LOCALAPPDATA%\h7\kernel\<sha256>.bin, filled by `h7 kernel FILE`. A file that does not match the pin is never used.

const (
	kernelPinFile  = "src/recipe/kernel.tsv"
	kernelSecName  = "H7KRNL"
	kernelSecFlags = 0
)

type kernelPin struct {
	Size    int64
	SHA     string
	DevSize int64  // optional: watchdog/crash kernel (-watchdog 1) for playtest & dev; 0 means share release pin
	DevSHA  string // optional: SHA-256 of dev/playtest kernel
}

// hasDevPin reports whether kernel.tsv defines a separate watchdog/crash kernel for playtest and dev.
func (p *kernelPin) hasDevPin() bool {
	return p != nil && p.DevSize > 0 && p.DevSHA != ""
}

// forFlavour returns the kernel pin that applies to a build flavour: playtest and dev use dev_size/dev_sha256 when set, release always uses size/sha256.
func (p *kernelPin) forFlavour(name string) *kernelPin {
	if p == nil || !p.hasDevPin() || (name != "dev" && name != "playtest") {
		return p
	}
	return &kernelPin{Size: p.DevSize, SHA: p.DevSHA}
}

// parseKernelPin reads the pin table; ok is false when the table has no size or sha256 row.
func parseKernelPin(text string) (*kernelPin, error) {
	t, err := parseTSV(kernelPinFile, text, []string{"key", "value"})
	if err != nil {
		return nil, err
	}
	p := &kernelPin{}
	for _, r := range t.rows {
		switch r[0] {
		case "size":
			n, err := strconv.ParseInt(r[1], 0, 64)
			if err != nil || n <= 0 || n > 8<<20 {
				return nil, xef("%s: size %q is not a size in bytes", kernelPinFile, r[1])
			}
			p.Size = n
		case "sha256":
			if len(r[1]) != 64 {
				return nil, xef("%s: sha256 %q is not 64 hex digits", kernelPinFile, r[1])
			}
			if _, err := hex.DecodeString(r[1]); err != nil {
				return nil, xef("%s: sha256 %q is not hex", kernelPinFile, r[1])
			}
			p.SHA = strings.ToLower(r[1])
		case "dev_size":
			n, err := strconv.ParseInt(r[1], 0, 64)
			if err != nil || n <= 0 || n > 8<<20 {
				return nil, xef("%s: dev_size %q is not a size in bytes", kernelPinFile, r[1])
			}
			p.DevSize = n
		case "dev_sha256":
			if len(r[1]) != 64 {
				return nil, xef("%s: dev_sha256 %q is not 64 hex digits", kernelPinFile, r[1])
			}
			if _, err := hex.DecodeString(r[1]); err != nil {
				return nil, xef("%s: dev_sha256 %q is not hex", kernelPinFile, r[1])
			}
			p.DevSHA = strings.ToLower(r[1])
		}
	}
	if p.Size == 0 || p.SHA == "" {
		return nil, xef("%s: needs a size row and a sha256 row", kernelPinFile)
	}
	if (p.DevSize == 0) != (p.DevSHA == "") {
		return nil, xef("%s: dev_size and dev_sha256 must be given together", kernelPinFile)
	}
	return p, nil
}

// loadKernelPin reads the pin of a checkout from the working tree; nil, nil when the checkout has none.
func loadKernelPin(root string) (*kernelPin, error) {
	b, err := os.ReadFile(filepath.Join(root, filepath.FromSlash(kernelPinFile)))
	if os.IsNotExist(err) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	return parseKernelPin(string(b))
}

// matches is whether b is the pinned kernel.
func (p *kernelPin) matches(b []byte) bool {
	return int64(len(b)) == p.Size && sha256hex(b) == p.SHA
}

// kernelFix is the one-line fix of a missing kernel.
const kernelFix = "run `h7 kernel FILE` once with the pinned kernel file (or set H7_KERNEL=FILE); the bytes are local only, never committed"

// findBytes returns the pinned kernel's bytes and where they came from, or an error that says how to fix it.
func (p *kernelPin) findBytes() ([]byte, string, error) {
	if f := os.Getenv("H7_KERNEL"); f != "" {
		b, err := os.ReadFile(f)
		if err != nil {
			return nil, "", xef("H7_KERNEL=%s: %v", f, err)
		}
		if !p.matches(b) {
			return nil, "", xef("H7_KERNEL=%s is %d B, sha256 %s: not the pinned kernel (%d B, sha256 %s, %s)", f, len(b), short(sha256hex(b)), p.Size, short(p.SHA), kernelPinFile)
		}
		return b, f, nil
	}
	d := h7Local("kernel")
	if d == "" {
		return nil, "", xef("the pinned kernel (%s) is not available and the store folder is unknown: %s", short(p.SHA), kernelFix)
	}
	f := filepath.Join(d, p.SHA+".bin")
	b, err := os.ReadFile(f)
	if err != nil {
		return nil, "", xef("the pinned kernel (%d B, sha256 %s) is not in the h7 kernel store: %s", p.Size, short(p.SHA), kernelFix)
	}
	if !p.matches(b) {
		return nil, "", xef("the stored kernel %s does not match the pin (%d B, sha256 %s)", f, len(b), short(sha256hex(b)))
	}
	return b, f, nil
}

// dev flavours compile the pin into the cave (the reader checks what it read against it): -DKS_SIZE and -DKS_H0..KS_H7, the
// SHA-256 as eight big-endian words.
func (p *kernelPin) defines() []string {
	d := []string{"KS_SIZE=" + strconv.FormatInt(p.Size, 10)}
	raw, _ := hex.DecodeString(p.SHA)
	for i := 0; i < 8; i++ {
		d = append(d, xsp("KS_H%d=0x%08Xu", i, binary.BigEndian.Uint32(raw[4*i:])))
	}
	return d
}

// kernelSection is the H7KRNL section of an xbe: its table row and the raw bytes it holds.
type kernelSection struct {
	Flags      uint32
	VA, VS     int64
	Raw, RawSz int64
}

// findKernelSection reads the section table of a built xbe and returns the section named H7KRNL (nil when there is none).
func findKernelSection(x []byte) (*kernelSection, error) {
	_, _, secs, err := xbeSections(x)
	if err != nil {
		return nil, err
	}
	for _, s := range secs {
		if string(s.name) == kernelSecName {
			return &kernelSection{Flags: s.words[0], VA: int64(s.words[1]), VS: int64(s.words[2]), Raw: int64(s.words[3]), RawSz: int64(s.words[4])}, nil
		}
	}
	return nil, nil
}

// kernelBytes is the first n bytes of the section's raw data (the rest is zero padding to the page).
func (s *kernelSection) bytes(x []byte, n int64) ([]byte, error) {
	if n > s.RawSz || s.Raw < 0 || s.Raw+n > int64(len(x)) {
		return nil, xef("section %s: %d B raw at 0x%x does not hold %d B in an image of %d B", kernelSecName, s.RawSz, s.Raw, n, len(x))
	}
	return x[s.Raw : s.Raw+n], nil
}

// addKernel appends the H7KRNL section holding the pinned kernel to a built xbe.
func addKernel(x []byte, kern []byte) ([]byte, secInfo, error) {
	out, info, err := addSection(x, kernelSecName, int64(len(kern)), kernelSecFlags)
	if err != nil {
		return nil, info, err
	}
	copy(out[info.raw:], kern)
	return out, info, nil
}

func init() {
	register(&Cmd{
		Name:  "kernel",
		Short: "the pinned kernel (src/recipe/kernel.tsv): check a local file against the pin and store it, or say where it is",
		Usage: "h7 kernel [FILE] [--map MAP] [--root DIR]",
		Help: `
#806 S1 (D-arch-296): every build carries the kernel image as data in the section H7KRNL. src/recipe/kernel.tsv pins its size and SHA-256;
the bytes are never committed (public repository). With a FILE: the file must match the pin (size and sha256) and is copied to the local
store %LOCALAPPDATA%\h7\kernel\<sha256>.bin, where h7 build finds it. Without: prints the pin and where the bytes are (H7_KERNEL=FILE
overrides the store). A build with the pin and no kernel fails with this fix.
With --map MAP (#825): the kernel's lld-link linker map is stored as <sha256>.map beside <sha256>.bin, so that "xbx sym --kernel" can name addresses in the running
kernel. The map must belong to the image: its "Timestamp is" must equal the image's PE TimeDateStamp (a mismatch is refused). A reproducible link prints
00000000 there; then the load address and the range of every symbol are checked against the image instead (weaker, and the output says so).
Exit: 0 the kernel is available (stored), 1 the file does not match the pin or the map is not this kernel's, 2 bad arguments or no pin, 4 the kernel is not available (no FILE given).
Example: h7 kernel agent/oxos/probe17c/oxos_probe1_kernel.bin --map agent/oxos/probe17c/oxoskrnl.map`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			root := fs.String("root", "", "the checkout (default: the current directory)")
			mapFile := fs.String("map", "", "the kernel's linker map (lld-link): stored as <sha256>.map beside the image, tied to it by the PE TimeDateStamp")
			return func(c *Ctx, pos []string) int {
				refuse := func(f string, a ...any) int {
					xfp(c.Err, "h7 kernel: "+f+"\n", a...)
					return ExitRefused
				}
				rt := absSlash(*root)
				if *root == "" {
					rt = absSlash(".")
				}
				p, err := loadKernelPin(rt)
				if err != nil {
					return refuse("%v", err)
				}
				if p == nil {
					return refuse("%s does not exist: no kernel is pinned", kernelPinFile)
				}
				if len(pos) > 1 {
					return refuse("at most one FILE")
				}
				if len(pos) == 0 {
					b, from, err := p.findBytes()
					xfp(c.Out, "pin: %d B, sha256 %s\n", p.Size, p.SHA)
					if err != nil {
						xfp(c.Out, "kernel: not available: %v\n", err)
						return ExitTool
					}
					xfp(c.Out, "kernel: available at %s\n", from)
					if *mapFile != "" {
						return storeKernelMap(c, p, b, *mapFile)
					}
					if mp := kernelMapPath(p.SHA); mp != "" && fileExists(mp) {
						xfp(c.Out, "map: %s\n", mp)
					} else {
						fmt.Fprintln(c.Out, "map: none (h7 kernel FILE --map MAP stores one: xbx sym --kernel names the kernel's addresses with it)")
					}
					return ExitPass
				}
				b, err := os.ReadFile(pos[0])
				if err != nil {
					return refuse("%v", err)
				}
				if !p.matches(b) {
					if dp := p.forFlavour("dev"); dp.matches(b) {
						p = dp
					} else {
						xfp(c.Out, "FAIL: %s is %d B, sha256 %s; the pin is %d B, sha256 %s\n", pos[0], len(b), sha256hex(b), p.Size, p.SHA)
						return ExitFail
					}
				}
				if *mapFile != "" {
					// refuse a map of another build before anything is stored
					if _, err := readKernelMap(b, *mapFile); err != nil && err != errWeakTie {
						return reportMapError(c, err)
					}
				}
				d := h7Local("kernel")
				if d == "" {
					return refuse("no store folder (LOCALAPPDATA is not set)")
				}
				if err := os.MkdirAll(d, 0o755); err != nil {
					return refuse("%v", err)
				}
				f := filepath.Join(d, p.SHA+".bin")
				if old, err := os.ReadFile(f); err == nil && bytes.Equal(old, b) {
					xfp(c.Out, "PASS: the pinned kernel (%d B, sha256 %s) is already in %s\n", p.Size, short(p.SHA), f)
				} else {
					if err := os.WriteFile(f, b, 0o644); err != nil {
						return refuse("%v", err)
					}
					xfp(c.Out, "PASS: the pinned kernel (%d B, sha256 %s) is stored in %s\n", p.Size, short(p.SHA), f)
				}
				if *mapFile != "" {
					return storeKernelMap(c, p, b, *mapFile)
				}
				return ExitPass
			}
		},
	})
}
