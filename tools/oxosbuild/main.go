// oxosbuild builds the OXOS kernel file with Go (#829, part of #820). Go, stdlib only; the compiler and linker are LLVM's.
//
//	oxosbuild flat -kernel oxoskrnl.exe -modules kernel_modules.exe -out oxoskrnl.flat.exe   pack the two PE files as the flat kernel
//	oxosbuild info FILE                                                                       print the PE and modules-header fields of a kernel file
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
	switch os.Args[1] {
	case "flat":
		fs := flag.NewFlagSet("flat", flag.ExitOnError)
		kernel := fs.String("kernel", "", "oxoskrnl.exe (stripped link)")
		modules := fs.String("modules", "", "kernel_modules.exe (stripped link)")
		out := fs.String("out", "", "flat kernel file to write")
		flash := fs.Uint("flash", defaultFlashCopy, "DOS header word 0x30: flash address of the .data copy")
		fs.Parse(os.Args[2:])
		err = cmdFlat(*kernel, *modules, *out, uint32(*flash))
	default:
		usage()
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, "oxosbuild:", err)
		os.Exit(1)
	}
}

func usage() {
	fmt.Fprintln(os.Stderr, "usage: oxosbuild flat -kernel FILE -modules FILE -out FILE")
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
