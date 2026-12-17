// Builds and runs the host tests that need no C library (tests/unit/hddfs_split_sim.cpp, disk_write_sim.cpp, hand_over_record_sim.cpp, and
// hddfs_crash_sim.cpp: the kernel's own FATX files against power cuts, a 32-bit program), on Windows with LLVM.
// Run from the repository root:  go run ./tools/hosttest        (LLVM from -llvm, default C:/Program Files/LLVM/bin; output in -out, default a temp folder;
// -only NAME runs one test)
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
	only := flag.String("only", "", "run only this test (default: all)")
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
	for _, name := range []string{"hddfs_split_sim", "disk_write_sim", "hand_over_record_sim", "disk_udma_sim", "hang_pack_sim", "disk_time_stats_sim", "priority_floor_sim", "system_time_sim", "hddfs_lock_sim", "cache_db_sim"} {
		if *only != "" && *only != name {
			continue
		}
		exe := filepath.Join(*out, name+".exe")
		if name == "hddfs_split_sim" || name == "disk_write_sim" {
			// 32-bit: they include the kernel's read_plan.h, which uses the kernel's own types (pointers are 32 bits there)
			sim32(root, *llvm, *out, name, exe)
			run(root, exe)
			continue
		}
		run(root, *llvm+"/clang++.exe", "-std=c++17", "-O1", "-ffreestanding", "-fno-exceptions", "-fno-rtti", "-nostdlib", "--target=x86_64-pc-windows-msvc",
			"-Ikernel/src", "tests/unit/"+name+".cpp", "-o", exe, "-fuse-ld=lld", "-Wl,-entry:Start", "-Wl,-subsystem:console", lib)
		run(root, exe)
	}
	if *only == "" || *only == "hddfs_crash_sim" {
		crashSim(root, *llvm, *out)
	}
}

// crashSim builds tests/unit/hddfs_crash_sim.cpp with the kernel's FATX sources (volume.cpp, volume_fatx.cpp, directory_fatx.cpp, open_files.cpp, dispatch.cpp)
// as a 32-bit Windows console program (the kernel's structures are 32-bit) and runs it.
func crashSim(root, llvm, out string) {
	def := filepath.Join(out, "kernel32_32.def")
	os.WriteFile(def, []byte("LIBRARY kernel32.dll\nEXPORTS\nGetStdHandle@4\nWriteFile@20\nExitProcess@4\nGetTickCount@0\nSleep@4\nCreateThread@24\nAddVectoredExceptionHandler@8\n"), 0o644)
	lib := filepath.Join(out, "kernel32_32.lib")
	run(root, llvm+"/llvm-dlltool.exe", "-m", "i386", "-k", "-d", def, "-l", lib)
	exe := filepath.Join(out, "hddfs_crash_sim.exe")
	fs := "kernel/src/filesystems/hddfs/"
	run(root, llvm+"/clang++.exe", "--target=i686-pc-windows-msvc", "-std=gnu++23", "-O1", "-ffreestanding", "-fno-exceptions", "-fno-rtti", "-fno-builtin",
		"-mno-sse", "-mno-mmx", "-nostdlib", "-DXK_BOOT_SELFTEST=0", "-DXK_DEBUG_SERIAL=0", "-DOXOS_KERNEL", "-DH720_FLUSH=1",
		"-Itests/unit/hostshim", "-Ikernel/src", "-Ishared", "-Isdk/include", "-Isdk/src",
		"tests/unit/hddfs_crash_sim.cpp", fs+"volume.cpp", fs+"volume_fatx.cpp", fs+"directory_fatx.cpp", fs+"open_files.cpp", fs+"dispatch.cpp",
		"-o", exe, "-fuse-ld=lld", "-Wl,-entry:Start", "-Wl,-subsystem:console", "-Wl,-stack:4194304", "-Wl,-dynamicbase:no", "-Wl,-fixed", "-Wl,-map:"+filepath.Join(out, "hddfs_crash_sim.map"), lib)
	run(root, exe)
}

// sim32 builds tests/unit/NAME.cpp as a 32-bit freestanding Windows console program (kernel32 only), for the sims that include kernel headers.
func sim32(root, llvm, out, name, exe string) {
	def := filepath.Join(out, "kernel32_s32.def")
	os.WriteFile(def, []byte("LIBRARY kernel32.dll\nEXPORTS\nGetStdHandle@4\nWriteFile@20\nExitProcess@4\n"), 0o644)
	lib := filepath.Join(out, "kernel32_s32.lib")
	run(root, llvm+"/llvm-dlltool.exe", "-m", "i386", "-k", "-d", def, "-l", lib)
	run(root, llvm+"/clang++.exe", "--target=i686-pc-windows-msvc", "-std=gnu++23", "-O1", "-ffreestanding", "-fno-exceptions", "-fno-rtti", "-fno-builtin",
		"-mno-sse", "-mno-mmx", "-nostdlib", "-Ikernel/src", "tests/unit/"+name+".cpp", "-o", exe, "-fuse-ld=lld", "-Wl,-entry:Start", "-Wl,-subsystem:console", lib)
}
