package main

import (
	"os"
	"path/filepath"
	"strings"
)

// The stock xbe (base/<stock_name of src/recipe/image.tsv>) is local only: a clean clone, a temporary merge worktree and a
// reviewer's checkout do not have it. stockXBEPath finds it, in this order:
//  1. the env var H7_BASE_XBE (a path to the file; used as given, even when it does not exist, so the error names it);
//  2. <root>/base/<name>;
//  3. for each parent A of root, A/base/<name>, then A/<main checkout>/base/<name> (the project folder).
//
// When nothing exists it returns the path of 2, so the error message names the usual place.

// stockXBEName is the stock xbe's file name: the stock_name row of the recipe of root ("" when it has none).
func stockXBEName(root string) string {
	b, _ := os.ReadFile(filepath.Join(root, "src", "recipe", "image.tsv"))
	for _, l := range strings.Split(string(b), "\n") {
		if v, ok := strings.CutPrefix(l, "stock_name\t"); ok {
			return strings.TrimSpace(v)
		}
	}
	return ""
}

func stockXBEPath(root string) string {
	if v := os.Getenv("H7_BASE_XBE"); v != "" {
		return v
	}
	name := stockXBEName(root)
	first := filepath.Join(root, "base", name)
	if fileExists(first) {
		return first
	}
	abs, err := filepath.Abs(root)
	if err != nil {
		return first
	}
	for a := filepath.Dir(abs); ; a = filepath.Dir(a) {
		for _, c := range []string{
			filepath.Join(a, "base", name),
			filepath.Join(a, "HaloCeHD", "base", name),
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
