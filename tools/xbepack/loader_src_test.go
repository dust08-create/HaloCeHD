package main

import (
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"testing"
)

// Source-level checks for both loader programs (#776, #780). They read the files each program is built from, the shared ones in loader/common
// included, since the linked code computes PCI and port numbers at run time. The linked code is checked separately (TestRealBuild, probe1_test.go).

const (
	commonDir = "../../loader/common"
	src1Dir   = "../../loader/probe1"
)

type prog struct {
	name  string
	dir   string
	files []string // every source the program is built from, with the shared ones as common/<name>
}

var (
	probe0Prog = prog{"probe0", srcDir, []string{"main.c", "tramp.asm", "common/hw.c", "common/gfx.c", "common/quiesce.h", "common/quiesce_stages.inc", "common/text.h"}}
	probe1Prog = prog{"probe1", src1Dir, []string{"main.c", "stage.c", "tramp.asm", "common/hw.c", "common/gfx.c", "common/check.c", "common/live.c", "common/quiesce.h",
		"common/quiesce_stages.inc", "common/text.h"}}
)

func (p prog) path(f string) string {
	if strings.HasPrefix(f, "common/") {
		return filepath.Join(commonDir, strings.TrimPrefix(f, "common/"))
	}
	return filepath.Join(p.dir, f)
}

func (p prog) read(t *testing.T, f string) string {
	t.Helper()
	b, err := os.ReadFile(p.path(f))
	if err != nil {
		t.Fatal(err)
	}
	return string(b)
}

func (p prog) all(t *testing.T) string {
	var b strings.Builder
	for _, f := range p.files {
		b.WriteString(p.read(t, f))
		b.WriteString("\n")
	}
	return b.String()
}

var blockComment = regexp.MustCompile(`(?s)/\*.*?\*/`)

// The PCI access: function 0 of bus 0 only, and the only device-0 register read is 0x84.
func TestPCIAccessIsNarrow(t *testing.T) {
	t.Parallel()
	for _, p := range []prog{probe0Prog, probe1Prog} {
		t.Run(p.name, func(t *testing.T) {
			hw := p.read(t, "common/hw.c")
			if !strings.Contains(hw, "(dev << 11)") || regexp.MustCompile(`<<\s*8\b`).MatchString(hw) {
				t.Error("hw.c builds PCI addresses with function bits, or not from the device number alone")
			}
			all := strings.Replace(p.all(t), hw, "", 1) // the calls, not the definitions
			for _, m := range regexp.MustCompile(`pci_r32\(\s*([^,]+),\s*([^)]+)\)`).FindAllStringSubmatch(all, -1) {
				dev, off := strings.TrimSpace(m[1]), strings.TrimSpace(m[2])
				switch dev {
				case "0":
					if off != "0x84" {
						t.Errorf("pci_r32 of device 0 at %s: only 0x84 may be read", off)
					}
				case "2", "3", "4", "6", "9", "dev", "devs[i]":
				default:
					t.Errorf("pci_r32 on device %q", dev)
				}
			}
			for _, m := range regexp.MustCompile(`pci_w16\(\s*([^,]+),`).FindAllStringSubmatch(all, -1) {
				if d := strings.TrimSpace(m[1]); d != "devs[i]" {
					t.Errorf("pci_w16 on %q: only the listed bus masters may be written", d)
				}
			}
			if !strings.Contains(all, "{2, 3, 4, 5, 6, 9}") {
				t.Error("the bus-master list changed: review it against the ticket (no 0:0, no codec reset)")
			}
		})
	}
}

// No access to the EEPROM (SMBus address 0xA8/0xA9), the disk's task file, flash or a file write: the only SMBus address either program writes is the
// SMC's 0x20 and it reads 0x21. probe1 names NtCreateFile and NtReadFile (read-only, see TestProbe1Imports) and nothing that writes.
func TestNoForbiddenDevices(t *testing.T) {
	t.Parallel()
	for _, p := range []prog{probe0Prog, probe1Prog} {
		for _, f := range p.files {
			s := strings.ToLower(p.read(t, f))
			bad := []string{"eeprom_", "0xfff00000", "0xffc00000", "ntwritefile", "halwritesmbus", "exsavenonvolatile", "exquerynonvolatile", "ntsetinformation"}
			if p.name == "probe0" {
				bad = append(bad, "ntcreatefile", "ntreadfile")
			}
			for _, b := range bad {
				if strings.Contains(s, b) {
					t.Errorf("%s %s mentions %s", p.name, f, b)
				}
			}
			for _, re := range []string{`\b0xa8\b`, `\b0xa9\b`, `\b0x1f0\b`, `\b0x1f7\b`, `\b0x170\b`} {
				if regexp.MustCompile(re).MatchString(s) {
					t.Errorf("%s %s names %s", p.name, f, re)
				}
			}
		}
	}
}

// A mode word is only ever sent when it is the kernel's own current one or the one documented 480p word (stock spec 17 section 2a): gfx.c holds
// no other eight-digit mode-like literal.
func TestOnlyDocumentedModeWord(t *testing.T) {
	t.Parallel()
	b, err := os.ReadFile(filepath.Join(commonDir, "gfx.c"))
	if err != nil {
		t.Fatal(err)
	}
	code := blockComment.ReplaceAllString(string(b), "")
	for _, m := range regexp.MustCompile(`0x[0-9A-Fa-f]{8}\b`).FindAllString(code, -1) {
		if strings.ToLower(m) != "0x88070701" && !strings.HasPrefix(strings.ToLower(m), "0xfd") { // 0xFD... are NV2A register addresses
			t.Errorf("gfx.c holds the literal %s: only the documented 480p word may be sent", m)
		}
	}
	if !strings.Contains(code, "0x88070701") {
		t.Error("the documented 480p word is gone from gfx.c")
	}
}

// probe0 depends on nothing about the folder it is started from: no path, drive, partition or file name is compared or built anywhere; the path is
// only read from the kernel and shown.
func TestNothingDependsOnTheLaunchFolder(t *testing.T) {
	t.Parallel()
	p := probe0Prog
	for _, f := range p.files {
		code := blockComment.ReplaceAllString(p.read(t, f), "")
		for _, bad := range []string{"Harddisk", "Partition", "\\\\Device", "strcmp", "strncmp", "D:\\\\", ".xbe\""} {
			if strings.Contains(code, bad) {
				t.Errorf("%s uses %q", f, bad)
			}
		}
	}
	// S.path is written once (from the kernel) and read only to be drawn
	uses := regexp.MustCompile(`S\.path`).FindAllStringIndex(p.read(t, "main.c"), -1)
	if len(uses) == 0 || len(uses) > 8 {
		t.Errorf("S.path appears %d times: re-check that it is only displayed", len(uses))
	}
}

// #895: loader/ is GPL-2.0-only and the game's .xbe is MIT: no file of src/ includes anything under loader/ (the -MD list of a det-ctr build is the same set).
func TestNoLoaderFileInTheGame(t *testing.T) {
	t.Parallel()
	// the build's own input list: every file the compiler opens for src/occ.c as a det-ctr dev build compiles it (gcc -MM)
	args := []string{"-MM", "-DTELEM", "-DDETCTR", "-DDV_CAP=1", "-DKS_SIZE=1"}
	for i := 0; i < 8; i++ {
		args = append(args, "-DKS_H"+string(rune('0'+i))+"=0")
	}
	if out, err := run(tools(t).CC, append(args, "../../src/occ.c")...); err != nil || !strings.Contains(out, "swap_hw.c") || strings.Contains(out, "loader/") {
		t.Errorf("the det-ctr build's input list holds a file of loader/, or does not list swap_hw.c (%v)", err)
	}
	inc := regexp.MustCompile(`(?m)^\s*[#%]\s*include\s+["<][^">]*loader/`)
	filepath.WalkDir("../../src", func(p string, d os.DirEntry, err error) error {
		if err == nil && !d.IsDir() {
			if b, _ := os.ReadFile(p); inc.Match(b) {
				t.Errorf("%s includes a file of loader/ (GPL-2.0-only)", p)
			}
		}
		return nil
	})
}
