package main

import (
	"bytes"
	"cmp"
	"context"
	"crypto/sha256"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"slices"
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
	noMap           bool // a throwaway build: no code map
	flavour         string
	// playtest/dev are the h720-build switches, accepted as aliases of --flavour
	all, playtest, dev, ownerTest, dbgStats, detCtr, covBranch bool
	rate, opt, dbg, covFiles                                   string
	optSet                                                     bool
	tag, out, src, caveSize                                    string
	caveSet, dirty, force, noCache                             bool
	timeout                                                    int  // seconds, 0 = none
	noKernel                                                   bool // any flavour: no H7KRNL section and no pin in the cave (a build without the local kernel bytes)
}

// spec is one resolved build: a flavour at an optimization level with its variants, tag, cave and tools.
type spec struct {
	r                                     *Recipe
	tc                                    *toolchain
	root                                  string // absolute, forward slashes
	fl                                    *Flavour
	on                                    map[string]bool
	tag, opt                              string
	defines, dbg, covFiles                []string
	asm                                   string
	cave, caveRel                         int64  // caveRel: the release cave at this level, CAVE_SIZE_REL in the asm
	src                                   string // the asm entry, absolute, forward slashes
	srcGiven, ownerTest, dbgStats, detCtr bool
	kern                                  *kernelPin // the kernel pin of the checkout (nil: none pinned, or --no-kernel): its image goes in as the section H7KRNL
}

// absSlash is os.path.abspath with forward slashes.
var fp = filepath.Join

func absSlash(p string) string {
	a, _ := filepath.Abs(p) // "" on error: keep p
	return filepath.ToSlash(cmp.Or(a, p))
}

// resolveFlavours resolves all recipe flavours with baseTag and optional shared toolchain.
func resolveFlavours(r *Recipe, a *buildArgs, root, baseTag string, tc *toolchain) ([]*spec, error) {
	specs := make([]*spec, len(r.Flavours))
	for i, f := range r.Flavours {
		b := *a
		b.flavour = f.Name
		sp, err := resolve(&b, r, root, f.Name, r.flavourTag(baseTag, &f, false, false, false))
		if err != nil {
			return nil, ef("%s: %w", f.Name, err)
		}
		if tc != nil {
			sp.tc = tc
		}
		specs[i] = sp
	}
	return specs, nil
}

// resolveRoot returns the absolute checkout and the loaded recipe.
func resolveRoot(a *buildArgs) (string, *Recipe, error) {
	root := a.root
	if root == "" {
		var err error
		if root, err = os.Getwd(); err != nil {
			return "", nil, err
		}
	}
	root = absSlash(root)
	r, err := LoadRecipe(cmp.Or(a.recipeDir, fp(root, "src", "recipe")))
	return root, r, err
}

// resolve turns the arguments into the spec of one flavour. tag is the full tag of this build.
func resolve(a *buildArgs, r *Recipe, root, flavour, tag string) (*spec, error) {
	tc := newToolchain(r, os.LookupEnv)
	fl, on, err := r.switches(infoArgs{flavour: flavour, playtest: a.playtest && !a.all, dev: a.dev && !a.all, ownerTest: a.ownerTest, dbgStats: a.dbgStats, detCtr: a.detCtr})
	if err != nil {
		return nil, err
	}
	opt := a.opt
	if !a.optSet {
		opt = strings.TrimPrefix(tc.copt, "-")
	}
	if !slices.Contains(r.OptLevels, opt) {
		return nil, ef("unsupported optimization %s (use --opt %s)", opt, optList(r.OptLevels))
	}
	if tag, err = r.optTag(tag, opt, a.optSet || opt != "O2"); err == nil {
		err = r.checkTag(tag, fl, on)
	}
	if err != nil {
		return nil, err
	}
	if a.rate != "" {
		i := slices.IndexFunc(r.Variants, func(v Variant) bool { return v.Env == "H720_RATE" })
		if i < 0 {
			return nil, ef("--rate: src/recipe/variants.tsv has no rating variant")
		}
		if rv := r.Variants[i]; !slices.Contains(rv.Values, a.rate) {
			return nil, ef("--rate %s: not a lever (%s)", a.rate, strings.Join(rv.Values, ", "))
		} else if !on["owner-test"] || !on["playtest"] {
			return nil, ef("--rate is for owner-test playtest or dev builds: a rating build (#330)")
		}
	}
	env := func(k string) string {
		if k == "H720_RATE" {
			return a.rate
		}
		return ""
	}
	if a.dbg != "" && fl.Name != "dev" {
		return nil, ef("--dbg is a dev-flavour option (--dev)")
	}
	dbg, err := parseDbgProbes(a.dbg)
	if err != nil {
		return nil, err
	}
	if (a.covBranch || a.covFiles != "") && fl.Name != "dev" {
		return nil, ef("--cov-branch/--cov-files are dev-flavour options (--dev)")
	}
	var covFiles []string
	if a.covBranch || a.covFiles != "" {
		for _, f := range strings.Split(a.covFiles, ",") {
			if f = strings.TrimSpace(filepath.ToSlash(f)); f != "" {
				covFiles = append(covFiles, f)
			}
		}
		if len(covFiles) == 0 {
			return nil, ef("--cov-branch requires --cov-files a.c,b.c")
		}
	}
	sp := &spec{r: r, tc: tc, root: root, fl: fl, on: on, tag: tag, opt: opt, ownerTest: a.ownerTest, dbgStats: a.dbgStats, detCtr: a.detCtr, dbg: dbg, covFiles: covFiles, defines: append(r.cDefines(fl, on, env), dbg...), asm: r.asmDefines(fl, on, env)}
	if len(covFiles) > 0 {
		sp.defines = append(sp.defines, "DEV_COV_BRANCH")
	}
	if !a.noKernel {
		if sp.kern, err = loadKernelPin(root); err != nil {
			return nil, err
		}
		if sp.kern != nil {
			sp.kern = sp.kern.forFlavour(fl.Name)
			sp.defines = append(sp.defines, sp.kern.defines()...) // release vs dev/playtest kernel pin (src/dev/boot_sec.c, src/dev/kread.c)
		}
	}
	sp.cave = r.caveSize(fl, opt)
	if a.caveSet {
		v, ok := pyInt0(a.caveSize)
		if !ok {
			return nil, ef("--cave-size: invalid %s", a.caveSize)
		}
		sp.cave = v
	}
	sp.caveRel = r.caveSize(&r.Flavours[0], opt)
	sp.src = absSlash(fp(root, "src", "halo720.asm"))
	if a.src != "" {
		sp.srcGiven, sp.src = true, absSlash(a.src)
		if st, err := os.Stat(sp.src); err == nil && st.IsDir() {
			for _, c := range []string{"/halo720.asm", "/src/halo720.asm"} {
				if fileExists(sp.src + c) {
					sp.src += c
					break
				}
			}
		}
	}
	return sp, nil
}

func parseDbgProbes(s string) (out []string, _ error) {
	const all = "arena,d3d,flight,memguard,nv2a,stack"
	if s == "" {
		return
	}
	if s == "all" {
		s = all
	}
	for _, p := range strings.Split(s, ",") {
		if !strings.Contains(","+all+",", ","+p+",") {
			return nil, ef("--dbg: unknown probe %q", p)
		}
		out = append(out, "H7_DBG_"+strings.ToUpper(p))
	}
	slices.Sort(out)
	return slices.Compact(out), nil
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

// hasTagMarker checks marker before an optional owner marker, flavour suffix and level suffix.
func (r *Recipe) hasTagMarker(tag, marker string, owner, needHead bool) bool {
	fs, ls := []string{""}, []string{""}
	for _, f := range r.Flavours {
		if f.TagSuffix != "-" {
			fs = append(fs, f.TagSuffix)
		}
	}
	for _, l := range r.OptLevels {
		ls = append(ls, "-"+strings.ToLower(l))
	}
	for _, f := range fs {
		for _, l := range ls {
			if head, ok := strings.CutSuffix(tag, f+l); ok {
				if owner {
					head = strings.TrimSuffix(head, r.variant("owner-test").TagMarker)
				}
				if h, ok := strings.CutSuffix(head, marker); ok && (!needHead || h != "") && !strings.HasSuffix(h, "-") {
					return true
				}
			}
		}
	}
	return false
}

// checkTag is the tag and flavour rules of tools/build.py, in its order.
func (r *Recipe) checkTag(tag string, fl *Flavour, on map[string]bool) error {
	dev := fl.Name == "dev"
	owner, dbg := r.variant("owner-test"), r.variant("dbg-stats")
	if strings.Contains(tag, "dev") != dev {
		if dev {
			return ef("--dev builds are agent-only: the tag must contain \"dev\" (e.g. v2.15-dev1)")
		}
		return ef("the tag contains \"dev\", reserved for --dev builds (agent-only, never shipped)")
	}
	if on["owner-test"] {
		if !requiresMet(*owner, on) {
			return ef("--owner-test is a dev-flavour option (--playtest or --dev): never release")
		}
		if !r.hasTagMarker(tag, owner.TagMarker, false, false) {
			return ef("--owner-test builds need a tag ending in \"%s\" before the flavour suffix (e.g. t215co, t215cop)", owner.TagMarker)
		}
	}
	if on["det-ctr"] {
		det := r.variant("det-ctr")
		if !requiresMet(*det, on) {
			return ef("--det-ctr is a dev-flavour option (--dev): the detail counters of GEAA and the culler (#779)")
		}
		if on["dbg-stats"] || !r.hasTagMarker(tag, det.TagMarker, on["owner-test"], true) {
			return ef("--det-ctr builds need a tag ending in \"%s\" before the flavour suffix (e.g. t779cdev, t779codev), and cannot be combined with --dbg-stats", det.TagMarker)
		}
	}
	if on["dbg-stats"] {
		if slices.Contains(dbg.Refuses, fl.Name) {
			return ef("--dbg-stats is not supported on the %s flavour (it has no room in its cave for the debug lines)", fl.Name)
		}
		if !r.hasTagMarker(tag, dbg.TagMarker, true, true) {
			return ef("--dbg-stats builds need a tag ending in \"%s\" before the flavour suffix (e.g. t381d, t381dp)", dbg.TagMarker)
		}
	}
	return nil
}

// flavourTag is the tag of one flavour of an --all build: base, the dbg and owner markers, the flavour suffix.
func (r *Recipe) flavourTag(t string, fl *Flavour, owner, dbg, det bool) string {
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

// bootVA (#900, #889 S5e) is where the boot-only section H7BOOT sits: right after the cave, page aligned (every flavour;
// the kernel switch, src/dev/boot_sec.c): the game's loader skips it (flags 5: writable, executable, not preloaded); src/dev/bootsec.c loads it with XeLoadSection, runs it, frees it.
func (sp *spec) bootVA() int64 { return sp.r.Image.Org + alignUp(sp.cave, 0x1000) }

// assembleCave lays out the cave of one flavour, the single copy of the layout (the C module, then nasm over the
// wrapper): the cave bytes and the map text. tp is a per-run directory; nasm runs in it with relative file names, so
// the map header is the same in every run (h720-build wrote the temp directory's random name there).
func (sp *spec) assembleCave(ctx context.Context, tp string) (*caveOut, error) {
	off := sp.r.occOff(sp.defines)
	org := sp.r.Image.Org
	flavour := sp.fl.Name
	occMem, err := (&cmodSpec{r: sp.r, tc: sp.tc, root: sp.root, defines: sp.defines, opt: sp.opt, flavour: flavour, bootVA: sp.bootVA(), covFiles: sp.covFiles}).build(ctx, fp(tp, "gen"), sp.cave-off) // virtual size incl. the NOLOAD C .bss; occ.bin is only its initialized prefix
	if err != nil {
		return nil, err
	}
	if err = os.WriteFile(fp(tp, "wrap.asm"), fmt.Appendf(nil, "%%define BUILD_TAG '%s'\n%%define CAVE_SIZE 0x%x\n%%define CAVE_SIZE_REL 0x%x\n%s[map symbols out.map]\n%%include \"%s\"\n", sp.tag, sp.cave, sp.caveRel, sp.asm, sp.src), 0o644); err != nil {
		return nil, err
	}
	// -l and -MD only write files next to the output: the bytes are the same with or without them
	if _, err = runTool(ctx, tp, sp.tc.prog("nasm"), "-f", "bin", "-I", filepath.ToSlash(tp)+"/", "-I", filepath.ToSlash(filepath.Dir(sp.src))+"/", "-l", "cave.lst", "-MD", "cave.d", "-o", "cave.bin", "wrap.asm"); err != nil {
		return nil, err
	}
	var bs [3][]byte
	for i, name := range []string{"cave.bin", "out.map", "cave.lst"} {
		if bs[i], err = os.ReadFile(fp(tp, name)); err != nil {
			return nil, err
		}
	}
	m := string(bs[1])
	nasm := newFacts(nil, "", "", m).Map
	end, ok := nasm.sym("asm_end")
	if !ok {
		return nil, ef("the map has no asm_end: the isa scan cannot bound the asm part")
	}
	raw := caveRawSize(bs[0], sp.caveRS())
	used := max(int64(len(bs[0])), off+occMem) // virtual RAM used: cave.bin may not carry the C .bss tail
	if err := caveBssCheck(flavour, org, off+occMem, raw, nasm); err != nil {
		return nil, err
	}
	return &caveOut{
		Cave: bs[0], Map: m, Nasm: nasm,
		Simd:    asmCodeChunks(string(bs[2]), bs[0], org, end-org),
		Deps:    parseDepFile(sp.root, fp(tp, "cave.d")),
		AsmUsed: end - org, Raw: raw, Used: used,
	}, nil
}

// caveBssCheck enforces #843 spec 3.4: neither the C module end nor RawSize may reach asm_bss_start.
func caveBssCheck(fl string, org, occEnd, raw int64, m nasmMap) error {
	if bss, ok := m.sym("asm_bss_start"); ok && max(occEnd, raw) > bss-org {
		return &caveOverflow{flavour: fl, used: max(occEnd, raw), room: bss - org, what: "cave overlaps asm_bss_start"}
	}
	return nil
}

// caveOut is what laying out one cave leaves: the bytes, the map, every asm instruction line with its bytes
// (asmCodeChunks; the isa check decodes their bytes) and the files nasm opened (-MD; the folders check reads them).
type caveOut struct {
	Cave               []byte
	Map                string
	Nasm               nasmMap
	Simd, Deps         []byte
	AsmUsed, Raw, Used int64 // Used: the virtual cave bytes, the max of cave.bin and OCC_OFF + the C module's size incl. its NOLOAD .bss
}

// caveOver is the one overflow rule of the cave: the bytes used over the virtual section size, or 0 when it fits.
func caveOver(vs, used int64) int64 { return max(0, used-vs) }

// caveRawSize is the .cave RawSize (#843): the last non-zero byte, page-rounded, clamped to [0x1000, vs], so
// trailing zero pages are virtual only and not written to the file.
func caveRawSize(cave []byte, vs int64) int64 {
	return min(vs, max(0x1000, alignUp(int64(len(bytes.TrimRight(cave, "\x00"))), 0x1000)))
}

// fitLine is the line of `h7 cave`.
func fitLine(name string, cave, used int64) string {
	return xsp("cave %s: size 0x%x, used 0x%x, free %d B", name, cave, used, cave-used)
}

// caveFit is the cave of one flavour without the image: the virtual bytes used (C module incl. its .bss + asm).
func (sp *spec) caveFit(ctx context.Context) (int64, error) {
	tp, err := os.MkdirTemp("", "h7-fit-")
	if err != nil {
		return 0, err
	}
	defer os.RemoveAll(tp)
	co, err := sp.assembleCave(ctx, tp)
	if err != nil {
		return 0, err
	}
	return co.Used, nil
}

// ---------------------------------------------------------------------------------------------------------------
// the build

// artifacts are the bytes of one build: what the cache keeps.
type artifacts struct {
	Xbe, Map, Syms, Nm []byte // Nm is nil when `nm -n` failed
	NmFailed           bool   // that build is not cached
	// OccSize is len(occ.bin), the initialized prefix only (the C .bss is NOLOAD; CaveUsed counts it). CaveRS is the
	// virtual section size (the cave size, page rounded; RawSize may be smaller, #843). Boot is the size of the
	// boot-only section H7BOOT (#900, page rounded; 0: none), not resident: never part of CaveUsed.
	CaveUsed, AsmUsed, OccSize, ImageEnd, CaveRS, VA, Raw, Boot int64
	// for the image checks of the gate (#749): the linked C module (isa), the asm SIMD lines (isa), the opened files (folders)
	Elf, Simd, Deps []byte
}

// caveOverflow is a cave that does not hold its flavour: the gate's cave check names it, the fix is D-arch-13.
type caveOverflow struct {
	flavour    string
	used, room int64  // over by used - room
	what       string // "occ module too big" when the C module (incl. its .bss) alone does not fit its room; else the whole cave
}

func (c *caveOverflow) Error() string {
	if c.what != "" {
		return xsp("%s: 0x%x > 0x%x (grow the cave: src/recipe/flavours.tsv)", c.what, c.used, c.room)
	}
	return xsp("cave overflow: 0x%x > 0x%x (over by %d bytes; D-arch-13: grow cave_o2/cave_o3 of %s in src/recipe/flavours.tsv, page aligned)", c.used, c.room, c.used-c.room, c.flavour)
}

// compile builds the artifacts of sp from the stock image.
func (sp *spec) compile(ctx context.Context, stock []byte) (*artifacts, error) {
	r := sp.r
	// assemble first (#843): the .cave RawSize is the trimmed non-zero prefix, so the bytes decide it
	tp, err := os.MkdirTemp("", "h7-")
	if err != nil {
		return nil, err
	}
	defer os.RemoveAll(tp)
	co, err := sp.assembleCave(ctx, tp)
	if err != nil {
		return nil, err
	}
	used, vs := co.Used, alignUp(sp.cave, 0x1000)
	if caveOver(vs, used) > 0 {
		return nil, &caveOverflow{flavour: sp.fl.Name, used: used, room: vs}
	}
	x, info, err := addSectionRS(stock, ".cave", vs, co.Raw, 7)
	if err != nil {
		return nil, err
	}
	im := &r.Image
	if info.va != im.Org {
		return nil, ef("cave VA 0x%x != ORG 0x%x", info.va, im.Org)
	}
	x[im.InitFlagsOff] &^= byte(im.InitFlagsClear)
	hook := int(im.TextRaw + im.HookVA - im.TextVA)
	if hook < 0 || hook+5 > len(x) || !bytes.Equal(x[hook:hook+5], im.HookOrig) {
		return nil, ef("the stock bytes at the hook (0x%x) are not the expected CALL", im.HookVA)
	}
	copy(x[hook+1:], le32(uint32(int32(im.Org-(im.HookVA+5)))))
	if err = sp.patchSaves(x); err == nil && sp.savesOn() {
		err = patchCertTitle(x)
	}
	if err == nil {
		err = applyBytePatchesFor(x, im, sp.defines, co.Nasm)
	}
	if err == nil {
		copy(x[info.raw:info.raw+info.rs], co.Cave)
		err = extendKernelThunks(x, info, co.Nasm)
	}
	if err != nil {
		return nil, err
	}
	gdir := fp(tp, "gen")
	var boot secInfo
	if sp.bootVA() != 0 { // the section after the cave, before H7KRNL
		bb, err := os.ReadFile(fp(gdir, "boot.bin"))
		if err == nil {
			x, boot, err = addSection(x, "H7BOOT", int64(len(bb)), 5)
			copy(x[boot.raw:], bb)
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
		if x, _, err = addKernel(x, kb); err != nil {
			return nil, err
		}
	}
	elf := fp(gdir, "occ.elf")
	a := &artifacts{Xbe: x, Map: []byte(co.Map), Simd: co.Simd, Deps: co.Deps, CaveUsed: used, AsmUsed: co.AsmUsed, ImageEnd: info.va + info.vs, CaveRS: info.vs, VA: info.va, Raw: info.raw, Boot: boot.vs}
	if a.Syms, err = os.ReadFile(fp(gdir, "occ_syms.inc")); err == nil {
		a.Elf, err = os.ReadFile(elf)
	}
	if err != nil {
		return nil, err
	}
	a.Deps = joinDeps(a.Deps, cDeps(sp.root, gdir))
	if nm, err := runTool(ctx, "", sp.tc.prog("nm"), "-n", filepath.ToSlash(elf)); err == nil {
		a.Nm = []byte(nm)
	} else if ctx.Err() != nil {
		return nil, ctx.Err()
	} else {
		a.NmFailed = true
	}
	st, err := os.Stat(fp(gdir, "occ.bin"))
	if err != nil {
		return nil, err
	}
	a.OccSize = st.Size()
	return a, nil
}

// gitState is the one git snapshot of a build.
type gitState struct {
	commit, describe, treeID, why, warn string // why: why the tree is dirty ("" = clean)
	untrackedSrc                        bool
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
	root := sp.root
	g := &gitState{}
	var ok bool
	if g.commit, ok = gitLine(ctx, root, "rev-parse", "HEAD"); !ok {
		g.why = "not a git repo"
		return g
	}
	g.describe, _ = gitLine(ctx, root, "describe", "--always", "--dirty")
	g.treeID, _ = srcKey(ctx, root, "HEAD")
	st, err := gitIn(ctx, root, append([]string{"status", "--porcelain", "--"}, trackedDirs...)...)
	if err != nil {
		g.why = err.Error()
		return g
	}
	var tracked, untracked []string
	for _, l := range strings.Split(normNL(string(st)), "\n") {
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
	if ig, err := gitIn(ctx, root, "status", "--ignored", "--porcelain", "--", "src"); err != nil || trimS(ig) != "" {
		g.untrackedSrc = true
	}
	if len(untracked) > 0 {
		g.untrackedSrc = true
		g.warn = "WARN: untracked file(s) under src/ (invisible to the gate's diff until `git add`):\n" + strings.Join(untracked, "\n")
	}
	if len(tracked) > 0 {
		g.why = xsp("working tree is dirty: %d tracked file(s) changed and uncommitted under %s/ in %s: the builds and the gate judge HEAD, so this is not what is checked. Fix: `git add -A && git commit`, then re-run (untracked scratch files are fine).\n%s",
			len(tracked), strings.Join(trackedDirs, "/, "), root, strings.Join(tracked, "\n"))
	} else if _, err := gitIn(ctx, root, "ls-files", "--error-unmatch", "--", sp.src); err != nil {
		g.why = xsp("--src %s is not a tracked file of this repo", sp.src)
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
	if dirty {
		if !a.dirty {
			return refused{ef("refusing to build: %s\ncommit first, or pass --dirty for a local experiment (never deploy it)", g.why)}
		}
		fmt.Fprintln(w, "WARN: --dirty: building from a dirty tree or outside git (local experiment, never deploy it)")
	}
	if err := os.MkdirAll(sp.root+"/builds", 0o755); err != nil {
		return err
	}
	out := absSlash(cmp.Or(a.out, sp.root+"/builds/"+sp.tag+".xbe"))
	stem := strings.TrimSuffix(out, filepath.Ext(out))
	finals := []string{stem + ".map", stem + ".syms", stem + ".nm", stem + ".json", out}
	if len(sp.covFiles) > 0 {
		finals = append(finals, stem+".elf")
	}
	if !a.force {
		var hit []string
		for _, f := range finals {
			if fileExists(f) {
				hit = append(hit, f)
			}
		}
		if len(hit) > 0 {
			return refused{ef("refusing to overwrite %s: tags are never reused (--force to overwrite)", strings.Join(hit, ", "))}
		}
	}
	stock, err := os.ReadFile(stockXBEPath(sp.root))
	if err != nil {
		return err
	}
	baseSHA := sha256hex(stock)
	if baseSHA != sp.r.Image.StockSHA {
		return ef("base xbe is not stock NTSC 1.0 (sha256 %s)", baseSHA)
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
	if !cached {
		if arts, err = sp.compile(ctx, stock); err != nil {
			return err
		}
		if arts.NmFailed {
			fmt.Fprintln(w, "WARN: nm failed, no .nm written")
		} else if useCache {
			cache.put(key, arts)
		}
	}
	outSHA := sha256hex(arts.Xbe)
	blobs := [][]byte{arts.Map, arts.Syms, arts.Nm, []byte(prettyJSON(sp.manifest(a, g, dirty, tools, baseSHA, outSHA, out, arts)) + "\n"), arts.Xbe}
	if len(sp.covFiles) > 0 {
		blobs = append(blobs, arts.Elf)
	}
	if err := install(blobs, finals); err != nil {
		return err
	}
	off := sp.r.occOff(sp.defines)
	xfp(w, "optimization -%s; image end 0x%x\ncommit %s%s\n%s  sha256 %s%s\ncave 0x%x/0x%x bytes used (%.1f%%), VA 0x%x file 0x%x\nasm part 0x%x of OCC_OFF 0x%x (0x%x free); C module 0x%x (0x%x free to the cave end)\n",
		sp.opt, arts.ImageEnd, cmp.Or(g.commit, "None"), map[bool]string{true: " (DIRTY)"}[dirty], out, outSHA, map[bool]string{true: " (cached)"}[cached],
		arts.CaveUsed, arts.CaveRS, 100*float64(arts.CaveUsed)/float64(arts.CaveRS), arts.VA, arts.Raw,
		arts.AsmUsed, off, off-arts.AsmUsed, arts.OccSize, arts.CaveRS-arts.CaveUsed)
	if arts.Boot != 0 {
		xfp(w, "boot-only section H7BOOT: 0x%x bytes at VA 0x%x (loaded for the boot, freed after); resident: the cave, 0x%x bytes used\n", arts.Boot, sp.bootVA(), arts.CaveUsed)
	}
	if !a.noMap {
		sp.mapAfterBuild(ctx, w, stem, dirty, a.out != "")
	}
	return nil
}

func sha256hex(b []byte) string { return xsp("%x", sha256.Sum256(b)) }

// toolVersions are the first lines of nasm -v, gcc --version and ld --version (the manifest and the cache key).
type toolVersions struct{ nasm, gcc, ld, bins string }

var versionMemo sync.Map // *toolchain -> *toolVersions

func (sp *spec) toolVersions(ctx context.Context) (*toolVersions, error) {
	tc := sp.tc
	if v, ok := versionMemo.Load(tc); ok {
		return v.(*toolVersions), nil
	}
	var v toolVersions
	var err error
	if v.nasm, err = tc.firstLine(ctx, "nasm", "-v"); err == nil {
		v.gcc, err = tc.firstLine(ctx, "cc", "--version")
	}
	if err == nil {
		v.ld, err = tc.firstLine(ctx, "ld", "--version")
	}
	if err != nil {
		return nil, err
	}
	v.bins = binSHA(tc.prog("nasm")) + " " + binSHA(tc.prog("cc")) + " " + binSHA(tc.prog("ld"))
	versionMemo.Store(tc, &v)
	return &v, nil
}

// manifest is the .json next to the xbe: the keys and their order are h720-build's.
func (sp *spec) manifest(a *buildArgs, g *gitState, dirty bool, tv *toolVersions, baseSHA, outSHA, out string, ar *artifacts) obj {
	opt := func(s string) any {
		if s == "" {
			return nil
		}
		return s
	}
	flags := obj{
		{"playtest", sp.on["playtest"]}, {"dev", sp.fl.Name == "dev"}, {"owner_test", sp.ownerTest}, {"dbg_stats", sp.dbgStats}, {"det_ctr", sp.detCtr},
		{"flavour", sp.fl.Name}, {"cave_size", xsp("0x%x", sp.cave)}, {"image_size", "exact"}, {"opt", sp.opt},
		{"src", sp.src}, {"out", out}, {"force", a.force}, {"allow_dirty", a.dirty},
	}
	if len(sp.dbg) > 0 {
		flags = append(flags, obj{{"dbg", strings.Join(sp.dbg, ",")}}...)
	}
	if len(sp.covFiles) > 0 {
		flags = append(flags, obj{{"cov_files", strings.Join(sp.covFiles, ",")}}...)
	}
	return obj{
		{"tag", sp.tag}, {"commit", opt(g.commit)}, {"describe", opt(g.describe)}, {"dirty", dirty},
		{"flags", flags},
		{"toolchain", obj{{"nasm", tv.nasm}, {"gcc", tv.gcc}, {"ld", tv.ld}}},
		{"base_sha256", baseSHA}, {"xbe_sha256", outSHA},
		{"cave_used", ar.CaveUsed}, {"asm_used", ar.AsmUsed}, {"cave_size", ar.CaveRS}, {"occ_size", ar.OccSize},
		{"image_end", ar.ImageEnd}, {"built_utc", time.Now().UTC().Format("2006-01-02T15:04:05Z")},
	}
}

// prettyJSON is Python's json.dumps(v, indent=2).
func prettyJSON(v any) string {
	var b bytes.Buffer
	jsonFmt(&b, v, 0)
	return b.String()
}

// install writes each output next to its target as <final>.<pid>.part, then renames them into place in order (the
// xbe last). A nil file is not made; a stale companion of an older build (--force) is removed.
func install(files [][]byte, finals []string) error {
	parts := make([]string, len(finals))
	defer func() {
		for _, p := range parts { // Remove("") is a no-op error, ignored
			os.Remove(p)
		}
	}()
	for i, f := range finals {
		if files[i] == nil {
			continue
		}
		parts[i] = xsp("%s.%d.part", f, os.Getpid())
		if err := os.WriteFile(parts[i], files[i], 0o644); err != nil {
			return err
		}
	}
	for i, f := range finals {
		os.Remove(f) // Windows cannot rename over an existing file; a stale companion of an older build goes too
		if files[i] == nil {
			continue
		}
		if err := os.Rename(parts[i], f); err != nil {
			return err
		}
		parts[i] = ""
	}
	return nil
}

// caveRS is the size of the .cave section: the cave size rounded up to a page, which is what compile checks the bytes against.
func (sp *spec) caveRS() int64 { return alignUp(sp.cave, 0x1000) }

// savesOn says whether this build keeps the saves in the game folder (#778): its C defines hold the image.tsv saves_define (SAVES_FOLDER).
// The switch is the define in src/recipe/flavours.tsv: on for dev; release and playtest stay off until the import of the old saves exists (S3, S4 of #772).
func (sp *spec) savesOn() bool {
	return sp.r.Image.SavesDefine != "" && slices.Contains(sp.defines, sp.r.Image.SavesDefine)
}

// patchSaves skips the stock title-data mapping in the image x when the build keeps the saves in the game folder: the call at saves_va (XapiInitProcess,
// before the mod's first code) becomes `add esp, 8; xor eax, eax`. It checks the stock bytes first; a build without the switch leaves the image alone.
func (sp *spec) patchSaves(x []byte) error {
	if !sp.savesOn() {
		return nil
	}
	im := sp.r.Image
	at := int(im.TextRaw + im.SavesVA - im.TextVA)
	if at < 0 || at > len(x) || !bytes.HasPrefix(x[at:], im.SavesOrig) {
		return ef("the stock bytes at 0x%x (the title-data mapping call) are not the expected CALL", im.SavesVA)
	}
	copy(x[at:], im.SavesNew)
	return nil
}
