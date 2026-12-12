// Builds and runs the host tests that need no C library (tests/unit/hddfs_split_sim.cpp, disk_write_sim.cpp, hand_over_record_sim.cpp), on Windows with LLVM.
// Run from the repository root:  go run ./tools/hosttest        (LLVM from -llvm, default C:/Program Files/LLVM/bin; output in -out, default a temp folder)
package main

import (
	"flag"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
)

func run(dir, name string, args ...string) {
	cmd := exec.Command(name, args...)
	cmd.Dir = dir
	cmd.Stdout, cmd.Stderr = os.Stdout, os.Stderr
	if err := cmd.Run(); err != nil {
		fmt.Fprintf(os.Stderr, "FAIL: %s: %v\n", name, err)
		os.Exit(1)
	}
}

func main() {
	llvm := flag.String("llvm", "C:/Program Files/LLVM/bin", "LLVM bin folder")
	out := flag.String("out", "", "build folder (default: a new temp folder)")
	flag.Parse()
	if *out == "" {
		d, err := os.MkdirTemp("", "hosttest")
		if err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
		*out = d
	}
	root, _ := os.Getwd()
	def := filepath.Join(*out, "kernel32.def")
	os.WriteFile(def, []byte("LIBRARY kernel32.dll\nEXPORTS\nGetStdHandle\nWriteFile\nExitProcess\n"), 0o644)
	lib := filepath.Join(*out, "kernel32.lib")
	run(root, *llvm+"/llvm-dlltool.exe", "-m", "i386:x86-64", "-d", def, "-l", lib)
	for _, name := range []string{"hddfs_split_sim", "disk_write_sim", "hand_over_record_sim"} {
		exe := filepath.Join(*out, name+".exe")
		run(root, *llvm+"/clang++.exe", "-std=c++17", "-O1", "-ffreestanding", "-fno-exceptions", "-fno-rtti", "-nostdlib", "--target=x86_64-pc-windows-msvc",
			"-Ikernel/src", "tests/unit/"+name+".cpp", "-o", exe, "-fuse-ld=lld", "-Wl,-entry:Start", "-Wl,-subsystem:console", lib)
		run(root, exe)
	}
}
