package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"hash"
	"os"
	"slices"
	"strconv"
	"strings"
)

// The build recipe as data (#741, design section 2): src/recipe/*.tsv. This file parses and validates them; info.go
// derives the `h720-build --info` answer from them. A tsv has one header line "# col<TAB>col..." that names the
// columns (checked against the columns the code reads), "#" lines and blank lines are comments, "-" is an empty field.

// tsv is one parsed table.
type tsv struct {
	file string
	cols []string
	rows [][]string
}

func parseTSV(file, text string, want []string) (*tsv, error) {
	t := &tsv{file: file}
	lines := strings.Split(normNL(text), "\n")
	if !strings.HasPrefix(lines[0], "#") {
		return nil, ef("%s: line 1 must be the column header starting with #", file)
	}
	t.cols = strings.Split(strings.Trim(lines[0], "# "), "\t")
	if !slices.Equal(t.cols, want) {
		return nil, ef("%s: header columns %v, expected %v", file, t.cols, want)
	}
	for i, l := range lines[1:] {
		if l == "" || strings.HasPrefix(l, "#") {
			continue
		}
		f := strings.Split(l, "\t")
		if len(f) != len(t.cols) {
			return nil, ef("%s:%d: %d fields, the header has %d", file, i+2, len(f), len(t.cols))
		}
		for j := range f {
			if f[j] == "" || f[j] != strings.TrimSpace(f[j]) {
				return nil, ef("%s:%d: field %s is empty or padded (use - for empty)", file, i+2, t.cols[j])
			}
		}
		t.rows = append(t.rows, f)
	}
	return t, nil
}

// field helpers: errors are collected on the table so a loader reads straight through.
type rowErr struct {
	file string
	err  error
}

func (r *rowErr) num(s string) int64 {
	v, err := strconv.ParseInt(s, 0, 64)
	if err != nil && r.err == nil {
		r.err = ef("%s: %q is not a number", r.file, s)
	}
	return v
}

func list(s string) []string {
	if s == "-" {
		return nil
	}
	return strings.Split(s, ",")
}

// Flavour is a row of flavours.tsv.
type Flavour struct {
	Name, Switch, Implies string
	CDefines, ASMDefines  []string
	OccWhen               string
	OccPrio               int64
	OccOff                int64
	CaveO2, CaveO3        int64
	TagSuffix             string
}

// Variant is a row of variants.tsv.
type Variant struct {
	Name, Switch, CDefine, ASMDefine, TagMarker string
	Requires, Refuses                           []string
	Env                                         string
	Values                                      []string
	Replaces                                    string
}

// Source is a row of sources.tsv.
type Source struct {
	Path, Role string
	IntOnly    bool
}

// Image is image.tsv.
type Image struct {
	StockSHA                                                                      string
	Org, HookVA                                                                   int64
	HookOrig, SavesOrig, SavesNew                                                 []byte
	InitFlagsOff, InitFlagsClear, TextVA, TextRaw, OccMax, D3DVA, D3DRaw, D3DSize int64
	SavesVA                                                                       int64 // #778: the stock call skipped when the flavour defines SavesDefine
	SavesDefine                                                                   string
	Patches                                                                       []BytePatch // #833: image.tsv `patch` rows, applied to the stock image at build time in every flavour
}

// BytePatch is one build-time patch of the stock image: Stock at VA becomes New, or a dword to Sym (rel32/d32: Sym-(VA+4); abs32: Sym).
type BytePatch struct {
	VA         int64
	Stock, New []byte
	Sym        string
	Abs        bool
}

func le32(v uint32) []byte { return []byte{byte(v), byte(v >> 8), byte(v >> 16), byte(v >> 24)} }

var ef = fmt.Errorf

// parsePatch reads an image.tsv patch (va:stock:new), rel32 (va:orig_target:cave_symbol), d32 or abs32
// (va:orig_dword:cave_symbol) row. d32 verifies the literal stock dword (not a rel32 offset) and writes
// sym-(va+4); abs32 verifies it and writes sym. orig_dword is a number as written (0x... for hex).
func parsePatch(s, kind string) (p BytePatch, err error) {
	f := strings.Split(s, ":")
	if len(f) != 3 || kind != "patch" && f[2] == "" {
		return p, ef("image.tsv: %q is not 3 colon-separated fields", s)
	}
	if p.VA, err = strconv.ParseInt(f[0], 0, 64); err != nil {
		return p, ef("image.tsv: %q: bad address", s)
	}
	if kind != "patch" {
		orig, e := strconv.ParseInt(f[1], 0, 64)
		if e != nil || kind != "rel32" && (orig < 0 || orig > 0xffffffff) {
			return p, ef("image.tsv: %s %q: bad orig dword", kind, s)
		}
		if kind == "rel32" {
			orig -= p.VA + 4
		}
		return BytePatch{p.VA, le32(uint32(orig)), nil, f[2], kind == "abs32"}, nil
	}
	for i, dst := range []*[]byte{&p.Stock, &p.New} {
		b, e := hex.DecodeString(strings.ReplaceAll(f[i+1], ",", ""))
		if e != nil {
			return p, ef("image.tsv: patch %q: not comma-separated hex bytes", s)
		}
		*dst = b
	}
	if len(p.Stock) != len(p.New) || len(p.Stock) == 0 {
		return p, ef("image.tsv: patch %q: stock and new bytes differ in length", s)
	}
	return p, nil
}

// applyBytePatches applies every patch to a copy of x in file order and copies it back only if all succeed, so a
// mismatch, duplicate VA, out-of-section VA, BSS-tail VA, header/.cave/kernel-thunk VA or missing symbol is refused
// with x unchanged. In-order application lets a d32/abs32 row verify the zero placeholder an earlier paired patch row
// wrote. Patch VAs resolve through the file-backed portion of stock XBE sections reported by xbeSections(x)
// (excluding header bytes, .cave, H7BOOT, H7KRNL, and the stock kernel thunk table at xbeOrigThunkVA).
func applyBytePatches(x []byte, im *Image, m ...nasmMap) error {
	if len(im.Patches) == 0 {
		return nil
	}
	base, _, secs, err := xbeSections(x)
	if err != nil {
		return err
	}
	if len(secs) == 0 {
		return ef("image.tsv: xbe has no sections")
	}
	hdrSize, err := u32At(x, 0x108)
	if err != nil {
		return err
	}
	hdrEnd := base + int64(hdrSize)
	thunkLo := int64(xbeOrigThunkVA)
	thunkHi := thunkLo + int64(xbeOrigThunkCnt+1)*4

	resolve := func(va int64, n int) (int, error) {
		end := va + int64(n)
		if va < hdrEnd {
			return -1, ef("image.tsv: patch at 0x%x overlaps XBE header (end 0x%x)", va, hdrEnd)
		}
		if va < thunkHi && end > thunkLo {
			return -1, ef("image.tsv: patch at 0x%x overlaps stock kernel thunk table (0x%x..0x%x)", va, thunkLo, thunkHi)
		}
		for _, s := range secs {
			name := string(s.name)
			if name == ".cave" || name == "H7BOOT" || name == "H7KRNL" {
				sVA, sVS := int64(s.words[1]), int64(s.words[2])
				if va < sVA+sVS && end > sVA {
					return -1, ef("image.tsv: patch at 0x%x is inside added section %s", va, name)
				}
				continue
			}
			sVA, sVS, sRaw, sRS := int64(s.words[1]), int64(s.words[2]), int64(s.words[3]), int64(s.words[4])
			if va >= sVA && va < sVA+sVS {
				backed := min(sVS, sRS)
				if end > sVA+backed {
					return -1, ef("image.tsv: patch at 0x%x..0x%x is outside file-backed bytes of section %s (0x%x..0x%x)", va, end, name, sVA, sVA+backed)
				}
				at := int(sRaw + va - sVA)
				if at < 0 || at+n > len(x) {
					return -1, ef("image.tsv: patch at 0x%x overflows image file (%d bytes)", va, len(x))
				}
				return at, nil
			}
		}
		return -1, ef("image.tsv: patch at 0x%x is not in any stock section", va)
	}

	y, seen := slices.Clone(x), map[int64]bool{}
	for _, p := range im.Patches {
		if seen[p.VA] {
			return ef("image.tsv: patch at 0x%x duplicated", p.VA)
		}
		at, err := resolve(p.VA, len(p.Stock))
		if err != nil {
			return err
		}
		if !bytes.Equal(y[at:at+len(p.Stock)], p.Stock) {
			return ef("image.tsv: patch at 0x%x stock bytes != % x", p.VA, p.Stock)
		}
		seen[p.VA] = true
		new := p.New
		if p.Sym != "" {
			if len(m) == 0 {
				return ef("image.tsv: patch %s: missing map", p.Sym)
			}
			sym, ok := m[0].sym(p.Sym)
			if !ok {
				return ef("image.tsv: patch at 0x%x: symbol %q not in map", p.VA, p.Sym)
			}
			if !p.Abs {
				sym -= p.VA + 4
			}
			new = le32(uint32(sym))
		}
		copy(y[at:], new)
	}
	copy(x, y)
	return nil
}

// CFlags is cflags.tsv, in file order.
type CFlag struct {
	Flag             string
	OptSlot, GCCOnly bool
}

// Recipe is the whole of src/recipe.
type Recipe struct {
	Flavours                                 []Flavour
	Variants                                 []Variant
	Sources                                  []Source
	Image                                    Image
	CFlags                                   []CFlag
	ClangExtra, LayerDrop, Strict, OptLevels []string
	IntOnlyFlag                              string
	DevRegionBytes                           int64
	// SHA is the sha256 of the files LoadRecipe read (name and bytes, in load order): the build cache key.
	SHA  string
	hash hash.Hash
}

func (r *Recipe) readTSV(dir, name string, want []string) (*tsv, error) {
	b, err := os.ReadFile(fp(dir, name))
	if err != nil {
		return nil, err
	}
	xfp(r.hash, "%s\n%s", name, b)
	return parseTSV(name, string(b), want)
}

// LoadRecipe reads and validates the six files of dir.
func LoadRecipe(dir string) (*Recipe, error) {
	r := &Recipe{hash: sha256.New()}
	t, err := r.readTSV(dir, "flavours.tsv", []string{"flavour", "switch", "implies", "c_defines", "asm_defines", "occ_when", "occ_prio", "occ_off", "cave_o2", "cave_o3", "tag_suffix"})
	if err != nil {
		return nil, err
	}
	re := &rowErr{file: t.file}
	for _, f := range t.rows {
		r.Flavours = append(r.Flavours, Flavour{f[0], f[1], f[2], list(f[3]), list(f[4]), f[5],
			re.num(f[6]), re.num(f[7]), re.num(f[8]), re.num(f[9]), f[10]})
	}
	if re.err != nil {
		return nil, re.err
	}
	if err := r.checkFlavours(); err != nil {
		return nil, err
	}

	if t, err = r.readTSV(dir, "variants.tsv", []string{"name", "switch", "c_define", "asm_define", "tag_marker", "requires", "refuses", "env", "values", "replaces"}); err != nil {
		return nil, err
	}
	for _, f := range t.rows {
		r.Variants = append(r.Variants, Variant{f[0], f[1], f[2], f[3], f[4], list(f[5]), list(f[6]), f[7], list(f[8]), f[9]})
	}
	if err := r.checkVariants(); err != nil {
		return nil, err
	}

	if t, err = r.readTSV(dir, "sources.tsv", []string{"path", "role", "int_only"}); err != nil {
		return nil, err
	}
	for i, f := range t.rows {
		if !strings.Contains(" feature hal occ ", " "+f[1]+" ") || f[2] != "0" && f[2] != "1" {
			return nil, ef("sources.tsv row %d: role %q or int_only %q is wrong", i+1, f[1], f[2])
		}
		r.Sources = append(r.Sources, Source{f[0], f[1], f[2] == "1"})
	}
	if len(r.layerSources()) == 0 {
		return nil, ef("sources.tsv: no layer source")
	}

	if t, err = r.readTSV(dir, "image.tsv", []string{"key", "value"}); err != nil {
		return nil, err
	}
	if err := r.loadImage(t); err != nil {
		return nil, err
	}

	if t, err = r.readTSV(dir, "cflags.tsv", []string{"set", "flag"}); err != nil {
		return nil, err
	}
	slots := 0
	lists := map[string]*[]string{"clang-extra": &r.ClangExtra, "layer-drop": &r.LayerDrop, "strict": &r.Strict, "opt-level": &r.OptLevels}
	for _, f := range t.rows {
		k, v := f[0], f[1]
		if strings.Contains(" cflag cflag-gcc-only cflag-opt ", " "+k+" ") {
			if k == "cflag-opt" {
				slots++
			}
			r.CFlags = append(r.CFlags, CFlag{v, k == "cflag-opt", k == "cflag-gcc-only"})
		} else if k == "int-only-flag" {
			r.IntOnlyFlag = v
		} else if dst := lists[k]; dst != nil {
			*dst = append(*dst, v)
		} else {
			return nil, ef("cflags.tsv: unknown set %q", k)
		}
	}
	if slots != 1 || r.IntOnlyFlag == "" || len(r.OptLevels) == 0 || len(r.Strict) == 0 {
		return nil, ef("cflags.tsv: needs one cflag-opt, int-only-flag, strict and opt-level rows")
	}

	if t, err = r.readTSV(dir, "memory.tsv", []string{"key", "value"}); err != nil {
		return nil, err
	}
	re = &rowErr{file: t.file}
	for _, f := range t.rows {
		if f[0] != "dev_region_bytes" {
			return nil, ef("memory.tsv: unknown key %q", f[0])
		}
		r.DevRegionBytes = re.num(f[1])
	}
	if re.err != nil {
		return nil, re.err
	}
	if r.DevRegionBytes <= 0 {
		return nil, ef("memory.tsv: dev_region_bytes is missing")
	}
	r.SHA = hex.EncodeToString(r.hash.Sum(nil))
	return r, nil
}

// The switch and environment names below are closed sets (S2 review, #734): a name outside them would be read as
// "never on", so a typo in a tsv would silently build the wrong thing. Adding one is a code change.

func (r *Recipe) checkFlavours() error {
	seen := map[string]bool{}
	for _, f := range r.Flavours {
		if !strings.Contains(" - --playtest --dev ", " "+f.Switch+" ") {
			return ef("flavours.tsv: %s: switch %q is not one of -, --playtest, --dev", f.Name, f.Switch)
		}
		if seen[f.Name] {
			return ef("flavours.tsv: flavour %s twice", f.Name)
		}
		seen[f.Name] = true
		if f.CaveO2 <= 0 || f.CaveO3 < f.CaveO2 || f.CaveO2%4096 != 0 || f.CaveO3%4096 != 0 {
			return ef("flavours.tsv: %s: cave sizes must be page multiples with O3 >= O2", f.Name)
		}
	}
	if len(r.Flavours) == 0 || r.Flavours[0].Switch != "-" {
		return ef("flavours.tsv: the first row is the default flavour and has switch -")
	}
	for _, f := range r.Flavours {
		if f.Implies != "-" && !seen[f.Implies] {
			return ef("flavours.tsv: %s implies unknown flavour %s", f.Name, f.Implies)
		}
	}
	return nil
}

func (r *Recipe) checkVariants() error {
	names := map[string]bool{"playtest": true, "dev": true}
	for _, v := range r.Variants {
		if names[v.Name] {
			return ef("variants.tsv: %s twice or named like a flavour", v.Name)
		}
		names[v.Name] = true
		if !strings.Contains(" - --owner-test --dbg-stats --det-ctr ", " "+v.Switch+" ") {
			return ef("variants.tsv: %s: switch %q not -, --owner-test, --dbg-stats or --det-ctr", v.Name, v.Switch)
		}
		if v.Env != "-" && v.Env != "H720_RATE" {
			return ef("variants.tsv: %s: env %q is not one of -, H720_RATE", v.Name, v.Env)
		}
	}
	for _, v := range r.Variants {
		for _, q := range v.Requires {
			if !names[q] {
				return ef("variants.tsv: %s requires unknown %s", v.Name, q)
			}
		}
		if v.Replaces != "-" && !names[v.Replaces] {
			return ef("variants.tsv: %s replaces unknown %s", v.Name, v.Replaces)
		}
		if (v.Env == "-") != (len(v.Values) == 0) {
			return ef("variants.tsv: %s: env and values go together", v.Name)
		}
		if strings.Contains(v.CDefine, "@N@") && len(v.Values) == 0 {
			return ef("variants.tsv: %s: @N@ needs values", v.Name)
		}
	}
	return nil
}

func (r *Recipe) loadImage(t *tsv) error {
	m := map[string]string{}
	im := &r.Image
	for _, f := range t.rows {
		if strings.Contains(" patch rel32 d32 abs32 ", " "+f[0]+" ") {
			p, err := parsePatch(f[1], f[0])
			if err != nil {
				return err
			}
			im.Patches = append(im.Patches, p)
			continue
		}
		if !strings.Contains(" stock_sha org hook_va hook_orig init_flags_off init_flags_clear text_va text_raw occ_max d3d_va d3d_raw d3d_size saves_va saves_orig saves_new saves_define stock_name ", " "+f[0]+" ") {
			return ef("image.tsv: unknown key %q (build the h7 of this checkout)", f[0])
		}
		m[f[0]] = f[1]
	}
	re := &rowErr{file: t.file}
	im.StockSHA = m["stock_sha"]
	im.Org, im.HookVA = re.num(m["org"]), re.num(m["hook_va"])
	im.InitFlagsOff, im.InitFlagsClear = re.num(m["init_flags_off"]), re.num(m["init_flags_clear"])
	im.TextVA, im.TextRaw, im.OccMax = re.num(m["text_va"]), re.num(m["text_raw"]), re.num(m["occ_max"])
	if m["d3d_va"] != "" {
		im.D3DVA, im.D3DRaw, im.D3DSize = re.num(m["d3d_va"]), re.num(m["d3d_raw"]), re.num(m["d3d_size"])
	}
	hexBytes := func(key string) (out []byte) {
		for _, h := range strings.Split(m[key], ",") {
			out = append(out, byte(re.num("0x"+h)))
		}
		return
	}
	im.HookOrig = hexBytes("hook_orig")
	if m["saves_va"] != "" { // #778; a recipe without the rows (an older merge base) has no saves patch
		im.SavesVA, im.SavesDefine = re.num(m["saves_va"]), m["saves_define"]
		im.SavesOrig, im.SavesNew = hexBytes("saves_orig"), hexBytes("saves_new")
	}
	if re.err != nil {
		return re.err
	}
	if len(im.StockSHA) != 64 || len(im.HookOrig) != 5 {
		return ef("image.tsv: stock_sha must be 64 hex digits and hook_orig five bytes")
	}
	if m["d3d_va"] == "" && m["d3d_raw"]+m["d3d_size"] != "" || m["d3d_va"] != "" && (im.D3DSize <= 0 || im.D3DVA < 0x170000 || im.D3DRaw < 0) {
		return ef("image.tsv: d3d_va/d3d_raw/d3d_size together, size > 0, .d3d after .text")
	}
	for _, f := range r.Flavours {
		for _, d := range f.CDefines {
			if d == "SAVES_FOLDER" && m["saves_va"] == "" {
				return ef("flavours.tsv: %s defines SAVES_FOLDER but image.tsv has no saves_* rows", f.Name)
			}
		}
	}
	if m["saves_va"] != "" && (len(im.SavesOrig) != 5 || len(im.SavesNew) != 5 || im.SavesDefine == "") {
		return ef("image.tsv: saves_orig/new must be five bytes each, saves_define a name")
	}
	return nil
}

// layerSources are the feature and hal rows in file order (LAYER_SRC).
func (r *Recipe) layerSources() []Source {
	return slices.DeleteFunc(slices.Clone(r.Sources), func(s Source) bool { return s.Role == "occ" })
}
