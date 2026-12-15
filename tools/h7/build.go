package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"time"
)

// h7 build (#744, S3 of #734): the build of git:archive/gate-pre-h7:gate/crates/build (h720-build) as a Go program that reads only src/recipe.
// Same steps, same bytes: the stock xbe + the .cave section, the C module, nasm over src/halo720.asm, the hook patch;
// outputs <out>.xbe .map .syms .nm .json. The S3 matrix (see the ticket) proves the xbe, map, syms and nm equal.

// buildArgs is the command line of `h7 build` and `h7 cave`.
type buildArgs struct {
	root, recipeDir string
	noMap           bool // a throwaway build (reldev): no code map
	flavour         string
	all             bool
	playtest, dev   bool // the h720-build switches, accepted as aliases of --flavour
	ownerTest       bool
	dbgStats        bool
	detCtr          bool
	rate            string
	opt             string
	optSet          bool
	tag, out, src   string
	caveSize        string
	caveSet         bool
	imageSize       string
	dirty, force    bool
	noCache         bool
	timeout         int // seconds, 0 = none
	noKernel        bool // any flavour: no H7KRNL section and no pin in the cave (a build without the local kernel bytes)
}

// spec is one resolved build: a flavour at an optimization level with its variants, tag, cave and tools.
type spec struct {
	r         *Recipe
	tc        *toolchain
	root      string // absolute, forward slashes
	fl        *Flavour
	on        map[string]bool
	tag, opt  string
	defines   []string
	asm       string
	cave      int64
	caveRel   int64 // the release cave at this level: CAVE_SIZE_REL in the asm
	imageSize string
	src       string // the asm entry, absolute, forward slashes
	srcGiven  bool
	ownerTest bool
	dbgStats  bool
	detCtr    bool
	rate      string
	kern      *kernelPin // the kernel pin of the checkout (nil: none pinned, or --no-kernel): its image goes in as the section H7KRNL
}

// absSlash is os.path.abspath with forward slashes.
func absSlash(p string) string {
	a, err := filepath.Abs(p)
	if err != nil {
		a = p
	}
	return filepath.ToSlash(a)
}

// resolveRoot returns the absolute checkout and the loaded recipe.
func resolveRoot(a *buildArgs) (string, *Recipe, error) {
	root := a.root
	if root == "" {
		wd, err := os.Getwd()
		if err != nil {
			return "", nil, err
		}
		root = wd
	}
	root = absSlash(root)
	rd := a.recipeDir
	if rd == "" {
		rd = filepath.Join(root, "src", "recipe")
	}
	r, err := LoadRecipe(rd)
	return root, r, err
}

// resolve turns the arguments into the spec of one flavour. tag is the full tag of this build.
func resolve(a *buildArgs, r *Recipe, root, flavour, tag string) (*spec, error) {
	lookup := os.LookupEnv
	tc := newToolchain(r, lookup)
	ia := infoArgs{flavour: flavour, playtest: a.playtest && !a.all, dev: a.dev && !a.all, ownerTest: a.ownerTest, dbgStats: a.dbgStats, detCtr: a.detCtr}
	fl, on, err := r.switches(ia)
	if err != nil {
		return nil, err
	}
	opt := a.opt
	if !a.optSet {
		opt = strings.TrimPrefix(tc.copt, "-")
	}
	if !contains(r.OptLevels, opt) {
		return nil, fmt.Errorf("unsupported optimization %s (use --opt %s)", opt, optList(r.OptLevels))
	}
	tag, err = r.optTag(tag, opt, a.optSet || opt != "O2")
	if err != nil {
		return nil, err
	}
	if err := r.checkTag(tag, fl, on); err != nil {
		return nil, err
	}
	if a.rate != "" {
		var rv *Variant
		for i := range r.Variants {
			if r.Variants[i].Env == "H720_RATE" {
				rv = &r.Variants[i]
			}
		}
		if rv == nil {
			return nil, fmt.Errorf("--rate: src/recipe/variants.tsv has no rating variant")
		}
		if !contains(rv.Values, a.rate) {
			return nil, fmt.Errorf("--rate %s: not a lever (%s)", a.rate, strings.Join(rv.Values, ", "))
		}
		if !on["owner-test"] || !on["playtest"] {
			return nil, fmt.Errorf("--rate is for owner-test playtest or dev builds: a rating build (#330)")
		}
	}
	env := func(k string) string {
		if k == "H720_RATE" {
			return a.rate
		}
		return ""
	}
	sp := &spec{r: r, tc: tc, root: root, fl: fl, on: on, tag: tag, opt: opt, imageSize: "exact", ownerTest: a.ownerTest, dbgStats: a.dbgStats, detCtr: a.detCtr, rate: a.rate}
	sp.defines = r.cDefines(fl, on, env)
	sp.asm = r.asmDefines(fl, on, env)
	if !a.noKernel {
		if sp.kern, err = loadKernelPin(root); err != nil {
			return nil, err
		}
		if sp.kern != nil && contains(fl.CDefines, "TELEM") {
			sp.defines = append(sp.defines, sp.kern.defines()...) // the dev reader checks what it read against the pin (src/dev/kread.c)
		}
	}
	sp.cave = r.caveSize(fl, opt)
	if a.caveSet {
		v, ok := pyInt0(a.caveSize)
		if !ok {
			return nil, fmt.Errorf("--cave-size: invalid %s", a.caveSize)
		}
		sp.cave = v
	}
	sp.caveRel = r.caveSize(&r.Flavours[0], opt)
	if a.imageSize != "" {
		if a.imageSize != "exact" && a.imageSize != "xploder" {
			return nil, fmt.Errorf("--image-size: %q is not exact or xploder", a.imageSize)
		}
		sp.imageSize = a.imageSize
	}
	sp.src = absSlash(filepath.Join(root, "src", "halo720.asm"))
	if a.src != "" {
		sp.srcGiven = true
		p := absSlash(a.src)
		if st, err := os.Stat(p); err == nil && st.IsDir() {
			for _, c := range []string{p + "/halo720.asm", p + "/src/halo720.asm"} {
				if fileExists(c) {
					p = c
					break
				}
			}
		}
		sp.src = p
	}
	return sp, nil
}

func contains(l []string, s string) bool {
	for _, x := range l {
		if x == s {
			return true
		}
	}
	return false
}

// variant returns the recipe row of a variant.
func (r *Recipe) variant(name string) *Variant {
	for i := range r.Variants {
		if r.Variants[i].Name == name {
			return &r.Variants[i]
		}
	}
	return nil
}

// tagSuffixes are the tag letters of the flavours, plus the empty one.
func (r *Recipe) tagSuffixes() []string {
	out := []string{""}
	for _, f := range r.Flavours {
		if f.TagSuffix != "-" {
			out = append(out, f.TagSuffix)
		}
	}
	return out
}

func (r *Recipe) levelSuffixes() []string {
	out := []string{""}
	for _, l := range r.OptLevels {
		out = append(out, "-"+strings.ToLower(l))
	}
	return out
}

// ownerTag: the owner marker (not after "-") before an optional flavour suffix and level suffix (t215co, t215cop, t215codev, t215co-o3).
func (r *Recipe) ownerTag(tag, marker string) bool {
	for _, f := range r.tagSuffixes() {
		for _, l := range r.levelSuffixes() {
			if head, ok := strings.CutSuffix(tag, marker+f+l); ok && !strings.HasSuffix(head, "-") {
				return true
			}
		}
	}
	return false
}

// dbgTag: a dbg marker before an optional owner marker, the flavour suffix and the level suffix (t381d, t381dp, t381do).
func (r *Recipe) dbgTag(tag, marker, ownerMarker string) bool {
	for _, f := range r.tagSuffixes() {
		for _, l := range r.levelSuffixes() {
			head, ok := strings.CutSuffix(tag, f+l)
			if !ok {
				continue
			}
			head = strings.TrimSuffix(head, ownerMarker)
			if h, ok := strings.CutSuffix(head, marker); ok && h != "" && !strings.HasSuffix(h, "-") {
				return true
			}
		}
	}
	return false
}

// detTag: the det-ctr marker before an optional owner marker, the flavour suffix and the level suffix (t779cdev, t779codev).
func (r *Recipe) detTag(tag, marker, ownerMarker string, owner bool) bool {
	for _, f := range r.tagSuffixes() {
		for _, l := range r.levelSuffixes() {
			head, ok := strings.CutSuffix(tag, f+l)
			if !ok {
				continue
			}
			if owner {
				head = strings.TrimSuffix(head, ownerMarker)
			}
			if h, ok := strings.CutSuffix(head, marker); ok && h != "" && !strings.HasSuffix(h, "-") {
				return true
			}
		}
	}
	return false
}

// checkTag is the tag and flavour rules of tools/build.py, in its order.
func (r *Recipe) checkTag(tag string, fl *Flavour, on map[string]bool) error {
	dev := fl.Name == "dev"
	owner, dbg := r.variant("owner-test"), r.variant("dbg-stats")
	switch {
	case strings.Contains(tag, "dev") && !dev:
		return fmt.Errorf("the tag contains \"dev\", reserved for --dev builds (agent-only, never shipped)")
	case dev && !strings.Contains(tag, "dev"):
		return fmt.Errorf("--dev builds are agent-only: the tag must contain \"dev\" (e.g. v2.15-dev1)")
	}
	if on["owner-test"] {
		if !requiresMet(*owner, on) {
			return fmt.Errorf("--owner-test is a dev-flavour option (--playtest or --dev): never release")
		}
		if !r.ownerTag(tag, owner.TagMarker) {
			return fmt.Errorf("--owner-test builds need a tag ending in \"%s\" before the flavour suffix (e.g. t215co, t215cop)", owner.TagMarker)
		}
	}
	if on["det-ctr"] {
		det := r.variant("det-ctr")
		if !requiresMet(*det, on) {
			return fmt.Errorf("--det-ctr is a dev-flavour option (--dev): the detail counters of GEAA and the culler (#779)")
		}
		if on["dbg-stats"] || !r.detTag(tag, det.TagMarker, owner.TagMarker, on["owner-test"]) {
			return fmt.Errorf("--det-ctr builds need a tag ending in \"%s\" before the flavour suffix (e.g. t779cdev, t779codev), and cannot be combined with --dbg-stats", det.TagMarker)
		}
	}
	if on["dbg-stats"] {
		if contains(dbg.Refuses, fl.Name) {
			return fmt.Errorf("--dbg-stats is not supported on the %s flavour (it has no room in its cave for the debug lines)", fl.Name)
		}
		if !r.dbgTag(tag, dbg.TagMarker, owner.TagMarker) {
			return fmt.Errorf("--dbg-stats builds need a tag ending in \"%s\" before the flavour suffix (e.g. t381d, t381dp)", dbg.TagMarker)
		}
	}
	return nil
}

// flavourTag is the tag of one flavour of an --all build: base, the dbg and owner markers, the flavour suffix.
func (r *Recipe) flavourTag(base string, fl *Flavour, owner, dbg, det bool) string {
	t := base
	if dbg {
		t += r.variant("dbg-stats").TagMarker
	}
	if det {
		t += r.variant("det-ctr").TagMarker
	}
	if owner {
		t += r.variant("owner-test").TagMarker
	}
	if fl.TagSuffix != "-" {
		t += fl.TagSuffix
	}
	return t
}

// ---------------------------------------------------------------------------------------------------------------
// the cave

// bootVA (#900, S5d of #889) is where the boot-only section H7BOOT sits: right after the cave, page aligned. 0: no such section. Only a --det-ctr build has one (the kernel
// switch, src/dev/boot_sec.c): the game's loader skips it (flags 5: writable, executable, not preloaded); src/dev/bootsec.c loads it with XeLoadSection, runs it, frees it.
func (sp *spec) bootVA() int64 {
	if contains(sp.defines, "DETCTR") {
		return sp.r.Image.Org + alignUp(sp.cave, 0x1000)
	}
	return 0
}

// assembleCave lays out the cave of one flavour, the single copy of the layout (the C module, then nasm over the
// wrapper): the cave bytes and the map text. tp is a per-run directory; nasm runs in it with relative file names, so
// the map header is the same in every run (h720-build wrote the temp directory's random name there).
func (sp *spec) assembleCave(ctx context.Context, tp string) (co *caveOut, err error) {
	cm := &cmodSpec{r: sp.r, tc: sp.tc, root: sp.root, defines: sp.defines, opt: sp.opt, flavour: sp.fl.Name, bootVA: sp.bootVA()}
	if _, err = cm.build(ctx, filepath.Join(tp, "gen"), sp.cave-sp.r.occOff(sp.defines)); err != nil {
		return nil, err
	}
	wrap := fmt.Sprintf("%%define BUILD_TAG '%s'\n%%define CAVE_SIZE 0x%x\n%%define CAVE_SIZE_REL 0x%x\n%s[map symbols out.map]\n%%include \"%s\"\n",
		sp.tag, sp.cave, sp.caveRel, sp.asm, sp.src)
	if err = os.WriteFile(filepath.Join(tp, "wrap.asm"), []byte(wrap), 0o644); err != nil {
		return nil, err
	}
	tps := filepath.ToSlash(tp) + "/"
	srcDir := filepath.ToSlash(filepath.Dir(sp.src)) + "/"
	// -l and -MD only write files next to the output: the bytes are the same with or without them
	if _, err = runTool(ctx, tp, sp.tc.prog("nasm"), "-f", "bin", "-I", tps, "-I", srcDir, "-l", "cave.lst", "-MD", "cave.d", "-o", "cave.bin", "wrap.asm"); err != nil {
		return nil, err
	}
	co = &caveOut{}
	if co.Cave, err = os.ReadFile(filepath.Join(tp, "cave.bin")); err != nil {
		return nil, err
	}
	mb, err := os.ReadFile(filepath.Join(tp, "out.map"))
	if err != nil {
		return nil, err
	}
	co.Map = string(mb)
	lst, err := os.ReadFile(filepath.Join(tp, "cave.lst"))
	if err != nil {
		return nil, err
	}
	end, ok := asmEnd(co.Map)
	if !ok {
		return nil, fmt.Errorf("the map has no asm_end: the isa scan cannot bound the asm part")
	}
	co.Simd = asmCodeChunks(string(lst), co.Cave, sp.r.Image.Org, end-sp.r.Image.Org)
	co.Deps = parseDepFile(sp.root, filepath.Join(tp, "cave.d"))
	return co, nil
}

// caveOut is what laying out one cave leaves: the bytes, the map, every asm instruction line with its bytes
// (asmCodeChunks; the isa check decodes their bytes) and the files nasm opened (-MD; the folders check reads them).
type caveOut struct {
	Cave       []byte
	Map        string
	Simd, Deps []byte
}

// asmEnd is the end of the asm part: the first map line "<hex> <hex> asm_end".
func asmEnd(m string) (int64, bool) {
	isHex := func(s string) bool {
		_, err := strconv.ParseUint(s, 16, 64)
		return s != "" && err == nil && !strings.HasPrefix(s, "+")
	}
	for _, l := range strings.Split(m, "\n") {
		w := strings.Fields(l)
		if len(w) == 3 && w[2] == "asm_end" && isHex(w[0]) && isHex(w[1]) {
			v, _ := strconv.ParseInt(w[0], 16, 64)
			return v, true
		}
	}
	return 0, false
}

// caveOver is the one overflow rule of the cave: the bytes used over the section size, or 0 when it fits.
func caveOver(rs, used int64) int64 {
	if used > rs {
		return used - rs
	}
	return 0
}

// fitLine is the line of `h7 cave`.
func fitLine(name string, cave, used int64) string {
	return fmt.Sprintf("cave %s: size 0x%x, used 0x%x, free %d B", name, cave, used, cave-used)
}

// caveFit is the cave of one flavour without the image: its size and the bytes used (C module + asm).
func (sp *spec) caveFit(ctx context.Context) (used int64, err error) {
	tp, err := os.MkdirTemp("", "h7-fit-")
	if err != nil {
		return 0, err
	}
	defer os.RemoveAll(tp)
	co, err := sp.assembleCave(ctx, tp)
	if err != nil {
		return 0, err
	}
	return int64(len(co.Cave)), nil
}

// ---------------------------------------------------------------------------------------------------------------
// the build

// artifacts are the bytes of one build: what the cache keeps.
type artifacts struct {
	Xbe, Map, Syms, Nm []byte // Nm is nil when `nm -n` failed
	NmFailed           bool   // that build is not cached
	CaveUsed, AsmUsed  int64
	OccSize, ImageEnd  int64
	CaveRS             int64 // the section size (the cave size, page rounded)
	VA, Raw            int64
	Boot               int64 // #900: the size of the boot-only section H7BOOT (page rounded; 0: none). Not resident: never part of CaveUsed
	// for the image checks of the gate (#749): the linked C module (isa), the asm SIMD lines (isa), the opened files (folders)
	Elf, Simd, Deps []byte
}

// caveOverflow is a cave that does not hold its flavour: the gate's cave check names it, the fix is D-arch-13.
type caveOverflow struct {
	flavour    string
	used, room int64
	over       int64
	what       string // "occ.bin too big" when the C module alone does not fit its room; else the whole cave
}

func (c *caveOverflow) Error() string {
	if c.what != "" {
		return fmt.Sprintf("%s: 0x%x > 0x%x (grow the cave: src/recipe/flavours.tsv)", c.what, c.used, c.room)
	}
	return fmt.Sprintf("cave overflow: 0x%x > 0x%x (over by %d bytes; D-arch-13: grow cave_o2/cave_o3 of %s in src/recipe/flavours.tsv, page aligned)", c.used, c.room, c.over, c.flavour)
}

// compile builds the artifacts of sp from the stock image.
func (sp *spec) compile(ctx context.Context, stock []byte) (*artifacts, error) {
	r := sp.r
	x, info, err := addSection(stock, ".cave", sp.cave, 7, sp.imageSize)
	if err != nil {
		return nil, err
	}
	if info.va != r.Image.Org {
		return nil, fmt.Errorf("cave VA 0x%x != ORG 0x%x", info.va, r.Image.Org)
	}
	x[r.Image.InitFlagsOff] &^= byte(r.Image.InitFlagsClear)
	hook := int(r.Image.TextRaw + r.Image.HookVA - r.Image.TextVA)
	if hook < 0 || hook+5 > len(x) || !bytes.Equal(x[hook:hook+5], r.Image.HookOrig) {
		return nil, fmt.Errorf("the stock bytes at the hook (0x%x) are not the expected CALL", r.Image.HookVA)
	}
	rel := uint32(int32(r.Image.Org - (r.Image.HookVA + 5)))
	x[hook+1], x[hook+2], x[hook+3], x[hook+4] = byte(rel), byte(rel>>8), byte(rel>>16), byte(rel>>24)
	if err := sp.patchSaves(x); err != nil {
		return nil, err
	}
	if err := applyBytePatches(x, &r.Image); err != nil {
		return nil, err
	}
	tp, err := os.MkdirTemp("", "h7-")
	if err != nil {
		return nil, err
	}
	defer os.RemoveAll(tp)
	co, err := sp.assembleCave(ctx, tp)
	if err != nil {
		return nil, err
	}
	cave, mapText := co.Cave, co.Map
	asmUsed := int64(0)
	if e, ok := asmEnd(mapText); ok {
		asmUsed = e - r.Image.Org
	}
	used := int64(len(cave))
	if over := caveOver(info.rs, used); over > 0 {
		return nil, &caveOverflow{flavour: sp.fl.Name, used: used, room: info.rs, over: over}
	}
	copy(x[info.raw:], cave)
	var boot secInfo
	if sp.bootVA() != 0 { // the section after the cave, before H7KRNL
		bb, err := os.ReadFile(filepath.Join(tp, "gen", "boot.bin"))
		if err == nil {
			x, boot, err = addSection(x, "H7BOOT", int64(len(bb)), 5, sp.imageSize)
			copy(x[boot.raw:], bb)
		}
		if err == nil && boot.va != sp.bootVA() {
			err = fmt.Errorf("the boot section sits at 0x%x, the C link put it at 0x%x", boot.va, sp.bootVA())
		}
		if err != nil {
			return nil, err
		}
	}
	if sp.kern != nil {
		kb, _, err := sp.kern.findBytes()
		if err != nil {
			return nil, err
		}
		if x, _, err = addKernel(x, kb, sp.imageSize); err != nil {
			return nil, err
		}
	}
	gdir := filepath.Join(tp, "gen")
	a := &artifacts{Xbe: x, Map: []byte(mapText), Simd: co.Simd, Deps: co.Deps, CaveUsed: used, AsmUsed: asmUsed, ImageEnd: info.va + info.vs, CaveRS: info.rs, VA: info.va, Raw: info.raw, Boot: boot.vs}
	if a.Syms, err = os.ReadFile(filepath.Join(gdir, "occ_syms.inc")); err != nil {
		return nil, err
	}
	if a.Elf, err = os.ReadFile(filepath.Join(gdir, "occ.elf")); err != nil {
		return nil, err
	}
	a.Deps = joinDeps(a.Deps, cDeps(sp.root, gdir))
	if nm, err := runTool(ctx, "", sp.tc.prog("nm"), "-n", filepath.ToSlash(filepath.Join(gdir, "occ.elf"))); err == nil {
		a.Nm = []byte(nm)
	} else if ctx.Err() != nil {
		return nil, ctx.Err()
	} else {
		a.NmFailed = true
	}
	st, err := os.Stat(filepath.Join(gdir, "occ.bin"))
	if err != nil {
		return nil, err
	}
	a.OccSize = st.Size()
	return a, nil
}

// gitState is the one git snapshot of a build.
type gitState struct {
	commit, describe, treeID string
	why                      string // why the tree is dirty ("" = clean)
	warn                     string
	untrackedSrc             bool
}

var trackedDirs = []string{"src", "gate", "tools", "tests", "docs"}

func gitLine(ctx context.Context, root string, args ...string) (string, bool) {
	b, err := gitIn(ctx, root, args...)
	if err != nil {
		return "", false
	}
	return strings.TrimRight(string(b), "\r\n "), true
}

// snapshot reads the git state: the commit, the description, the tree id of src/, and the dirty-tree rule (#452):
// tracked changes under the five directories make the tree dirty; untracked files do not, but one under src/ warns.
func (sp *spec) snapshot(ctx context.Context) *gitState {
	g := &gitState{}
	var ok bool
	if g.commit, ok = gitLine(ctx, sp.root, "rev-parse", "HEAD"); !ok {
		g.why = "not a git repo"
		return g
	}
	g.describe, _ = gitLine(ctx, sp.root, "describe", "--always", "--dirty")
	g.treeID, _ = gitLine(ctx, sp.root, "rev-parse", "HEAD:src")
	st, err := gitIn(ctx, sp.root, append([]string{"status", "--porcelain", "--"}, trackedDirs...)...)
	if err != nil {
		g.why = err.Error()
		return g
	}
	var tracked, untracked []string
	for _, l := range strings.Split(strings.ReplaceAll(string(st), "\r\n", "\n"), "\n") {
		if len(l) <= 3 {
			continue
		}
		if p, ok := strings.CutPrefix(l, "?? "); ok {
			if strings.HasPrefix(strings.Trim(p, `"`), "src/") {
				untracked = append(untracked, p)
			}
		} else if !strings.HasPrefix(l, "!! ") {
			tracked = append(tracked, l)
		}
	}
	// anything ignored or untracked under src/ may change the build without changing the tree id: no cache
	if ig, err := gitIn(ctx, sp.root, "status", "--ignored", "--porcelain", "--", "src"); err != nil || strings.TrimSpace(string(ig)) != "" {
		g.untrackedSrc = true
	}
	if len(untracked) > 0 {
		g.untrackedSrc = true
		g.warn = "WARN: untracked file(s) under src/ (invisible to the gate's diff until `git add`):\n" + strings.Join(untracked, "\n")
	}
	switch {
	case len(tracked) > 0:
		g.why = fmt.Sprintf("working tree is dirty: %d tracked file(s) changed and uncommitted under %s/ in %s: the builds and the gate judge HEAD, so this is not what is checked. Fix: `git add -A && git commit`, then re-run (untracked scratch files are fine).\n%s",
			len(tracked), strings.Join(trackedDirs, "/, "), sp.root, strings.Join(tracked, "\n"))
	default:
		if _, err := gitIn(ctx, sp.root, "ls-files", "--error-unmatch", "--", sp.src); err != nil {
			g.why = fmt.Sprintf("--src %s is not a tracked file of this repo", sp.src)
		}
	}
	return g
}

// buildOne builds one spec and installs its outputs; messages go to w.
func (sp *spec) buildOne(ctx context.Context, a *buildArgs, w io.Writer) error {
	g := sp.snapshot(ctx)
	if g.warn != "" {
		fmt.Fprintln(w, g.warn)
	}
	dirty := g.why != ""
	if dirty && a.dirty {
		fmt.Fprintln(w, "WARN: --dirty: building from a dirty tree or outside git (local experiment, never deploy it)")
	}
	if dirty && !a.dirty {
		return refused{fmt.Errorf("refusing to build: %s\ncommit first, or pass --dirty for a local experiment (never deploy it)", g.why)}
	}
	bdir := sp.root + "/builds"
	if err := os.MkdirAll(bdir, 0o755); err != nil {
		return err
	}
	out := absSlash(bdir + "/" + sp.tag + ".xbe")
	if a.out != "" {
		out = absSlash(a.out)
	}
	stem := strings.TrimSuffix(out, filepath.Ext(out))
	exts := []string{"map", "syms", "nm", "json", "xbe"}
	finals := make([]string, len(exts))
	var hit []string
	for i, e := range exts {
		finals[i] = stem + "." + e
		if e == "xbe" {
			finals[i] = out
		}
		if _, err := os.Stat(finals[i]); err == nil {
			hit = append(hit, finals[i])
		}
	}
	if len(hit) > 0 && !a.force {
		return refused{fmt.Errorf("refusing to overwrite %s: tags are never reused (--force to overwrite)", strings.Join(hit, ", "))}
	}
	stock, err := os.ReadFile(stockXBEPath(sp.root))
	if err != nil {
		return err
	}
	baseSHA := sha256hex(stock)
	if baseSHA != sp.r.Image.StockSHA {
		return fmt.Errorf("base xbe is not stock NTSC 1.0 (sha256 %s)", baseSHA)
	}
	tools, err := sp.toolVersions(ctx)
	if err != nil {
		return err
	}
	var arts *artifacts
	cache := openCache()
	var key string
	useCache := cache != nil && !a.noCache && !dirty && !g.untrackedSrc && !sp.srcGiven && g.treeID != ""
	if useCache {
		key = sp.cacheKey(g.treeID, baseSHA, tools)
		arts = cache.get(key)
	}
	cached := arts != nil
	if arts == nil {
		if arts, err = sp.compile(ctx, stock); err != nil {
			return err
		}
		if arts.NmFailed {
			fmt.Fprintln(w, "WARN: nm failed, no .nm written")
		} else if useCache {
			cache.put(key, arts)
		}
	}
	fmt.Fprintf(w, "optimization -%s; image end 0x%x\n", sp.opt, arts.ImageEnd)
	outSHA := sha256hex(arts.Xbe)
	man := sp.manifest(a, g, dirty, tools, baseSHA, outSHA, out, arts)
	files := [][]byte{arts.Map, arts.Syms, arts.Nm, []byte(prettyJSON(man) + "\n"), arts.Xbe}
	if err := install(files, finals); err != nil {
		return err
	}
	via := ""
	if cached {
		via = " (cached)"
	}
	fmt.Fprintf(w, "commit %s%s\n", orNone(g.commit), map[bool]string{true: " (DIRTY)", false: ""}[dirty])
	fmt.Fprintf(w, "%s  sha256 %s%s\n", out, outSHA, via)
	fmt.Fprintf(w, "cave 0x%x/0x%x bytes used (%.1f%%), VA 0x%x file 0x%x\n", arts.CaveUsed, arts.CaveRS, 100*float64(arts.CaveUsed)/float64(arts.CaveRS), arts.VA, arts.Raw)
	off := sp.r.occOff(sp.defines)
	fmt.Fprintf(w, "asm part 0x%x of OCC_OFF 0x%x (0x%x free); C module 0x%x (0x%x free to the cave end)\n",
		arts.AsmUsed, off, off-arts.AsmUsed, arts.OccSize, arts.CaveRS-off-arts.OccSize)
	if arts.Boot != 0 {
		fmt.Fprintf(w, "boot-only section H7BOOT: 0x%x bytes at VA 0x%x (loaded for the boot, freed after); resident: the cave, 0x%x bytes used\n", arts.Boot, sp.bootVA(), arts.CaveUsed)
	}
	if !a.noMap {
		sp.mapAfterBuild(ctx, w, stem, dirty, a.out != "")
	}
	return nil
}

func orNone(s string) string {
	if s == "" {
		return "None"
	}
	return s
}

func sha256hex(b []byte) string {
	h := sha256.Sum256(b)
	return hex.EncodeToString(h[:])
}

// toolVersions are the first lines of nasm -v, gcc --version and ld --version (the manifest and the cache key).
type toolVersions struct{ nasm, gcc, ld, bins string }

var versionMemo sync.Map // *toolchain -> *toolVersions

func (sp *spec) toolVersions(ctx context.Context) (*toolVersions, error) {
	if v, ok := versionMemo.Load(sp.tc); ok {
		return v.(*toolVersions), nil
	}
	var v toolVersions
	var err error
	if v.nasm, err = sp.tc.firstLine(ctx, "nasm", "-v"); err != nil {
		return nil, err
	}
	if v.gcc, err = sp.tc.firstLine(ctx, "cc", "--version"); err != nil {
		return nil, err
	}
	if v.ld, err = sp.tc.firstLine(ctx, "ld", "--version"); err != nil {
		return nil, err
	}
	v.bins = binSHA(sp.tc.prog("nasm")) + " " + binSHA(sp.tc.prog("cc")) + " " + binSHA(sp.tc.prog("ld"))
	versionMemo.Store(sp.tc, &v)
	return &v, nil
}

// manifest is the .json next to the xbe: the keys and their order are h720-build's.
func (sp *spec) manifest(a *buildArgs, g *gitState, dirty bool, tv *toolVersions, baseSHA, outSHA, out string, ar *artifacts) obj {
	f := sp.fl
	opt := func(s string) any {
		if s == "" {
			return nil
		}
		return s
	}
	return obj{
		{"tag", sp.tag}, {"commit", opt(g.commit)}, {"describe", opt(g.describe)}, {"dirty", dirty},
		{"flags", obj{
			{"playtest", sp.on["playtest"]}, {"dev", f.Name == "dev"}, {"owner_test", sp.ownerTest}, {"dbg_stats", sp.dbgStats}, {"det_ctr", sp.detCtr},
			{"flavour", f.Name}, {"cave_size", fmt.Sprintf("0x%x", sp.cave)}, {"image_size", sp.imageSize}, {"opt", sp.opt},
			{"src", sp.src}, {"out", out}, {"force", a.force}, {"allow_dirty", a.dirty},
		}},
		{"toolchain", obj{{"nasm", tv.nasm}, {"gcc", tv.gcc}, {"ld", tv.ld}}},
		{"base_sha256", baseSHA}, {"xbe_sha256", outSHA},
		{"cave_used", ar.CaveUsed}, {"asm_used", ar.AsmUsed}, {"cave_size", ar.CaveRS}, {"occ_size", ar.OccSize},
		{"image_end", ar.ImageEnd}, {"built_utc", time.Now().UTC().Format("2006-01-02T15:04:05Z")},
	}
}

// prettyJSON is Python's json.dumps(v, indent=2).
func prettyJSON(v any) string {
	var b bytes.Buffer
	pretty(&b, v, 0)
	return b.String()
}

func pretty(b *bytes.Buffer, v any, depth int) {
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
	case obj:
		if len(x) == 0 {
			b.WriteString("{}")
			return
		}
		b.WriteByte('{')
		for i, e := range x {
			if i > 0 {
				b.WriteByte(',')
			}
			pad(depth + 1)
			jsonStr(b, e.k)
			b.WriteString(": ")
			pretty(b, e.v, depth+1)
		}
		pad(depth)
		b.WriteByte('}')
	default:
		panic(fmt.Sprintf("prettyJSON %T", v))
	}
}

// install writes each output next to its target as <final>.<pid>.part, then renames them into place in order (the
// xbe last). A nil file is not made; a stale companion of an older build (--force) is removed.
func install(files [][]byte, finals []string) error {
	parts := make([]string, len(finals))
	defer func() {
		for _, p := range parts {
			if p != "" {
				os.Remove(p)
			}
		}
	}()
	for i, f := range finals {
		if files[i] == nil {
			continue
		}
		parts[i] = f + "." + strconv.Itoa(os.Getpid()) + ".part"
		if err := os.WriteFile(parts[i], files[i], 0o644); err != nil {
			return err
		}
	}
	for i, f := range finals {
		if files[i] != nil {
			os.Remove(f) // Windows cannot rename over an existing file
			if err := os.Rename(parts[i], f); err != nil {
				return err
			}
			parts[i] = ""
		} else if _, err := os.Stat(f); err == nil {
			os.Remove(f)
		}
	}
	return nil
}

// caveRS is the size of the .cave section: the cave size rounded up to a page, which is what compile checks the bytes against.
func (sp *spec) caveRS() int64 { return alignUp(sp.cave, 0x1000) }

// savesOn says whether this build keeps the saves in the game folder (#778): its C defines hold the image.tsv saves_define (SAVES_FOLDER).
// The switch is the define in src/recipe/flavours.tsv: on for dev; release and playtest stay off until the import of the old saves exists (S3, S4 of #772).
func (sp *spec) savesOn() bool {
	if sp.r.Image.SavesDefine == "" {
		return false
	}
	for _, d := range sp.defines {
		if d == sp.r.Image.SavesDefine {
			return true
		}
	}
	return false
}

// patchSaves skips the stock title-data mapping in the image x when the build keeps the saves in the game folder: the call at saves_va (XapiInitProcess,
// before the mod's first code) becomes `add esp, 8; xor eax, eax`. It checks the stock bytes first; a build without the switch leaves the image alone.
func (sp *spec) patchSaves(x []byte) error {
	if !sp.savesOn() {
		return nil
	}
	im := sp.r.Image
	at := int(im.TextRaw + im.SavesVA - im.TextVA)
	if at < 0 || at+len(im.SavesOrig) > len(x) || !bytes.Equal(x[at:at+len(im.SavesOrig)], im.SavesOrig) {
		return fmt.Errorf("the stock bytes at 0x%x (the title-data mapping call) are not the expected CALL", im.SavesVA)
	}
	copy(x[at:], im.SavesNew)
	return nil
}
