// oxosbuild builds the OXOS kernel file with Go (#829, part of #820). Go, stdlib only; the compiler and linker are LLVM's.
//
//	oxosbuild kernel -src TREE -out DIR [-version 0.6.9] [-llvm DIR]   compile, link and pack the kernel: oxoskrnl.exe, kernel_modules.exe, oxoskrnl.flat.exe
//	oxosbuild flat -kernel oxoskrnl.exe -modules kernel_modules.exe -out oxoskrnl.flat.exe   pack the two PE files as the flat kernel
//	oxosbuild ucode -out ucode.inc FILE...                              the Intel microcode include (was tools/mkucode.py)
//	oxosbuild def -table exports.txt -out oxoskrnl.def [-nm llvm-nm] OBJECT...   the kernel's ordinal .def (was tools/gen_def.py)
//	oxosbuild modules -kernel EXE -map MAP -out EXE [-base 0xB0000000] OBJECT...   link the kernel modules (was tools/link_kernel_modules.py)
//	oxosbuild layout -tree KERNEL_DIR -exe EXE -map MAP [-nm llvm-nm] [-dir D] OBJECT...   check the linked kernel's layout (was tools/check_kernel_layout.py)
//	oxosbuild clib -src TREE                                         fail on title-only Rtl* calls in OXOS code (was tools/check_c_library_use.py)
package main

import (
	"flag"
	"fmt"
	"os"
)

func main() {
	if len(os.Args) < 2 {
		usage()
	}
	var err error
	args := os.Args[2:]
	fs := flag.NewFlagSet(os.Args[1], flag.ExitOnError)
	switch os.Args[1] {
	case "flat":
		kernel := fs.String("kernel", "", "oxoskrnl.exe")
		modules := fs.String("modules", "", "kernel_modules.exe")
		out := fs.String("out", "", "flat kernel")
		flash := fs.Uint("flash", defaultFlashCopy, "flash .data copy")
		fs.Parse(args)
		err = cmdFlat(*kernel, *modules, *out, uint32(*flash))
	case "kernel":
		var c kernelConfig
		fs.StringVar(&c.Src, "src", "", "OXOS tree")
		fs.StringVar(&c.Out, "out", "", "build dir")
		fs.StringVar(&c.Version, "version", "", "VERSION")
		fs.StringVar(&c.LLVM, "llvm", "", "LLVM dir")
		fs.StringVar(&c.Probe1, "probe1", "0", "H720_PROBE1")
		fs.StringVar(&c.Level2, "level2", "0", "H720_START_LEVEL2")
		fs.StringVar(&c.Watchdog, "watchdog", "0", "H720_WATCHDOG")
		fs.StringVar(&c.Bespoke, "bespoke", "", "H720_BESPOKE (default = probe1)")
		fs.StringVar(&c.Stamp, "stamp", "", "build stamp")
		fs.IntVar(&c.Jobs, "j", 8, "parallel compiles")
		fs.Parse(args)
		if c.Src == "" || c.Out == "" {
			err = fmt.Errorf("kernel needs -src and -out")
		} else {
			err = buildKernel(c)
		}
	case "ucode":
		out := fs.String("out", "", "ucode.inc")
		fs.Parse(args)
		err = mkUcode(*out, fs.Args())
	case "def":
		table := fs.String("table", "exports.txt", "export table")
		out := fs.String("out", "", ".def file")
		nm := fs.String("nm", "", "llvm-nm")
		watchdog := fs.String("watchdog", "0", "include watchdog ordinals 448..451")
		fs.Parse(args)
		if *watchdog != "0" && *watchdog != "1" {
			err = fmt.Errorf("def -watchdog wants 0 or 1, got %q", *watchdog)
		} else {
			err = genDefWithWatchdog(*table, *out, *nm, fs.Args(), *watchdog == "1")
		}
	case "modules":
		var l modulesLink
		base := fs.Uint("base", modulesBase, "modules base")
		fs.StringVar(&l.Kernel, "kernel", "", "kernel exe")
		fs.StringVar(&l.Map, "map", "", "kernel map")
		fs.StringVar(&l.Out, "out", "", "modules exe")
		fs.StringVar(&l.Linker, "linker", "lld-link", "lld-link")
		fs.StringVar(&l.CC, "cc", "clang", "clang")
		fs.StringVar(&l.Objcopy, "objcopy", "llvm-objcopy", "llvm-objcopy")
		fs.StringVar(&l.Nm, "nm", "llvm-nm", "llvm-nm")
		fs.Parse(args)
		l.Base, l.Objects = uint32(*base), fs.Args()
		err = l.run()
	case "clib":
		src := fs.String("src", ".", "OXOS tree")
		fs.Parse(args)
		err = checkCLibraryUse(*src)
	case "layout":
		var c layoutConfig
		tree := fs.String("tree", "", "OXOS kernel dir")
		fs.StringVar(&c.Exe, "exe", "", "oxoskrnl.exe")
		fs.StringVar(&c.Map, "map", "", "oxoskrnl.map")
		fs.StringVar(&c.Nm, "nm", "llvm-nm", "llvm-nm")
		fs.StringVar(&c.Dir, "dir", "", "object root")
		fs.Parse(args)
		c.Objects = fs.Args()
		if c.Exe == "" || c.Map == "" || *tree == "" {
			err = fmt.Errorf("layout needs -tree, -exe and -map")
		} else if err = layoutFromTree(*tree, &c); err == nil {
			var s string
			if s, err = checkLayout(&c); err == nil {
				fmt.Println(s)
			}
		}
	default:
		usage()
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, "oxosbuild:", err)
		os.Exit(1)
	}
}

func usage() {
	fmt.Fprintln(os.Stderr, "usage: oxosbuild kernel|flat|ucode|def|modules|clib [flags]  (see tools/oxosbuild/main.go)")
	os.Exit(2)
}

func cmdFlat(kernel, modules, out string, flash uint32) error {
	if kernel == "" || modules == "" || out == "" {
		return fmt.Errorf("flat needs -kernel, -modules and -out")
	}
	k, err := os.ReadFile(kernel)
	if err != nil {
		return err
	}
	m, err := os.ReadFile(modules)
	if err != nil {
		return err
	}
	f, err := flatKernel(k, m, flash)
	if err != nil {
		return err
	}
	if err := os.WriteFile(out, f, 0o644); err != nil {
		return err
	}
	fmt.Printf("%s: %d bytes\n", out, len(f))
	return nil
}
