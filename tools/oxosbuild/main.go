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
	switch os.Args[1] {
	case "flat":
		fs := flag.NewFlagSet("flat", flag.ExitOnError)
		kernel := fs.String("kernel", "", "oxoskrnl.exe (stripped link)")
		modules := fs.String("modules", "", "kernel_modules.exe (stripped link)")
		out := fs.String("out", "", "flat kernel file to write")
		flash := fs.Uint("flash", defaultFlashCopy, "DOS header word 0x30: flash address of the .data copy")
		fs.Parse(args)
		err = cmdFlat(*kernel, *modules, *out, uint32(*flash))
	case "kernel":
		fs := flag.NewFlagSet("kernel", flag.ExitOnError)
		var c kernelConfig
		fs.StringVar(&c.Src, "src", "", "OXOS source tree (kernel/, shared/, sdk/, third_party/)")
		fs.StringVar(&c.Out, "out", "", "build folder")
		fs.StringVar(&c.Version, "version", "", "VERSION=X.Y.Z as for make release (empty: DEV)")
		fs.StringVar(&c.LLVM, "llvm", "", "folder of the LLVM tools (default: the PATH)")
		fs.StringVar(&c.Probe1, "probe1", "0", "H720_PROBE1 (0 or 1)")
		fs.StringVar(&c.Level2, "level2", "0", "H720_START_LEVEL2 (0 or 1)")
		fs.StringVar(&c.Watchdog, "watchdog", "0", "H720_WATCHDOG (0 or 1; 0 omits watchdog/crash ordinals 448..451 for release)")
		fs.StringVar(&c.Stamp, "stamp", "", "XK_BUILD_DATE and XK_BUILD_TIME, \"Dec 13 2026 12:00:00\" (default: the fixed pair in core/system_time.h)")
		fs.IntVar(&c.Jobs, "j", 8, "parallel compiles")
		fs.Parse(args)
		if c.Src == "" || c.Out == "" {
			err = fmt.Errorf("kernel needs -src and -out")
		} else {
			err = buildKernel(c)
		}
	case "ucode":
		fs := flag.NewFlagSet("ucode", flag.ExitOnError)
		out := fs.String("out", "", "ucode.inc to write")
		fs.Parse(args)
		err = mkUcode(*out, fs.Args())
	case "def":
		fs := flag.NewFlagSet("def", flag.ExitOnError)
		table := fs.String("table", "exports.txt", "export table")
		out := fs.String("out", "", ".def file to write")
		nm := fs.String("nm", "", "llvm-nm, needed for rows naming a kernel function")
		watchdog := fs.String("watchdog", "0", "include watchdog-only ordinals 448..451 (0 or 1)")
		fs.Parse(args)
		if *watchdog != "0" && *watchdog != "1" {
			err = fmt.Errorf("def -watchdog wants 0 or 1, got %q", *watchdog)
		} else {
			err = genDefWithWatchdog(*table, *out, *nm, fs.Args(), *watchdog == "1")
		}
	case "modules":
		fs := flag.NewFlagSet("modules", flag.ExitOnError)
		var l modulesLink
		base := fs.Uint("base", modulesBase, "link address of the modules image")
		fs.StringVar(&l.Kernel, "kernel", "", "the kernel's stripped link")
		fs.StringVar(&l.Map, "map", "", "the kernel's map")
		fs.StringVar(&l.Out, "out", "", "kernel_modules.exe to write")
		fs.StringVar(&l.Linker, "linker", "lld-link", "lld-link")
		fs.StringVar(&l.CC, "cc", "clang", "clang")
		fs.StringVar(&l.Objcopy, "objcopy", "llvm-objcopy", "llvm-objcopy")
		fs.StringVar(&l.Nm, "nm", "llvm-nm", "llvm-nm")
		fs.Parse(args)
		l.Base, l.Objects = uint32(*base), fs.Args()
		err = l.run()
	case "clib":
		fs := flag.NewFlagSet("clib", flag.ExitOnError)
		src := fs.String("src", ".", "OXOS source tree")
		fs.Parse(args)
		err = checkCLibraryUse(*src)
	case "layout":
		fs := flag.NewFlagSet("layout", flag.ExitOnError)
		var c layoutConfig
		tree := fs.String("tree", "", "OXOS kernel folder (kernel/): reads BOOT_OBJS, BOOT_ENTRIES and KI_DATA_COPY_SIZE from it")
		fs.StringVar(&c.Exe, "exe", "", "oxoskrnl.exe")
		fs.StringVar(&c.Map, "map", "", "oxoskrnl.map")
		fs.StringVar(&c.Nm, "nm", "llvm-nm", "llvm-nm")
		fs.StringVar(&c.Dir, "dir", "", "folder the OBJECT paths are relative to")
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
