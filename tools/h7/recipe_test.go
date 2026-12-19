package main

import (
	"bytes"
	"encoding/binary"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func recipeDir(t *testing.T) string {
	t.Helper()
	d, err := filepath.Abs(filepath.Join("..", "..", "src", "recipe"))
	if err != nil {
		t.Fatal(err)
	}
	return d
}

func TestRecipeFilesLoad(t *testing.T) {
	t.Parallel()
	r, err := LoadRecipe(recipeDir(t))
	if err != nil {
		t.Fatal(err)
	}
	if got := len(r.Flavours); got != 3 {
		t.Errorf("%d flavours, want release, playtest, dev (D-arch-238)", got)
	}
	errIf(t, r.DevRegionBytes != 10485760, "dev_region_bytes %d, want 10485760 (D-arch-237)", r.DevRegionBytes)
	errIf(t, r.Image.Org != 0x3B5000 || r.Image.HookVA != 0x15CB1 || len(r.Image.StockSHA) != 64, "image.tsv: %+v", r.Image)
}

func TestRecipeRefusesBadFiles(t *testing.T) {
	t.Parallel()
	good, err := os.ReadFile(filepath.Join(recipeDir(t), "memory.tsv"))
	if err != nil {
		t.Fatal(err)
	}
	for name, mut := range map[string]func(string) string{
		"wrong header":  func(s string) string { return strings.Replace(s, "# key\tvalue", "# key\tval", 1) },
		"no header":     func(s string) string { return strings.TrimPrefix(s, "# key\tvalue\n") },
		"extra field":   func(s string) string { return s + "x\ty\tz\n" },
		"bad number":    func(s string) string { return strings.Replace(s, "10485760", "ten", 1) },
		"unknown key":   func(s string) string { return s + "other\t1\n" },
		"missing value": func(s string) string { return strings.Replace(s, "dev_region_bytes\t10485760\n", "", 1) },
		"empty field":   func(s string) string { return strings.Replace(s, "10485760", "", 1) },
	} {
		dir := t.TempDir()
		for _, n := range []string{"flavours", "image", "cflags", "sources", "variants"} {
			b, _ := os.ReadFile(filepath.Join(recipeDir(t), n+".tsv"))
			os.WriteFile(filepath.Join(dir, n+".tsv"), b, 0o644)
		}
		os.WriteFile(filepath.Join(dir, "memory.tsv"), []byte(mut(string(good))), 0o644)
		if _, err := LoadRecipe(dir); err == nil {
			t.Errorf("%s: accepted", name)
		}
	}
}

func TestInfoFlavourFlag(t *testing.T) {
	t.Parallel()
	var a, b, e bytes.Buffer
	rd := recipeDir(t)
	if realMain([]string{"info", "--json", "--cc", "gcc", "--flavour", "dev", "--root", ".", "--recipe", rd}, &a, &e) != 0 ||
		realMain([]string{"info", "--json", "--cc", "gcc", "--dev", "--root", ".", "--recipe", rd}, &b, &e) != 0 || a.String() != b.String() {
		t.Errorf("--flavour dev differs from --dev: %s", e.String())
	}
	for _, args := range [][]string{{"--flavour", "ptagent"}, {"--flavour", "release", "--dev"}} {
		errIf(t, realMain(append([]string{"info", "--json", "--root", ".", "--recipe", rd}, args...), &a, &e) != ExitRefused, "%v accepted", args)
	}
	var def bytes.Buffer
	if rc := realMain([]string{"info", "--json", "--recipe", rd}, &def, &e); rc != 0 || strings.Contains(def.String(), `"-I", "src"`) {
		t.Fatalf("info without --root emitted relative -I src: rc=%d out=%s err=%s", rc, def.String(), e.String())
	}
}

func TestPyInt0(t *testing.T) {
	t.Parallel()
	for s, want := range map[string]int64{"0x6E000": 0x6E000, "4096": 4096, "0o17": 15, "0b101": 5, "-0x10": -16, " 1_000 ": 1000, "0x_1f": 31, "00": 0} {
		if v, ok := pyInt0(s); !ok || v != want {
			t.Errorf("%q: %d %v", s, v, ok)
		}
	}
	for _, s := range []string{"zz", "010", "1__0", "_1", "0x", "", "1_", "--5"} {
		if _, ok := pyInt0(s); ok {
			t.Errorf("%q accepted", s)
		}
	}
}

func TestParsePatchKinds(t *testing.T) {
	t.Parallel()
	for _, c := range []struct {
		kind, s string
		stock   []byte
		sym     string
		abs     bool
	}{
		{"patch", "0x1000:75,08:90,90", []byte{0x75, 8}, "", false},
		{"rel32", "0x1000:0x2000:hook", le32(0x2000 - 0x1004), "hook", false},
		{"d32", "0x1000:0xdeadbeef:hook", le32(0xdeadbeef), "hook", false}, // literal stock dword, not a rel32 offset
		{"d32", "0x1000:0:hook", le32(0), "hook", false},                   // zero placeholder
		{"abs32", "0x1000:0x12345678:slot", le32(0x12345678), "slot", true},
	} {
		p, err := parsePatch(c.s, c.kind)
		if err != nil || p.VA != 0x1000 || !bytes.Equal(p.Stock, c.stock) || p.Sym != c.sym || p.Abs != c.abs {
			t.Errorf("%s %q: %+v, %v", c.kind, c.s, p, err)
		}
	}
	for _, c := range [][2]string{
		{"d32", "0x1000:0x100000000:hook"}, {"abs32", "0x1000:-1:hook"}, {"d32", "0x1000:0:"},
		{"patch", "0x1000:7:90"}, {"patch", "0x1000::"}, {"rel32", "0x1000:zz:hook"},
	} {
		if _, err := parsePatch(c[1], c[0]); err == nil {
			t.Errorf("%s %q accepted", c[0], c[1])
		}
	}
}

func TestApplyBytePatchesD3D(t *testing.T) {
	t.Parallel()
	m := nasmMap{Labels: []fSym{{Name: "hook", VA: 0x3b5000}, {Name: "slot", VA: 0x3b6000}}}
	mk := func(kind, s string) BytePatch {
		p, err := parsePatch(s, kind)
		if err != nil {
			t.Fatal(err)
		}
		return p
	}
	mkXBE := func(withD3D bool) []byte {
		d := make([]byte, 0x3000)
		put := func(o int, v uint32) { binary.LittleEndian.PutUint32(d[o:], v) }
		const base = uint32(0x10000)
		type sec struct {
			name            string
			va, vs, raw, rs uint32
		}
		secs := []sec{{".text", 0x16f000, 0x1000, 0x400, 0x1000}}
		if withD3D {
			secs = append(secs, sec{".d3d", 0x170000, 0x1000, 0x1800, 0x1000})
		}
		put(0x104, base)
		put(0x108, 0x400)
		put(0x11c, uint32(len(secs)))
		put(0x120, base+0x200)
		nameOff := 0x380
		for i, s := range secs {
			o := 0x200 + i*xbeSecSize
			put(o+0x00, 7)
			put(o+0x04, s.va)
			put(o+0x08, s.vs)
			put(o+0x0c, s.raw)
			put(o+0x10, s.rs)
			put(o+0x14, base+uint32(nameOff))
			copy(d[nameOff:], s.name)
			nameOff += len(s.name) + 1
		}
		return d
	}
	// .text VA 0x16f100 maps to file 0x500; .d3d VA 0x170100 maps to 0x1900 via XBE section headers.
	im := &Image{Patches: []BytePatch{
		mk("patch", "0x16f100:75,08:90,90"),
		mk("patch", "0x16f110:01,02,03,04,05:e8,00,00,00,00"), // paired row writes the placeholder...
		mk("d32", "0x16f111:0:hook"),                          // ...this d32 then verifies and fills it
		mk("d32", "0x170100:0xdeadbeef:hook"),
		mk("patch", "0x170200:75,08:90,90"),
		mk("abs32", "0x170300:0x12345678:slot"),
	}}
	x := mkXBE(true)
	copy(x[0x500:], []byte{0x75, 8})
	copy(x[0x510:], []byte{1, 2, 3, 4, 5})
	copy(x[0x1900:], le32(0xdeadbeef))
	copy(x[0x1a00:], []byte{0x75, 8})
	copy(x[0x1b00:], le32(0x12345678))
	if err := applyBytePatches(x, im, m); err != nil {
		t.Fatal(err)
	}
	for at, want := range map[int][]byte{
		0x500: {0x90, 0x90}, 0x510: {0xe8}, 0x511: le32(0x3b5000 - 0x16f115),
		0x1900: le32(0x3b5000 - 0x170104), 0x1a00: {0x90, 0x90}, 0x1b00: le32(0x3b6000),
	} {
		if !bytes.Equal(x[at:at+len(want)], want) {
			t.Errorf("file 0x%x: % x, want % x", at, x[at:at+len(want)], want)
		}
	}

	for name, c := range map[string]struct {
		im      *Image
		stockAt int
		stock   []byte
		noMap   bool
	}{
		"duplicate VA":    {&Image{Patches: []BytePatch{mk("patch", "0x16f100:75,08:90,90"), mk("patch", "0x16f100:75,08:90,90")}}, 0x500, []byte{0x75, 8}, false},
		"below .text":     {&Image{Patches: []BytePatch{mk("patch", "0x16efff:75,08:90,90")}}, 0, nil, false},
		"past .d3d":       {&Image{Patches: []BytePatch{mk("d32", "0x171000:0:hook")}}, 0, nil, false},
		"straddles .d3d":  {&Image{Patches: []BytePatch{mk("d32", "0x170ffe:0:hook")}}, 0x27fe, le32(0), false},
		"straddles .text": {&Image{Patches: []BytePatch{mk("patch", "0x16fffe:01,02,03,04:05,06,07,08")}}, 0x13fe, []byte{1, 2, 3, 4}, false},
		"stock mismatch":  {&Image{Patches: []BytePatch{mk("d32", "0x170100:0xdeadbeef:hook")}}, 0x1900, le32(1), false},
		"missing symbol":  {&Image{Patches: []BytePatch{mk("d32", "0x170100:0:nope")}}, 0x1900, le32(0), false},
		"missing map":     {&Image{Patches: []BytePatch{mk("d32", "0x170100:0:hook")}}, 0x1900, le32(0), true},
	} {
		y := mkXBE(true)
		copy(y[c.stockAt:], c.stock)
		before := bytes.Clone(y)
		var err error
		if c.noMap {
			err = applyBytePatches(y, c.im)
		} else {
			err = applyBytePatches(y, c.im, m)
		}
		if err == nil || !bytes.Equal(y, before) {
			t.Errorf("%s: err %v, image changed %v", name, err, !bytes.Equal(y, before))
		}
	}
	// Without a .d3d section in the XBE header a .d3d VA is refused.
	bare := &Image{Patches: []BytePatch{mk("patch", "0x170100:75,08:90,90")}}
	if err := applyBytePatches(mkXBE(false), bare, m); err == nil {
		t.Error(".d3d patch without .d3d section accepted")
	}
}

func TestLoadImageD3D(t *testing.T) {
	t.Parallel()
	base := "# key\tvalue\nstock_sha\t" + strings.Repeat("a", 64) +
		"\norg\t0x3b5000\nhook_va\t0x15cb1\nhook_orig\te8,aa,0c,04,00\ninit_flags_off\t0x124\ninit_flags_clear\t0x4\n" +
		"text_va\t0x11000\ntext_raw\t0x1000\nocc_max\t0x24000\n"
	load := func(extra string) (*Recipe, error) {
		tb, err := parseTSV("image.tsv", base+extra, []string{"key", "value"})
		if err != nil {
			return nil, err
		}
		r := &Recipe{}
		return r, r.loadImage(tb)
	}
	r, err := load("d3d_va\t0x170000\nd3d_raw\t0x160000\nd3d_size\t0x80000\n" +
		"d32\t0x170100:0xdeadbeef:hook\nabs32\t0x170200:0:slot\nrel32\t0x5d3d0:0x11a3a0:hook\npatch\t0x2db8a:75,08:90,90\n")
	if err != nil {
		t.Fatal(err)
	}
	if len(r.Image.Patches) != 4 || r.Image.Patches[0].Abs || !r.Image.Patches[1].Abs {
		t.Errorf("image: %+v", r.Image)
	}
	if r, err = load(""); err != nil {
		t.Errorf("no d3d rows: %+v, %v", r.Image, err)
	}
	if _, err := load("d3d_foo\t1\n"); err == nil {
		t.Error("unknown d3d key accepted")
	}
}

func TestPatchConditions(t *testing.T) {
	t.Parallel()
	m := nasmMap{Labels: []fSym{{Name: "hook", VA: 0x3b5000}, {Name: "alt", VA: 0x3b6000}}}
	mk := func(kind, s string) BytePatch {
		p, err := parsePatch(s, kind)
		if err != nil {
			t.Fatal(err)
		}
		return p
	}
	// Valid @cond suffixes.
	for _, c := range []struct{ kind, want string }{
		{"rel32@TELEM", "TELEM"}, {"patch@!TELEM", "!TELEM"}, {"rel32@PLAYTEST", "PLAYTEST"}, {"rel32@DETCTR", "DETCTR"},
	} {
		s := "0x1000:0x2000:hook"
		if strings.HasPrefix(c.kind, "patch") {
			s = "0x1000:75,08:90,90"
		}
		if p, err := parsePatch(s, c.kind); err != nil || p.Cond != c.want {
			t.Errorf("%s: cond=%q err=%v", c.kind, p.Cond, err)
		}
	}
	// Unknown / empty condition names are refused.
	for _, kind := range []string{"rel32@TELE", "patch@!FOO", "rel32@", "d32@DBG"} {
		if _, err := parsePatch("0x1000:0:hook", kind); err == nil {
			t.Errorf("%s accepted", kind)
		}
	}
	mkXBE := func() []byte {
		d := make([]byte, 0x2000)
		put := func(o int, v uint32) { binary.LittleEndian.PutUint32(d[o:], v) }
		const base = uint32(0x10000)
		put(0x104, base)
		put(0x108, 0x400)
		put(0x11c, 1)
		put(0x120, base+0x200)
		put(0x200, 7)
		put(0x204, 0x16f000)
		put(0x208, 0x1000)
		put(0x20c, 0x400)
		put(0x210, 0x1000)
		put(0x214, base+0x380)
		copy(d[0x380:], ".text")
		return d
	}
	// TELEM vs !TELEM at the same VA are mutually exclusive and allowed.
	im := &Image{Patches: []BytePatch{
		mk("d32@TELEM", "0x16f100:0:hook"),
		mk("d32@!TELEM", "0x16f100:0:alt"),
		mk("patch@PLAYTEST", "0x16f110:75,08:90,90"),
	}}
	// With TELEM active, hook wins and PLAYTEST patch is skipped.
	x := mkXBE()
	copy(x[0x510:], []byte{0x75, 0x08})
	if err := applyBytePatchesFor(x, im, []string{"TELEM"}, m); err != nil {
		t.Fatal(err)
	}
	errIf(t, !bytes.Equal(x[0x500:0x504], le32(0x3b5000-0x16f104)) || x[0x510] != 0x75, "TELEM: bad bytes")

	// Without TELEM and with PLAYTEST, alt wins and PLAYTEST patch applies.
	y := mkXBE()
	copy(y[0x510:], []byte{0x75, 0x08})
	if err := applyBytePatchesFor(y, im, []string{"PLAYTEST"}, m); err != nil {
		t.Fatal(err)
	}
	errIf(t, !bytes.Equal(y[0x500:0x504], le32(0x3b6000-0x16f104)) || y[0x510] != 0x90, "PLAYTEST: bad bytes")

	// Overlapping conditions at the same VA are refused even if only one is active.
	for name, ps := range map[string][]BytePatch{
		"TELEM vs PLAYTEST": {mk("d32@TELEM", "0x16f100:0:hook"), mk("d32@PLAYTEST", "0x16f100:0:alt")},
		"uncond vs TELEM":   {mk("d32", "0x16f100:0:hook"), mk("d32@TELEM", "0x16f100:0:alt")},
		"same cond":         {mk("d32@DETCTR", "0x16f100:0:hook"), mk("d32@DETCTR", "0x16f100:0:alt")},
	} {
		z := mkXBE()
		if err := applyBytePatchesFor(z, &Image{Patches: ps}, []string{"DETCTR"}, m); err == nil {
			t.Errorf("%s accepted", name)
		}
	}
	// loadImage accepts @cond rows and refuses typos.
	hdr := "# key\tvalue\nstock_sha\t" + strings.Repeat("a", 64) +
		"\norg\t0x3b5000\nhook_va\t0x15cb1\nhook_orig\te8,aa,0c,04,00\ninit_flags_off\t0x124\ninit_flags_clear\t0x4\n" +
		"text_va\t0x11000\ntext_raw\t0x1000\nocc_max\t0x24000\n"
	load := func(extra string) error {
		tb, err := parseTSV("image.tsv", hdr+extra, []string{"key", "value"})
		if err != nil {
			return err
		}
		return (&Recipe{}).loadImage(tb)
	}
	if err := load("d32@TELEM\t0x16f100:0:hook\npatch@!TELEM\t0x16f100:01,02:03,04\n"); err != nil {
		t.Errorf("loadImage @cond: %v", err)
	}
	if err := load("d32@TYPO\t0x16f100:0:hook\n"); err == nil {
		t.Error("loadImage typo accepted")
	}
}
