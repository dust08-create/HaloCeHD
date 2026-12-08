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

// Symbols come from builds/<tag>.nm, builds/<tag>.map (the NASM map of the cave) and the
// RE ledger re/names.tsv. No symbol name lives in Go code.

type Sym struct {
	Addr uint32 `json:"addr"`
	Name string `json:"name"`
	Src  string `json:"src"`  // nm | map | names
	Kind string `json:"kind"` // nm type letter, or the ledger kind
}

var mapLine = regexp.MustCompile(`^([0-9A-Fa-f]{8})\s+(\S+)\s*$`)

// parseNM reads `nm` output: "003d2000 t slw_nop".
func parseNM(sc *bufio.Scanner) []Sym {
	var out []Sym
	for sc.Scan() {
		f := strings.Fields(sc.Text())
		if len(f) != 3 || len(f[1]) != 1 {
			continue
		}
		a, err := strconv.ParseUint(f[0], 16, 32)
		if err != nil {
			continue
		}
		out = append(out, Sym{Addr: uint32(a), Name: f[2], Src: "nm", Kind: f[1]})
	}
	return out
}

// parseMap reads the "Symbols" part of a NASM map: lines "0001D000  OCC_OFF".
func parseMap(sc *bufio.Scanner) []Sym {
	var out []Sym
	in := false
	for sc.Scan() {
		line := sc.Text()
		if strings.HasPrefix(line, "-- Symbols") {
			in = true
			continue
		}
		if !in {
			continue
		}
		if m := mapLine.FindStringSubmatch(line); m != nil && m[2] != "Name" {
			a, _ := strconv.ParseUint(m[1], 16, 32)
			out = append(out, Sym{Addr: uint32(a), Name: m[2], Src: "map"})
		}
	}
	return out
}

// parseNames reads re/names.tsv: columns addr, name, ..., kind.
func parseNames(sc *bufio.Scanner) ([]Sym, error) {
	rows, err := parseTSV(sc, "re/names.tsv")
	if err != nil {
		return nil, err
	}
	var out []Sym
	for _, r := range rows {
		a, err := strconv.ParseUint(strings.TrimPrefix(strings.ToLower(r["addr"]), "0x"), 16, 32)
		if err != nil || r["name"] == "" {
			continue
		}
		out = append(out, Sym{Addr: uint32(a), Name: r["name"], Src: "names", Kind: r["kind"]})
	}
	return out, nil
}

type SymTab struct {
	Tag     string
	Syms    []Sym // sorted by address, then name
	Sources []string
}

func (t *SymTab) finish() {
	sort.SliceStable(t.Syms, func(i, j int) bool {
		if t.Syms[i].Addr != t.Syms[j].Addr {
			return t.Syms[i].Addr < t.Syms[j].Addr
		}
		return t.Syms[i].Name < t.Syms[j].Name
	})
	// drop exact duplicates (same address and name from several sources keep the first)
	out := t.Syms[:0]
	for i, s := range t.Syms {
		if i > 0 && s.Addr == t.Syms[i-1].Addr && s.Name == t.Syms[i-1].Name {
			continue
		}
		out = append(out, s)
	}
	t.Syms = out
}

// Lookup finds name (exact, then case-insensitive substring) .
func (t *SymTab) Lookup(q string, exact bool) []Sym {
	var out []Sym
	for _, s := range t.Syms {
		if s.Name == q {
			out = append(out, s)
		}
	}
	if len(out) > 0 || exact {
		return out
	}
	lq := strings.ToLower(q)
	for _, s := range t.Syms {
		if strings.Contains(strings.ToLower(s.Name), lq) {
			out = append(out, s)
		}
	}
	return out
}

// Nearest finds the symbol at or below addr.
func (t *SymTab) Nearest(addr uint32) (Sym, uint32, bool) {
	i := sort.Search(len(t.Syms), func(i int) bool { return t.Syms[i].Addr > addr })
	if i == 0 {
		return Sym{}, 0, false
	}
	s := t.Syms[i-1]
	// among several names at the same address, prefer a build symbol over the ledger
	for j := i - 1; j >= 0 && t.Syms[j].Addr == s.Addr; j-- {
		if t.Syms[j].Src == "nm" {
			s = t.Syms[j]
			break
		}
	}
	return s, addr - s.Addr, true
}

func newestTag(dir string) (string, error) {
	ents, err := os.ReadDir(dir)
	if err != nil {
		return "", err
	}
	var best string
	var bestT int64
	for _, e := range ents {
		if !strings.HasSuffix(e.Name(), ".nm") {
			continue
		}
		if info, err := e.Info(); err == nil && info.ModTime().UnixNano() >= bestT {
			best, bestT = strings.TrimSuffix(e.Name(), ".nm"), info.ModTime().UnixNano()
		}
	}
	if best == "" {
		return "", fmt.Errorf("no *.nm file in %s", dir)
	}
	return best, nil
}

func scanFile(path string, f func(*bufio.Scanner) error) error {
	fh, err := os.Open(path)
	if err != nil {
		return err
	}
	defer fh.Close()
	sc := bufio.NewScanner(fh)
	sc.Buffer(make([]byte, 1<<20), 16<<20)
	return f(sc)
}

// loadSymTab loads builds/<tag>.nm and .map plus re/names.tsv. A missing .map or names.tsv is
// skipped (and reported in Sources); a missing .nm and .map both is an error.
func loadSymTab(tag string) (*SymTab, error) {
	bd, err := buildsDir()
	if err != nil {
		return nil, err
	}
	if tag == "" {
		if tag, err = newestTag(bd); err != nil {
			return nil, err
		}
	}
	t := &SymTab{Tag: tag}
	got := 0
	if err := scanFile(filepath.Join(bd, tag+".nm"), func(sc *bufio.Scanner) error { t.Syms = append(t.Syms, parseNM(sc)...); return sc.Err() }); err == nil {
		t.Sources = append(t.Sources, tag+".nm")
		got++
	}
	if err := scanFile(filepath.Join(bd, tag+".map"), func(sc *bufio.Scanner) error { t.Syms = append(t.Syms, parseMap(sc)...); return sc.Err() }); err == nil {
		t.Sources = append(t.Sources, tag+".map")
		got++
	}
	if got == 0 {
		return nil, fmt.Errorf("no builds/%s.nm or .map in %s", tag, bd)
	}
	if p, err := repoFile(filepath.Join("re", "names.tsv")); err == nil {
		err := scanFile(p, func(sc *bufio.Scanner) error {
			s, err := parseNames(sc)
			t.Syms = append(t.Syms, s...)
			return err
		})
		if err != nil {
			return nil, err
		}
		t.Sources = append(t.Sources, "re/names.tsv")
	}
	t.finish()
	return t, nil
}
