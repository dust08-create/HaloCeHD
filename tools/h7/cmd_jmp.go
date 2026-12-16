package main

import (
	"bytes"
	"cmp"
	"crypto/sha256"
	"encoding/hex"
	"flag"
	"fmt"
	"hash/crc32"
	"os"
	"path/filepath"
	"strconv"
	"strings"
)

// Jay's Magic Patcher (.JMP, #974): a shareable patch holding only the bytes that differ from the stock
// xbe, plus everything appended past its end (.cave, H7BOOT, H7KRNL). No unmodified stock byte is emitted:
// offset records are the exact changed runs, never merged across an unchanged byte.

func init() {
	register(&Cmd{
		Name:  "jmp",
		Short: "write a Jay's Magic Patcher (.JMP) file from the stock and a built xbe",
		Usage: "h7 jmp --stock FILE --mod FILE --out FILE [--notes TEXT] [--author NAME] [--verify=false]",
		Help: `
Writes a .JMP that turns --stock (the stock xbe) into --mod (a built release or playtest xbe): the 7-line
header (the stock CRC-32 in the version line, so PatchHub can check the stock file), one offset record per
exact changed run inside the stock length, then APPEND records (64 KiB chunks) for the bytes past it.
No unmodified stock byte is included. --mod must not be shorter than --stock.
  --notes TEXT    the header notes line (default: Halo720)
  --author NAME   the header author line (default: dust08)
  --verify        apply the .JMP back onto --stock in memory and require its sha256 to equal --mod's
                  before writing --out (default: true; --verify=false skips it)
Exit: 0 written, 1 verification or writing failed, 2 refused (missing flag, unreadable input, --out is an input).
Example: h7 jmp --stock base/defaultHaloCE.xbe --mod builds/t1.xbe --out builds/t1.jmp`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			var stock, mod, out, notes, author string
			var verify bool
			fs.StringVar(&stock, "stock", "", "the stock xbe")
			fs.StringVar(&mod, "mod", "", "the built xbe (release or playtest)")
			fs.StringVar(&out, "out", "", "the .JMP file to write")
			fs.StringVar(&notes, "notes", "Halo720", "the header notes line")
			fs.StringVar(&author, "author", "dust08", "the header author line")
			fs.BoolVar(&verify, "verify", true, "round-trip the .JMP in memory before writing it")
			return func(c *Ctx, pos []string) int {
				fail := func(code int, f string, a ...any) int {
					fmt.Fprintf(c.Err, "h7 jmp: "+f+"\n", a...)
					return code
				}
				if len(pos) > 0 || stock == "" || mod == "" || out == "" {
					return fail(ExitRefused, "--stock, --mod and --out are required, with no positional arguments")
				}
				absOut, errOut := filepath.Abs(out)
				for _, in := range []string{stock, mod} {
					if absIn, err := filepath.Abs(in); errOut == nil && err == nil && absOut == absIn {
						return fail(ExitRefused, "--out must not overwrite its input %s", in)
					}
				}
				stockB, e1 := os.ReadFile(stock)
				modB, e2 := os.ReadFile(mod)
				if err := cmp.Or(e1, e2); err != nil {
					return fail(ExitRefused, "%v", err)
				}
				text, err := generateJMP(stockB, modB, author, notes)
				if err != nil {
					return fail(ExitRefused, "%v", err)
				}
				if verify {
					applied, err := applyJMP(stockB, text)
					if err != nil {
						return fail(ExitFail, "verification failed, not writing %s: %v", out, err)
					}
					if sha256.Sum256(applied) != sha256.Sum256(modB) {
						return fail(ExitFail, "verification failed (sha256 mismatch), not writing %s", out)
					}
				}
				if err := os.WriteFile(out, []byte(text), 0o644); err != nil {
					return fail(ExitFail, "%v", err)
				}
				checked := "verified sha256"
				if !verify {
					checked = "not verified"
				}
				fmt.Fprintf(c.Out, "jmp: wrote %s (%d B, stock crc32 %08X, %s)\n", out, len(text), crc32.ChecksumIEEE(stockB), checked)
				return ExitPass
			}
		},
	})
}

// generateJMP renders the .JMP text turning stock into mod. It refuses a mod shorter than stock (a .JMP
// cannot truncate) and an author/notes that would break the fixed 7-line header.
func generateJMP(stock, mod []byte, author, notes string) (string, error) {
	if len(mod) < len(stock) {
		return "", fmt.Errorf("mod is %d B, shorter than stock %d B: a .JMP cannot truncate", len(mod), len(stock))
	}
	if author == "" || strings.ContainsAny(author+notes, "\r\n") {
		return "", fmt.Errorf("author must be non-empty and author/notes must be one line")
	}
	var b strings.Builder
	b.Grow(256 + 2*(len(mod)-len(stock)))
	fmt.Fprintf(&b, "#Jay's Magic Patcher (www.jayxbox.com)\nsystem=Xbox\ngame-title=Halo: Combat Evolved\nregion=NTSC-U\nversion=4D530004 (MS-004) {%08X}\nauthor=%s\nnotes=%s\n",
		crc32.ChecksumIEEE(stock), author, notes)
	for i := 0; i < len(stock); {
		if stock[i] == mod[i] {
			i++
			continue
		}
		start := i
		for i < len(stock) && stock[i] != mod[i] {
			i++
		}
		fmt.Fprintf(&b, "#patch offset 0x%08X (%d B)\n0x%08X:%X\n", start, i-start, start, mod[start:i])
	}
	for chunk, rest := 1, mod[len(stock):]; len(rest) > 0; chunk++ {
		n := min(len(rest), 64<<10)
		fmt.Fprintf(&b, "#append cave/H7BOOT/H7KRNL (chunk %d)\nAPPEND:%X\n", chunk, rest[:n])
		rest = rest[n:]
	}
	return b.String(), nil
}

// applyJMP applies .JMP text to stock: it requires the header's stock CRC-32 to match stock, writes each
// offset record inside the stock length, and appends each APPEND record in order. LF and CRLF both parse.
func applyJMP(stock []byte, jmpText string) ([]byte, error) {
	out := bytes.Clone(stock)
	written := make([]bool, len(stock)) // overlapping offset records are refused, not last-one-wins
	wantCRC, crcSeen := crc32.ChecksumIEEE(stock), false
	bad := func(f string, a ...any) ([]byte, error) { return nil, fmt.Errorf("jmp: "+f, a...) }
	for _, line := range strings.Split(jmpText, "\n") {
		line = strings.TrimSpace(line)
		switch {
		case line == "" || strings.HasPrefix(line, "#"):
		case strings.HasPrefix(line, "version="):
			i, j := strings.Index(line, "{"), strings.Index(line, "}")
			if i < 0 || j != i+9 {
				return bad("malformed version line %q", line)
			}
			want, err := strconv.ParseUint(line[i+1:j], 16, 32)
			if err != nil {
				return bad("malformed stock crc32 in %q", line)
			}
			if uint32(want) != wantCRC {
				return bad("stock crc32 %08X, patch is for {%08X}", wantCRC, want)
			}
			crcSeen = true
		case strings.Contains(line, "=") && !strings.HasPrefix(line, "0x") && !strings.HasPrefix(line, "0X"):
			// Another header line (system, game-title, region, author, notes): nothing to apply.
			// Checked before records so a notes/author value may itself contain a colon.
		default:
			off, data, ok := strings.Cut(line, ":")
			b, err := hex.DecodeString(data)
			if !ok || err != nil || len(b) == 0 {
				return bad("malformed record %q", line)
			}
			if strings.EqualFold(off, "APPEND") {
				out = append(out, b...)
				continue
			}
			n, err := strconv.ParseUint(off, 0, 64)
			if err != nil || n+uint64(len(b)) > uint64(len(stock)) {
				return bad("record %q is outside the stock file", line)
			}
			for i := range b {
				if written[n+uint64(i)] {
					return bad("record %q overlaps an earlier record", line)
				}
				written[n+uint64(i)] = true
			}
			copy(out[n:], b)
		}
	}
	if !crcSeen {
		return bad("no version line with a stock crc32")
	}
	return out, nil
}
