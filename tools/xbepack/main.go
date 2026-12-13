// xbepack builds standalone Xbox .xbe files that are not game images (#776). Go, stdlib only; console code stays C and asm.
//
//	xbepack probe0 [-src loader/probe0] [-out DIR]   build probe0.xbe (report) and probe0_jump.xbe (report, countdown, dry jump)
//	xbepack probe1 -kernel FILE -keys FILE [-src loader/probe1] [-out DIR]   build probe1.xbe for those two files (their sizes and SHA-256 are compiled in; their bytes are not)
//	xbepack tramp-blob [-src loader/probe1]           write loader/probe1/tramp_blob.h, the trampoline's bytes for the game's cave (#827)
//	xbepack info FILE                               print the header fields a loader reads
package main

import (
	"crypto/sha256"
	"flag"
	"fmt"
	"os"
	"path/filepath"
)

func main() {
	if len(os.Args) < 2 {
		fmt.Fprintln(os.Stderr, "usage: xbepack probe0 [-src DIR] [-out DIR] | info FILE")
		os.Exit(2)
	}
	switch os.Args[1] {
	case "probe0":
		fs := flag.NewFlagSet("probe0", flag.ExitOnError)
		src := fs.String("src", filepath.Join("loader", "probe0"), "probe0 sources")
		out := fs.String("out", filepath.Join("builds", "probe0"), "output directory")
		fs.Parse(os.Args[2:])
		if err := buildProbe0(*src, *out); err != nil {
			fmt.Fprintln(os.Stderr, "xbepack:", err)
			os.Exit(1)
		}
	case "probe1":
		fs := flag.NewFlagSet("probe1", flag.ExitOnError)
		src := fs.String("src", filepath.Join("loader", "probe1"), "probe1 sources")
		out := fs.String("out", filepath.Join("builds", "probe1"), "output directory")
		kernel := fs.String("kernel", "", "the kernel file the loader will start (read here for its size and SHA-256 only)")
		keys := fs.String("keys", "", "the key block file the kernel's entry takes (read here for its size and SHA-256 only, never shown)")
		fs.Parse(os.Args[2:])
		if err := buildProbe1(*src, *out, *kernel, *keys); err != nil {
			fmt.Fprintln(os.Stderr, "xbepack:", err)
			os.Exit(1)
		}
	case "tramp-blob":
		fs := flag.NewFlagSet("tramp-blob", flag.ExitOnError)
		src := fs.String("src", filepath.Join("loader", "probe1"), "probe1 sources")
		fs.Parse(os.Args[2:])
		if err := writeTrampBlob(*src); err != nil {
			fmt.Fprintln(os.Stderr, "xbepack:", err)
			os.Exit(1)
		}
	case "info":
		if len(os.Args) != 3 {
			fmt.Fprintln(os.Stderr, "usage: xbepack info FILE")
			os.Exit(2)
		}
		b, err := os.ReadFile(os.Args[2])
		if err == nil {
			var p *Parsed
			if p, err = Parse(b); err == nil {
				fmt.Printf("base %#x image %#x headers %#x flags %#x entry %#x thunk %#x title %q id %#x kernel %q\n", p.Base, p.ImageSize, p.HdrSize, p.Flags, p.Entry, p.Thunk, p.Title, p.TitleID, p.KernelLib)
				for _, s := range p.Sections {
					fmt.Printf("  %-6s va %#x vsize %#x raw %#x bytes %#x flags %#x\n", s.Name, s.VA, s.VSize, s.RawAddr, len(s.Data), s.Flags)
				}
			}
		}
		if err != nil {
			fmt.Fprintln(os.Stderr, "xbepack:", err)
			os.Exit(1)
		}
	default:
		fmt.Fprintln(os.Stderr, "xbepack: unknown command", os.Args[1])
		os.Exit(2)
	}
}

// buildProbe0 makes both files and a SHA256SUMS next to them.
func buildProbe0(src, out string) error {
	t, err := FindTools()
	if err != nil {
		return err
	}
	if err := os.MkdirAll(out, 0o755); err != nil {
		return err
	}
	var sums string
	for _, v := range []struct {
		name  string
		jump  bool
		title string
		id    uint32
	}{{"probe0.xbe", false, "PROBE0 REPORT", 0x50524F42}, {"probe0_jump.xbe", true, "PROBE0 DRY JUMP", 0x50524F43}} {
		tmp, err := os.MkdirTemp("", "probe0-")
		if err != nil {
			return err
		}
		defer os.RemoveAll(tmp)
		elfPath, err := BuildELF(t, src, tmp, v.jump)
		if err != nil {
			return err
		}
		if err := CheckNoSIMD(t, elfPath); err != nil {
			return err
		}
		img, err := FromELF(elfPath, "kthunk", v.title, v.id)
		if err != nil {
			return err
		}
		img.DebugPath = v.name
		b, err := Pack(img)
		if err != nil {
			return err
		}
		if err := os.WriteFile(filepath.Join(out, v.name), b, 0o644); err != nil {
			return err
		}
		sums += fmt.Sprintf("%x  %s\n", sha256.Sum256(b), v.name)
		fmt.Printf("%s: %d bytes\n", filepath.Join(out, v.name), len(b))
	}
	fmt.Print(sums)
	return os.WriteFile(filepath.Join(out, "SHA256SUMS"), []byte(sums), 0o644)
}

// buildProbe1 makes probe1.xbe for one kernel file and one key block file and a SHA256SUMS next to it. Both files are read for their size and hash only:
// never copied into the xbe, never printed.
func buildProbe1(src, out, kernelPath, keysPath string) error {
	if kernelPath == "" || keysPath == "" {
		return fmt.Errorf("probe1 needs -kernel FILE and -keys FILE")
	}
	kernel, err := os.ReadFile(kernelPath)
	if err != nil {
		return err
	}
	keys, err := os.ReadFile(keysPath)
	if err != nil {
		return err
	}
	t, err := FindTools()
	if err != nil {
		return err
	}
	if err := os.MkdirAll(out, 0o755); err != nil {
		return err
	}
	tmp, err := os.MkdirTemp("", "probe1-")
	if err != nil {
		return err
	}
	defer os.RemoveAll(tmp)
	elfPath, err := BuildProbe1(t, src, tmp, kernel, keys)
	if err != nil {
		return err
	}
	if err := CheckNoSIMDExcept(t, elfPath, "tramp_start", "fninit"); err != nil {
		return err
	}
	img, err := FromELF(elfPath, "kthunk", "PROBE1 START KERNEL", 0x50524F44)
	if err != nil {
		return err
	}
	img.DebugPath = "probe1.xbe"
	b, err := Pack(img)
	if err != nil {
		return err
	}
	if err := os.WriteFile(filepath.Join(out, "probe1.xbe"), b, 0o644); err != nil {
		return err
	}
	sums := fmt.Sprintf("%x  probe1.xbe\n", sha256.Sum256(b))
	fmt.Printf("%s: %d bytes\n", filepath.Join(out, "probe1.xbe"), len(b))
	fmt.Printf("kernel file: %d bytes, sha256 %x (compiled in)\n", len(kernel), sha256.Sum256(kernel))
	fmt.Printf("key file: %d bytes, sha256 %x (compiled in; the file is not shown)\n", len(keys), sha256.Sum256(keys))
	// the dry build: the host's partitions on the screen and in a result block, nothing started (#780 level 2)
	dryTmp, err := os.MkdirTemp("", "probe1dry-")
	if err != nil {
		return err
	}
	defer os.RemoveAll(dryTmp)
	dryElf, err := BuildProbe1Dry(t, src, dryTmp, kernel, keys)
	if err != nil {
		return err
	}
	if err := CheckNoSIMDExcept(t, dryElf, "tramp_start", "fninit"); err != nil {
		return err
	}
	dimg, err := FromELF(dryElf, "kthunk", "PROBE1 PARTITIONS DRY", 0x50524F45)
	if err != nil {
		return err
	}
	dimg.DebugPath = "probe1_dry.xbe"
	db, err := Pack(dimg)
	if err != nil {
		return err
	}
	if err := os.WriteFile(filepath.Join(out, "probe1_dry.xbe"), db, 0o644); err != nil {
		return err
	}
	addr, err := ElfSymbol(dryElf, "dry_result")
	if err != nil {
		return err
	}
	sums += fmt.Sprintf("%x  probe1_dry.xbe\n", sha256.Sum256(db))
	fmt.Printf("%s: %d bytes; its result block (magic H7DR) is at %#x\n", filepath.Join(out, "probe1_dry.xbe"), len(db), addr)
	fmt.Print(sums)
	return os.WriteFile(filepath.Join(out, "SHA256SUMS"), []byte(sums), 0o644)
}
