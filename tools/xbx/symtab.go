package main

import (
	"bufio"
	"encoding/json"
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

// mapSection is a row of a NASM map section ("Real Virtual Name"): an asm label and its virtual address.
var mapSection = regexp.MustCompile(`^\s+[0-9A-Fa-f]+\s+([0-9A-Fa-f]+)\s+(\S+)\s*$`)

// validTag is every build tag that may become a file name under builds/ or agent/syms/.
var validTag = regexp.MustCompile(`^[A-Za-z0-9_-][A-Za-z0-9._-]*$`)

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
		} else if m := mapSection.FindStringSubmatch(line); m != nil && !strings.Contains(m[2], ".") {
			// the asm labels (kernel_init, cold_boot_handler, ...) live in the section rows; a local label (name.sub) is skipped
			if a, err := strconv.ParseUint(m[1], 16, 32); err == nil {
				out = append(out, Sym{Addr: uint32(a), Name: m[2], Src: "map", Kind: "label"})
			}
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
	DetCtr  bool // the build manifest's flags.det_ctr (a --det-ctr dev build, #779); false when no manifest is found
	NoMan   bool // no manifest (builds/<tag>.json) was found: DetCtr is a guess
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
		// no builds/ folder here: the durable copies and the owner's FTP build can still answer
		bd = filepath.Join(os.TempDir(), "xbx-no-builds")
	}
	if tag == "" {
		var nerr error
		if tag, nerr = newestTag(bd); nerr != nil {
			if tag = ftpTag(); tag == "" {
				if err != nil {
					return nil, err
				}
				return nil, nerr
			}
		}
	}
	if !validTag.MatchString(tag) { // the tag is joined into builds/<tag>.nm: never a path (#634 F5)
		return nil, fmt.Errorf("build tag %q: only letters, digits, '.', '_' and '-' are allowed", tag)
	}
	t := &SymTab{Tag: tag}
	t.DetCtr, t.NoMan = detCtrManifest(symFile(bd, tag, ".json"))
	got := 0
	if err := scanFile(symFile(bd, tag, ".nm"), func(sc *bufio.Scanner) error { t.Syms = append(t.Syms, parseNM(sc)...); return sc.Err() }); err == nil {
		t.Sources = append(t.Sources, symLabel(symFile(bd, tag, ".nm"), tag, ".nm"))
		got++
	}
	if err := scanFile(symFile(bd, tag, ".map"), func(sc *bufio.Scanner) error { t.Syms = append(t.Syms, parseMap(sc)...); return sc.Err() }); err == nil {
		t.Sources = append(t.Sources, symLabel(symFile(bd, tag, ".map"), tag, ".map"))
		got++
	}
	if got == 0 {
		return nil, fmt.Errorf("no builds/%s.nm or .map in %s, and agent/ftp/default.json is not that tag", tag, bd)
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

// symsDir is the durable per-tag symbol folder (agent/syms/<tag>/): a deploy copies the build's
// .nm and .map there, so crash decode and symbol peeks work for every deployed tag even after
// builds/ is cleaned.
func symsDir(tag string) (string, error) {
	a, err := agentDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(a, "syms", tag), nil
}

// symFile is the file to read for a tag: the durable copy when it exists, else builds/<tag><ext>, else the owner's FTP
// build agent/ftp/default<ext> when its manifest names the tag (#753: the owner deploys by FTP, and h7 build never
// installed those symbols into the checkout's builds/). With none of them it names builds/<tag><ext> (the error says so).
func symFile(buildsDir, tag, ext string) string {
	if d, err := symsDir(tag); err == nil {
		p := filepath.Join(d, tag+ext)
		if _, err := os.Stat(p); err == nil {
			return p
		}
	}
	p := filepath.Join(buildsDir, tag+ext)
	// one source for the whole set: builds/<tag>.* when it has any symbol file, else the FTP build (never a mix)
	if exists(filepath.Join(buildsDir, tag+".nm")) || exists(filepath.Join(buildsDir, tag+".map")) {
		return p
	}
	if f := ftpFile(tag, ext); f != "" {
		return f
	}
	return p
}

// detCtrManifest reads flags.det_ctr of a build manifest (h7 build writes it). missing = the file could not be read or parsed.
func detCtrManifest(path string) (detCtr, missing bool) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return false, true
	}
	var m struct {
		Flags struct {
			DetCtr bool `json:"det_ctr"`
		} `json:"flags"`
	}
	if json.Unmarshal(raw, &m) != nil {
		return false, true
	}
	return m.Flags.DetCtr, false
}

// ftpMeta is the tag and commit that agent/ftp/default.json names ("" when there is none).
func ftpMeta() (tag, commit string) {
	d := ftpDir()
	if d == "" {
		return "", ""
	}
	raw, err := os.ReadFile(filepath.Join(d, "default.json"))
	if err != nil {
		return "", ""
	}
	var m struct {
		Tag    string `json:"tag"`
		Commit string `json:"commit"`
	}
	if json.Unmarshal(raw, &m) != nil {
		return "", ""
	}
	return m.Tag, m.Commit
}

// ftpDir is the owner's FTP build folder agent/ftp (default.nm, .map, .json, .xbe).
func ftpDir() string {
	a, err := agentDir()
	if err != nil {
		return ""
	}
	return filepath.Join(a, "ftp")
}

// ftpTag is the tag that agent/ftp/default.json names, "" when there is none.
func ftpTag() string {
	d := ftpDir()
	if d == "" {
		return ""
	}
	raw, err := os.ReadFile(filepath.Join(d, "default.json"))
	if err != nil {
		return ""
	}
	var m struct {
		Tag string `json:"tag"`
	}
	if json.Unmarshal(raw, &m) != nil {
		return ""
	}
	return m.Tag
}

// ftpFile is agent/ftp/default<ext> when the FTP build is the tag and the file exists, else "".
func ftpFile(tag, ext string) string {
	if tag == "" || ftpTag() != tag {
		return ""
	}
	p := filepath.Join(ftpDir(), "default"+ext)
	if exists(p) {
		return p
	}
	return ""
}

// keepSymbols copies builds/<fileTag>.nm and .map to agent/syms/<tag>/<tag>.* for the file's tag
// and the tag the image reports. It refuses when neither file exists.
func keepSymbols(bd, fileTag string, tags ...string) error {
	var have []string
	for _, ext := range []string{".nm", ".map"} {
		if _, err := os.Stat(filepath.Join(bd, fileTag+ext)); err == nil {
			have = append(have, ext)
		}
	}
	if len(have) == 0 {
		return fmt.Errorf("no builds/%s.nm or builds/%s.map in %s: a deployed build without symbols cannot be decoded after a crash (build it with the build tool, which writes them)", fileTag, fileTag, bd)
	}
	for _, tag := range append([]string{fileTag}, tags...) {
		d, err := symsDir(tag)
		if err != nil {
			return err
		}
		if err := os.MkdirAll(d, 0o755); err != nil {
			return err
		}
		for _, ext := range have {
			b, err := os.ReadFile(filepath.Join(bd, fileTag+ext))
			if err != nil {
				return err
			}
			if err := os.WriteFile(filepath.Join(d, tag+ext), b, 0o644); err != nil {
				return err
			}
		}
	}
	return nil
}

// symLabel names where a symbol file came from: the tag's own file, or the owner's FTP build.
func symLabel(path, tag, ext string) string {
	if filepath.Base(path) == "default"+ext {
		return "agent/ftp/default" + ext
	}
	return tag + ext
}
