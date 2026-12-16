package main

import (
	"bytes"
	"cmp"
	"fmt"
	"os"
	"regexp"
	"slices"
	"strconv"
	"strings"
)

// The `h720-build --info` answer, derived from the recipe tsv files (#741). Output order and Python-style JSON
// separators match the Rust crate byte for byte so the parity test compares text, not just values.

// obj is an ordered JSON object.
type obj []kv
type kv struct {
	k string
	v any
}

func jsonStr(b *bytes.Buffer, s string) {
	b.WriteByte('"')
	for _, r := range s {
		switch {
		case r == '"' || r == '\\':
			b.WriteByte('\\')
			b.WriteRune(r)
		case r == '\n':
			b.WriteString(`\n`)
		case r == '\r':
			b.WriteString(`\r`)
		case r == '\t':
			b.WriteString(`\t`)
		case r < 0x20 || r > 0x7e:
			if r > 0xffff { // surrogate pair, as Python's ensure_ascii
				r -= 0x10000
				fmt.Fprintf(b, `\u%04x\u%04x`, 0xd800+(r>>10), 0xdc00+(r&0x3ff))
			} else {
				fmt.Fprintf(b, `\u%04x`, r)
			}
		default:
			b.WriteRune(r)
		}
	}
	b.WriteByte('"')
}

func jsonFmt(b *bytes.Buffer, v any, depth int) {
	pad := func(d int) { b.WriteString("\n" + strings.Repeat("  ", d)) }
	switch x := v.(type) {
	case nil:
		b.WriteString("null")
	case bool:
		b.WriteString(strconv.FormatBool(x))
	case int64:
		b.WriteString(strconv.FormatInt(x, 10))
	case string:
		jsonStr(b, x)
	case []string:
		b.WriteByte('[')
		for i, s := range x {
			if i > 0 {
				b.WriteString(", ")
			}
			jsonStr(b, s)
		}
		b.WriteByte(']')
	case obj:
		if len(x) == 0 {
			b.WriteString("{}")
			return
		}
		b.WriteByte('{')
		for i, e := range x {
			if i > 0 {
				if depth >= 0 {
					b.WriteByte(',')
				} else {
					b.WriteString(", ")
				}
			}
			if depth >= 0 {
				pad(depth + 1)
			}
			jsonStr(b, e.k)
			b.WriteString(": ")
			next := -1
			if depth >= 0 {
				next = depth + 1
			}
			jsonFmt(b, e.v, next)
		}
		if depth >= 0 {
			pad(depth)
		}
		b.WriteByte('}')
	default:
		panic(fmt.Sprintf("jsonFmt %T", v))
	}
}

func (o obj) json() string {
	var b bytes.Buffer
	jsonFmt(&b, o, -1)
	return b.String()
}

// pyInt0 is Python's int(s, 0) for the values --cave-size takes.
var pyIntRe = regexp.MustCompile(`^([+-]?)(?:0x_?[0-9a-f]+(?:_[0-9a-f]+)*|0o_?[0-7]+(?:_[0-7]+)*|0b_?[01]+(?:_[01]+)*|0(?:_?0)*|[1-9](?:_?[0-9])*)$`)

func pyInt0(s string) (int64, bool) {
	m := pyIntRe.FindStringSubmatch(strings.ToLower(strings.TrimSpace(s)))
	if m == nil {
		return 0, false
	}
	v, err := strconv.ParseInt(strings.ReplaceAll(m[0][len(m[1]):], "_", ""), 0, 64)
	if m[1] == "-" {
		v = -v
	}
	return v, err == nil
}

// infoArgs is what `h7 info` takes: h720-build --info's flags.
type infoArgs struct {
	flavour                                    string
	playtest, dev, ownerTest, dbgStats, detCtr bool
	opt, tag, cc, copt, root, recipeDir        string
	optSet, defSet, tagSet                     bool
	defines                                    string
	caveSize                                   string
	caveSet                                    bool
}

// joinPath is os.path.join(a, b) for a relative b.
func joinPath(a, b string) string {
	if a == "" || strings.HasSuffix(a, "/") {
		return a + b
	}
	return a + "/" + b
}

func splitDefines(v string) []string {
	var out []string
	for _, d := range strings.Split(v, ",") {
		if d != "" {
			out = append(out, d)
		}
	}
	return out
}

// mark turns f and every flavour it implies on.
func (r *Recipe) mark(on map[string]bool, f Flavour) {
	for {
		on[f.Name] = true
		if f.Implies == "-" {
			return
		}
		for _, g := range r.Flavours {
			if g.Name == f.Implies {
				f = g
			}
		}
	}
}

// switches resolves the flavour (the last row in file order whose switch is on, else the first) and the set of
// names the `requires` column reads: the flavour and what it implies, plus each switched-on variant.
func (r *Recipe) switches(a infoArgs) (*Flavour, map[string]bool, error) {
	on := map[string]bool{}
	flavour := &r.Flavours[0]
	for i, f := range r.Flavours {
		if map[string]bool{"--playtest": a.playtest, "--dev": a.dev}[f.Switch] {
			flavour = &r.Flavours[i]
		}
	}
	if a.flavour != "" {
		var want *Flavour
		for i := range r.Flavours {
			if r.Flavours[i].Name == a.flavour {
				want = &r.Flavours[i]
			}
		}
		switch {
		case want == nil:
			return nil, nil, fmt.Errorf("--flavour: unknown flavour %s", a.flavour)
		case flavour.Switch != "-" && want != flavour:
			return nil, nil, fmt.Errorf("--flavour %s contradicts the switch for %s", a.flavour, flavour.Name)
		}
		flavour = want
	}
	r.mark(on, *flavour)
	for _, v := range r.Variants {
		if map[string]bool{"--owner-test": a.ownerTest, "--dbg-stats": a.dbgStats, "--det-ctr": a.detCtr}[v.Switch] {
			on[v.Name] = true
		}
	}
	return flavour, on, nil
}

func requiresMet(v Variant, on map[string]bool) bool {
	for _, q := range v.Requires {
		if !on[q] {
			return false
		}
	}
	return true
}

// rateLever is the 1-based number of the variant's env value, 0 when the env var does not hold one.
func rateLever(v Variant, env string) int64 {
	for i, n := range v.Values {
		if n == env {
			return int64(i + 1)
		}
	}
	return 0
}

// leverOn is the 1-based rating lever value when active and its requirements are met, else 0.
func (v Variant) leverOn(on map[string]bool, getenv func(string) string) int64 {
	if v.Env == "-" || !requiresMet(v, on) {
		return 0
	}
	return rateLever(v, getenv(v.Env))
}

// cDefines is the -D list of a flavour: its own, DV_CAP=<memory.tsv dev_region_bytes> for playtest and dev, then each variant that is on (the rating build only without --defines, as h720-build).
func (r *Recipe) cDefines(f *Flavour, on map[string]bool, getenv func(string) string) []string {
	d := append([]string(nil), f.CDefines...)
	for _, x := range f.CDefines { // the dev region (D-arch-237): playtest and dev C get its size, src/dev/dv_mem.c refuses past it
		if x == "PLAYTEST" || x == "TELEM" {
			d = append(d, "DV_CAP="+strconv.FormatInt(r.DevRegionBytes, 10))
			break
		}
	}
	for _, v := range r.Variants {
		if v.CDefine == "-" {
			continue
		}
		if n := v.leverOn(on, getenv); n != 0 {
			d = append(d, strings.ReplaceAll(v.CDefine, "@N@", strconv.FormatInt(n, 10)))
		} else if v.Env == "-" && on[v.Name] {
			d = append(d, v.CDefine)
		}
	}
	return d
}

func asmLine(def string) string {
	if n, t, ok := strings.Cut(def, "="); ok {
		return "%define " + n + " " + t + "\n"
	}
	return "%define " + def + " 1\n"
}

func (r *Recipe) asmDefines(f *Flavour, on map[string]bool, getenv func(string) string) string {
	var s strings.Builder
	for _, d := range f.ASMDefines {
		s.WriteString(asmLine(d))
	}
	replaced := map[string]bool{}
	for _, v := range r.Variants {
		if v.leverOn(on, getenv) != 0 && v.Replaces != "-" {
			replaced[v.Replaces] = true
		}
	}
	for _, v := range r.Variants {
		if v.ASMDefine == "-" || replaced[v.Name] {
			continue
		}
		if v.leverOn(on, getenv) != 0 || v.Env == "-" && (v.Switch == "-" || on[v.Name]) { // ip-default: always, unless replaced
			s.WriteString(asmLine(v.ASMDefine))
		}
	}
	return s.String()
}

// occOff is the offset of the row with the highest priority whose define is in defines.
func (r *Recipe) occOff(defines []string) int64 {
	best, off := int64(-1), int64(0)
	for _, f := range r.Flavours {
		if (f.OccWhen == "-" || slices.Contains(defines, f.OccWhen)) && f.OccPrio > best {
			best, off = f.OccPrio, f.OccOff
		}
	}
	return off
}

func (r *Recipe) defaultCopt() string {
	for _, c := range r.CFlags {
		if c.OptSlot {
			return c.Flag
		}
	}
	return ""
}

func (r *Recipe) caveSize(f *Flavour, opt string) int64 {
	if opt == "O3" {
		return f.CaveO3
	}
	return f.CaveO2
}

func (r *Recipe) cflags(cc, copt string, cextra []string, opt string) []string {
	var out []string
	clang := strings.HasPrefix(cc, "clang")
	for _, c := range r.CFlags {
		switch {
		case c.OptSlot && opt != "":
			out = append(out, "-"+opt)
		case c.OptSlot:
			out = append(out, copt)
		case c.GCCOnly && clang:
		default:
			out = append(out, c.Flag)
		}
	}
	if clang {
		out = append(out, r.ClangExtra...)
	}
	for _, x := range cextra {
		if opt == "" || !strings.HasPrefix(x, "-O") {
			out = append(out, x)
		}
	}
	return out
}

func (r *Recipe) layerFlags(cc string, cflags []string, s Source, defines []string, root string) []string {
	out := []string{cc}
	for _, c := range cflags {
		if !slices.Contains(r.LayerDrop, c) {
			out = append(out, c)
		}
	}
	out = append(out, r.Strict...)
	if s.IntOnly {
		out = append(out, r.IntOnlyFlag)
	}
	return append(out, append(dashD(defines), "-I", joinPath(root, "src"))...)
}

// optTag is flavour.rs opt_tag: an explicit level owns a -o2/-os/-o3 suffix, a contradictory one is refused.
func (r *Recipe) optTag(tag, opt string, optGiven bool) (string, error) {
	lvl := "O2"
	if optGiven {
		lvl = opt
	}
	suffix := "-" + strings.ToLower(lvl)
	for _, l := range r.OptLevels {
		if s := "-" + strings.ToLower(l); strings.HasSuffix(tag, s) && s != suffix {
			shown := "None"
			if optGiven {
				shown = opt
			}
			return "", fmt.Errorf("tag optimization suffix conflicts with --opt %s", shown)
		}
	}
	if !optGiven || strings.HasSuffix(tag, suffix) {
		return tag, nil
	}
	return tag + suffix, nil
}

// Info is `h720-build --info`: the JSON line, or an error answer ({"error": ...}); err is a usage error (exit 2).
func (r *Recipe) Info(a infoArgs, lookup func(string) (string, bool)) (out string, err error) {
	getenv := func(k string) string { v, _ := lookup(k); return v }
	flavour, on, err := r.switches(a)
	if err != nil {
		return "", err
	}
	var caveArg int64
	if a.caveSet {
		v, ok := pyInt0(a.caveSize)
		if !ok {
			return "", fmt.Errorf("--cave-size: invalid %s", a.caveSize)
		}
		caveArg = v
	}
	cc, copt := cmp.Or(a.cc, toolCC(lookup)), cmp.Or(a.copt, getenv("H720_COPT"), r.defaultCopt())
	fail := func(m string) (string, error) { return obj{{"error", m}}.json() + "\n", nil }
	opt := a.opt
	if !a.optSet {
		opt = strings.TrimPrefix(copt, "-")
	}
	if !slices.Contains(r.OptLevels, opt) {
		return fail(fmt.Sprintf("unsupported optimization %s (use --opt %s)", opt, optList(r.OptLevels)))
	}
	res := obj{{"opt", opt}}
	if a.tagSet {
		tagged := a.optSet || opt != "O2"
		t, e := r.optTag(a.tag, opt, tagged)
		if e != nil {
			return fail(e.Error())
		}
		res = append(res, kv{"tag", t})
	}
	var defines []string
	if a.defSet {
		defines = splitDefines(a.defines)
	} else {
		defines = r.cDefines(flavour, on, getenv)
	}
	optArg := ""
	if a.optSet {
		optArg = a.opt
	}
	cflags := r.cflags(cc, copt, nil, optArg)
	cave := r.caveSize(flavour, opt)
	if a.caveSet {
		cave = caveArg
	}
	caves := obj{}
	for _, f := range r.Flavours {
		caves = append(caves, kv{f.Name, f.CaveO2})
	}
	var layerSrc, intOnly []string
	layer := obj{}
	for _, s := range r.layerSources() {
		layerSrc = append(layerSrc, s.Path)
		if s.IntOnly {
			intOnly = append(intOnly, s.Path)
		}
		layer = append(layer, kv{s.Path, r.layerFlags(cc, cflags, s, defines, a.root)})
	}
	return append(res,
		kv{"flavour", flavour.Name},
		kv{"c_defines", nonNil(defines)},
		kv{"asm_defines", r.asmDefines(flavour, on, getenv)},
		kv{"occ_off", r.occOff(defines)},
		kv{"cave_size", cave},
		kv{"cave_sizes", caves},
		kv{"org", r.Image.Org},
		kv{"opt_levels", r.OptLevels},
		kv{"cc", cc},
		kv{"copt", copt},
		kv{"cflags", cflags},
		kv{"strict", r.Strict},
		kv{"layer_src", layerSrc},
		kv{"int_only", intOnly},
		kv{"layer_flags", layer},
	).json() + "\n", nil
}

func nonNil(s []string) []string {
	if s == nil {
		return []string{}
	}
	return s
}

func optList(l []string) string {
	if len(l) < 2 {
		return strings.Join(l, "")
	}
	return strings.Join(l[:len(l)-1], ", ") + " or " + l[len(l)-1]
}

func fileExists(p string) bool {
	st, err := os.Stat(p)
	return err == nil && st.Mode().IsRegular()
}
