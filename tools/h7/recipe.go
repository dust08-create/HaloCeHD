package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"hash"
	"os"
	"path/filepath"
	"strconv"
	"strings"
)

// The build recipe as data (#741, design section 2): src/recipe/*.tsv. This file parses and validates them; info.go
// derives the old build tool's --info answer from them. A tsv has one header line "# col<TAB>col..." that names the
// columns (checked against the columns the code reads), "#" lines and blank lines are comments, "-" is an empty field.

// tsv is one parsed table.
type tsv struct {
	file string
	cols []string
	rows [][]string
}

func parseTSV(file, text string, want []string) (*tsv, error) {
	t := &tsv{file: file}
	lines := strings.Split(strings.ReplaceAll(text, "\r\n", "\n"), "\n")
	if len(lines) == 0 || !strings.HasPrefix(lines[0], "#") {
		return nil, fmt.Errorf("%s: line 1 must be the column header starting with #", file)
	}
	for _, c := range strings.Split(strings.TrimSpace(strings.TrimPrefix(lines[0], "#")), "\t") {
		t.cols = append(t.cols, strings.TrimSpace(c))
	}
	if strings.Join(t.cols, ",") != strings.Join(want, ",") {
		return nil, fmt.Errorf("%s: header columns %v, expected %v", file, t.cols, want)
	}
	for i, l := range lines[1:] {
		if l == "" || strings.HasPrefix(l, "#") {
			continue
		}
		f := strings.Split(l, "\t")
		if len(f) != len(t.cols) {
			return nil, fmt.Errorf("%s:%d: %d fields, the header has %d", file, i+2, len(f), len(t.cols))
		}
		for j := range f {
			if f[j] == "" || f[j] != strings.TrimSpace(f[j]) {
				return nil, fmt.Errorf("%s:%d: field %s is empty or padded (use - for empty)", file, i+2, t.cols[j])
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

func (r *rowErr) num(s, what string) int64 {
	v, err := strconv.ParseInt(s, 0, 64)
	if err != nil && r.err == nil {
		r.err = fmt.Errorf("%s: %s: %q is not a number", r.file, what, s)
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
	StockSHA                                              string
	Org, HookVA                                           int64
	HookOrig                                              []byte
	InitFlagsOff, InitFlagsClear, TextVA, TextRaw, OccMax int64
	SavesVA                                               int64  // #778: the stock call skipped when the flavour defines SavesDefine
	SavesOrig, SavesNew                                   []byte
	SavesDefine                                           string
	Patches                                               []BytePatch // #833: image.tsv `patch` rows, applied to the stock image at build time in every flavour
}

// BytePatch is one build-time patch of the stock image: Stock at the VA becomes New (equal lengths).
type BytePatch struct {
	VA         int64
	Stock, New []byte
}

// parseBytePatch reads the value of an image.tsv patch row: va:stock bytes:new bytes (hex, comma separated).
func parseBytePatch(s string) (BytePatch, error) {
	var p BytePatch
	f := strings.Split(s, ":")
	if len(f) != 3 {
		return p, fmt.Errorf("image.tsv: patch %q is not va:stock:new", s)
	}
	va, err := strconv.ParseInt(f[0], 0, 64)
	if err != nil {
		return p, fmt.Errorf("image.tsv: patch %q: bad address", s)
	}
	p.VA = va
	for i, dst := range []*[]byte{&p.Stock, &p.New} {
		for _, h := range strings.Split(f[i+1], ",") {
			v, err := strconv.ParseUint(h, 16, 8)
			if err != nil {
				return p, fmt.Errorf("image.tsv: patch %q: %q is not a hex byte", s, h)
			}
			*dst = append(*dst, byte(v))
		}
	}
	if len(p.Stock) != len(p.New) {
		return p, fmt.Errorf("image.tsv: patch %q: stock and new bytes differ in length", s)
	}
	return p, nil
}

// applyBytePatches checks the stock bytes of every patch in the image x and writes the new ones; a mismatch or an address outside the file is refused.
func applyBytePatches(x []byte, im *Image) error {
	for _, p := range im.Patches {
		at := int(im.TextRaw + p.VA - im.TextVA)
		if at < 0 || at+len(p.Stock) > len(x) || !bytes.Equal(x[at:at+len(p.Stock)], p.Stock) {
			return fmt.Errorf("the stock bytes at 0x%x are not the expected % x (image.tsv patch)", p.VA, p.Stock)
		}
	}
	for _, p := range im.Patches {
		copy(x[int(im.TextRaw+p.VA-im.TextVA):], p.New)
	}
	return nil
}

// CFlags is cflags.tsv, in file order.
type CFlag struct {
	Flag    string
	OptSlot bool
	GCCOnly bool
}

// Recipe is the whole of src/recipe.
type Recipe struct {
	Flavours       []Flavour
	Variants       []Variant
	Sources        []Source
	Image          Image
	CFlags         []CFlag
	ClangExtra     []string
	LayerDrop      []string
	Strict         []string
	IntOnlyFlag    string
	OptLevels      []string
	DevRegionBytes int64
	// SHA is the sha256 of the files LoadRecipe read (name and bytes, in load order): the build cache key.
	SHA  string
	hash hash.Hash
}

func (r *Recipe) readTSV(dir, name string, want []string) (*tsv, error) {
	b, err := os.ReadFile(filepath.Join(dir, name))
	if err != nil {
		return nil, err
	}
	r.hash.Write([]byte(name + "\n"))
	r.hash.Write(b)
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
		r.Flavours = append(r.Flavours, Flavour{
			Name: f[0], Switch: f[1], Implies: f[2], CDefines: list(f[3]), ASMDefines: list(f[4]), OccWhen: f[5],
			OccPrio: re.num(f[6], "occ_prio"), OccOff: re.num(f[7], "occ_off"), CaveO2: re.num(f[8], "cave_o2"), CaveO3: re.num(f[9], "cave_o3"), TagSuffix: f[10],
		})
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
		r.Variants = append(r.Variants, Variant{Name: f[0], Switch: f[1], CDefine: f[2], ASMDefine: f[3], TagMarker: f[4], Requires: list(f[5]), Refuses: list(f[6]), Env: f[7], Values: list(f[8]), Replaces: f[9]})
	}
	if err := r.checkVariants(); err != nil {
		return nil, err
	}

	if t, err = r.readTSV(dir, "sources.tsv", []string{"path", "role", "int_only"}); err != nil {
		return nil, err
	}
	for i, f := range t.rows {
		if f[1] != "feature" && f[1] != "hal" && f[1] != "occ" || f[2] != "0" && f[2] != "1" {
			return nil, fmt.Errorf("sources.tsv row %d: role %q (feature, hal, occ) or int_only %q (0, 1) is wrong", i+1, f[1], f[2])
		}
		r.Sources = append(r.Sources, Source{Path: f[0], Role: f[1], IntOnly: f[2] == "1"})
	}
	if len(r.layerSources()) == 0 {
		return nil, fmt.Errorf("sources.tsv: no layer source")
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
	for _, f := range t.rows {
		switch f[0] {
		case "cflag":
			r.CFlags = append(r.CFlags, CFlag{Flag: f[1]})
		case "cflag-gcc-only":
			r.CFlags = append(r.CFlags, CFlag{Flag: f[1], GCCOnly: true})
		case "cflag-opt":
			slots++
			r.CFlags = append(r.CFlags, CFlag{Flag: f[1], OptSlot: true})
		case "clang-extra":
			r.ClangExtra = append(r.ClangExtra, f[1])
		case "layer-drop":
			r.LayerDrop = append(r.LayerDrop, f[1])
		case "strict":
			r.Strict = append(r.Strict, f[1])
		case "int-only-flag":
			r.IntOnlyFlag = f[1]
		case "opt-level":
			r.OptLevels = append(r.OptLevels, f[1])
		default:
			return nil, fmt.Errorf("cflags.tsv: unknown set %q", f[0])
		}
	}
	if slots != 1 || r.IntOnlyFlag == "" || len(r.OptLevels) == 0 || len(r.Strict) == 0 {
		return nil, fmt.Errorf("cflags.tsv: needs exactly one cflag-opt row, an int-only-flag, strict flags and opt-level rows")
	}

	if t, err = r.readTSV(dir, "memory.tsv", []string{"key", "value"}); err != nil {
		return nil, err
	}
	re = &rowErr{file: t.file}
	for _, f := range t.rows {
		if f[0] != "dev_region_bytes" {
			return nil, fmt.Errorf("memory.tsv: unknown key %q", f[0])
		}
		r.DevRegionBytes = re.num(f[1], f[0])
	}
	if re.err != nil {
		return nil, re.err
	}
	if r.DevRegionBytes <= 0 {
		return nil, fmt.Errorf("memory.tsv: dev_region_bytes is missing")
	}
	r.SHA = hex.EncodeToString(r.hash.Sum(nil))
	return r, nil
}

// The closed sets of names the code understands (S2 review, #734): a switch or environment name outside them would be
// read as "never on", so a typo in a tsv would silently build the wrong thing. Adding one is a code change.
var (
	flavourSwitches = map[string]bool{"-": true, "--playtest": true, "--dev": true}
	variantSwitches = map[string]bool{"-": true, "--owner-test": true, "--dbg-stats": true, "--det-ctr": true}
	variantEnvs     = map[string]bool{"-": true, "H720_RATE": true}
)

func (r *Recipe) checkFlavours() error {
	seen := map[string]bool{}
	for _, f := range r.Flavours {
		if !flavourSwitches[f.Switch] {
			return fmt.Errorf("flavours.tsv: %s: switch %q is not one of -, --playtest, --dev", f.Name, f.Switch)
		}
		if seen[f.Name] {
			return fmt.Errorf("flavours.tsv: flavour %s twice", f.Name)
		}
		seen[f.Name] = true
		if f.CaveO2 <= 0 || f.CaveO3 < f.CaveO2 || f.CaveO2%4096 != 0 || f.CaveO3%4096 != 0 {
			return fmt.Errorf("flavours.tsv: %s: cave sizes must be page multiples with O3 >= O2", f.Name)
		}
	}
	if len(r.Flavours) == 0 || r.Flavours[0].Switch != "-" {
		return fmt.Errorf("flavours.tsv: the first row is the default flavour and has switch -")
	}
	for _, f := range r.Flavours {
		if f.Implies != "-" && !seen[f.Implies] {
			return fmt.Errorf("flavours.tsv: %s implies unknown flavour %s", f.Name, f.Implies)
		}
	}
	return nil
}

func (r *Recipe) checkVariants() error {
	names := map[string]bool{"playtest": true, "dev": true}
	own := map[string]bool{}
	for _, v := range r.Variants {
		if own[v.Name] || v.Name == "playtest" || v.Name == "dev" {
			return fmt.Errorf("variants.tsv: %s twice or named like a flavour", v.Name)
		}
		own[v.Name], names[v.Name] = true, true
	}
	for _, v := range r.Variants {
		if !variantSwitches[v.Switch] {
			return fmt.Errorf("variants.tsv: %s: switch %q is not one of -, --owner-test, --dbg-stats, --det-ctr", v.Name, v.Switch)
		}
		if !variantEnvs[v.Env] {
			return fmt.Errorf("variants.tsv: %s: env %q is not one of -, H720_RATE", v.Name, v.Env)
		}
		for _, q := range v.Requires {
			if !names[q] {
				return fmt.Errorf("variants.tsv: %s requires unknown %s", v.Name, q)
			}
		}
		if v.Replaces != "-" && !names[v.Replaces] {
			return fmt.Errorf("variants.tsv: %s replaces unknown %s", v.Name, v.Replaces)
		}
		if (v.Env == "-") != (len(v.Values) == 0) {
			return fmt.Errorf("variants.tsv: %s: env and values go together", v.Name)
		}
		if strings.Contains(v.CDefine, "@N@") && len(v.Values) == 0 {
			return fmt.Errorf("variants.tsv: %s: @N@ needs values", v.Name)
		}
	}
	return nil
}

func (r *Recipe) loadImage(t *tsv) error {
	m := map[string]string{}
	var patches []BytePatch
	for _, f := range t.rows {
		if f[0] == "patch" {
			p, err := parseBytePatch(f[1])
			if err != nil {
				return err
			}
			patches = append(patches, p)
			continue
		}
		switch f[0] {
		case "stock_sha", "org", "hook_va", "hook_orig", "init_flags_off", "init_flags_clear", "text_va", "text_raw", "occ_max", "saves_va", "saves_orig", "saves_new", "saves_define", "stock_name":
		default:
			return fmt.Errorf("image.tsv: unknown key %q (a key this program does not know would be ignored silently: build the h7 of this checkout)", f[0])
		}
		m[f[0]] = f[1]
	}
	re := &rowErr{file: t.file}
	im := &r.Image
	im.StockSHA = m["stock_sha"]
	im.Patches = patches
	im.Org, im.HookVA = re.num(m["org"], "org"), re.num(m["hook_va"], "hook_va")
	im.InitFlagsOff, im.InitFlagsClear = re.num(m["init_flags_off"], "init_flags_off"), re.num(m["init_flags_clear"], "init_flags_clear")
	im.TextVA, im.TextRaw, im.OccMax = re.num(m["text_va"], "text_va"), re.num(m["text_raw"], "text_raw"), re.num(m["occ_max"], "occ_max")
	for _, h := range strings.Split(m["hook_orig"], ",") {
		im.HookOrig = append(im.HookOrig, byte(re.num("0x"+h, "hook_orig")))
	}
	if m["saves_va"] != "" { // #778; a recipe without the rows (an older merge base) has no saves patch
		im.SavesVA, im.SavesDefine = re.num(m["saves_va"], "saves_va"), m["saves_define"]
		for _, p := range []struct {
			key string
			dst *[]byte
		}{{"saves_orig", &im.SavesOrig}, {"saves_new", &im.SavesNew}} {
			for _, h := range strings.Split(m[p.key], ",") {
				*p.dst = append(*p.dst, byte(re.num("0x"+h, p.key)))
			}
		}
	}
	if re.err != nil {
		return re.err
	}
	if len(im.StockSHA) != 64 || len(im.HookOrig) != 5 {
		return fmt.Errorf("image.tsv: stock_sha must be 64 hex digits and hook_orig five bytes")
	}
	for _, f := range r.Flavours {
		for _, d := range f.CDefines {
			if d == "SAVES_FOLDER" && m["saves_va"] == "" {
				return fmt.Errorf("flavours.tsv: %s defines SAVES_FOLDER but image.tsv has no saves_* rows: its image would keep the stock mapping", f.Name)
			}
		}
	}
	if m["saves_va"] != "" && (len(im.SavesOrig) != 5 || len(im.SavesNew) != 5 || im.SavesDefine == "") {
		return fmt.Errorf("image.tsv: saves_orig and saves_new must be five bytes each and saves_define a name")
	}
	return nil
}

// layerSources are the feature and hal rows in file order (LAYER_SRC).
func (r *Recipe) layerSources() []Source {
	var out []Source
	for _, s := range r.Sources {
		if s.Role != "occ" {
			out = append(out, s)
		}
	}
	return out
}
