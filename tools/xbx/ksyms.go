package main

import (
	"bufio"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"
)

// #825 (S4b): symbols of our kernel (the one the game runs on: OXOS fork). `h7 kernel FILE --map MAP` stores its lld-link map as
// %LOCALAPPDATA%\h7\kernel\<sha256>.map; this file reads it back. The kernel's addresses (0x80010000 and up) are never in builds/<tag>.nm.

// kernelImageBase is the lowest address of the kernel image (its preferred load address); an address at or above it is the kernel's.
const kernelImageBase = 0x80010000

var (
	// "Start Length Name Class" rows: " 0001:00000000 00028650H .text CODE"
	kmapSecRe = regexp.MustCompile(`^\s*([0-9A-Fa-f]{4}):[0-9A-Fa-f]{8}\s+[0-9A-Fa-f]+H\s+\S+\s+(CODE|DATA)\s*$`)
	// a Publics row: "0001:000001c8  name  0000000080010548  obj"
	kmapPubRe = regexp.MustCompile(`^\s*([0-9A-Fa-f]{4}):[0-9A-Fa-f]{8}\s+(\S+)\s+([0-9A-Fa-f]{8,16})(?:\s|$)`)
)

// parseKernelMap reads the symbols of an lld-link map (Publics by Value): the address is the Rva+Base column, the kind is code or data by the class of the section.
func parseKernelMap(sc *bufio.Scanner) []Sym {
	class := map[string]string{}
	var out []Sym
	for sc.Scan() {
		line := sc.Text()
		if m := kmapSecRe.FindStringSubmatch(line); m != nil {
			if _, seen := class[strings.ToLower(m[1])]; !seen {
				class[strings.ToLower(m[1])] = strings.ToLower(m[2])
			}
			continue
		}
		m := kmapPubRe.FindStringSubmatch(line)
		if m == nil {
			continue
		}
		a, err := strconv.ParseUint(m[3], 16, 64)
		if err != nil || a < kernelImageBase || a > 0xFFFFFFFF {
			continue
		}
		out = append(out, Sym{Addr: uint32(a), Name: m[2], Src: "kernel", Kind: class[strings.ToLower(m[1])]})
	}
	return out
}

// firstTab is the first table that exists (the build's, else the kernel's).
func firstTab(a, b *SymTab) *SymTab {
	if a != nil {
		return a
	}
	return b
}

// kernelStoreDir is h7's local store of kernels and their maps (the same folder as tools/h7/kernel.go).
func kernelStoreDir() string {
	l := os.Getenv("LOCALAPPDATA")
	if l == "" {
		c, err := os.UserCacheDir()
		if err != nil {
			return ""
		}
		l = c
	}
	return filepath.Join(l, "h7", "kernel")
}

// pinnedKernelSHA is the sha256 row of src/recipe/kernel.tsv of the checkout ("" when there is none).
func pinnedKernelSHA() string {
	p, err := repoFile(filepath.Join("src", "recipe", "kernel.tsv"))
	if err != nil {
		return ""
	}
	raw, err := os.ReadFile(p)
	if err != nil {
		return ""
	}
	for _, l := range strings.Split(string(raw), "\n") {
		f := strings.Split(strings.TrimRight(l, "\r"), "\t")
		if len(f) == 2 && f[0] == "sha256" && len(f[1]) == 64 {
			return strings.ToLower(f[1])
		}
	}
	return ""
}

// kernelMapFor picks the stored map of the running kernel: the store entry whose SHA-256 starts with the first four bytes ks_idw names (when given),
// else the pin's. why says which and what happened.
func kernelMapFor(dir, pin string, idw uint32, hasIdw bool) (path, sha, why string, err error) {
	if dir == "" {
		return "", "", "", fmt.Errorf("no h7 kernel store folder (LOCALAPPDATA is not set)")
	}
	note := "no ks_idw given (xbx peek ks_idw, then --idw 0x...): "
	if hasIdw {
		pre := fmt.Sprintf("%08x", idw)
		ents, _ := os.ReadDir(dir)
		var names []string
		for _, e := range ents {
			n := e.Name()
			if strings.HasSuffix(n, ".map") && len(n) == 64+4 && strings.HasPrefix(n, pre) {
				names = append(names, n)
			}
		}
		sort.Strings(names)
		if len(names) == 1 {
			n := names[0]
			return filepath.Join(dir, n), strings.TrimSuffix(n, ".map"), fmt.Sprintf("the store entry matching ks_idw 0x%s", pre), nil
		}
		if len(names) > 1 {
			return "", "", "", fmt.Errorf("ks_idw 0x%s matches %d maps in %s (%s): remove the wrong ones", pre, len(names), dir, strings.Join(names, ", "))
		}
		return "", "", "", fmt.Errorf("the map for ks_idw 0x%s is not stored in %s: run `h7 kernel FILE --map MAP` with that kernel (the pin is not used when --idw names another kernel)", pre, dir)
	}
	if pin == "" {
		return "", "", "", fmt.Errorf("%sand no kernel is pinned (src/recipe/kernel.tsv not found from here)", note)
	}
	p := filepath.Join(dir, pin+".map")
	if !exists(p) {
		return "", "", "", fmt.Errorf("%sand the pinned kernel (sha256 %s) has no map in %s: run `h7 kernel FILE --map MAP` once with the kernel file and its linker map (local only)", note, pin[:8], dir)
	}
	return p, pin, note + "using the pinned kernel", nil
}

// loadKernelSyms loads the symbols of the running kernel; the line it returns says which kernel and why.
func loadKernelSyms(idw uint32, hasIdw bool) (*SymTab, string, error) {
	p, sha, why, err := kernelMapFor(kernelStoreDir(), pinnedKernelSHA(), idw, hasIdw)
	if err != nil {
		return nil, "", err
	}
	t := &SymTab{Tag: "kernel"}
	err = scanFile(p, func(sc *bufio.Scanner) error { t.Syms = append(t.Syms, parseKernelMap(sc)...); return sc.Err() })
	if err != nil {
		return nil, "", err
	}
	if len(t.Syms) == 0 {
		return nil, "", fmt.Errorf("%s has no symbols (Publics by Value)", p)
	}
	t.Sources = []string{"kernel " + sha[:8] + ".map"}
	t.finish()
	return t, fmt.Sprintf("kernel sha256 %s, %s", sha[:8], why), nil
}
