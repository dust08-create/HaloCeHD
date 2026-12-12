package main

import (
	"os"
	"path/filepath"
)

// The stock xbe (base/defaultHaloCE.xbe) is local only: a clean clone, a temporary merge worktree and a reviewer's
// checkout do not have it. stockXBEPath finds it, in this order:
//  1. the env var H7_BASE_XBE (a path to the file; used as given, even when it does not exist, so the error names it);
//  2. <root>/base/defaultHaloCE.xbe;
//  3. for each parent A of root, A/base/defaultHaloCE.xbe, then A/HaloCeHD/base/defaultHaloCE.xbe (the project folder).
//
// When nothing exists it returns the path of 2, so the error message names the usual place.
const stockXBEName = "defaultHaloCE.xbe"

func stockXBEPath(root string) string {
	if v := os.Getenv("H7_BASE_XBE"); v != "" {
		return v
	}
	first := filepath.Join(root, "base", stockXBEName)
	if fileExists(first) {
		return first
	}
	abs, err := filepath.Abs(root)
	if err != nil {
		return first
	}
	for a := filepath.Dir(abs); ; a = filepath.Dir(a) {
		for _, c := range []string{
			filepath.Join(a, "base", stockXBEName),
			filepath.Join(a, "HaloCeHD", "base", stockXBEName),
		} {
			if fileExists(c) {
				return c
			}
		}
		if filepath.Dir(a) == a {
			break
		}
	}
	return first
}
