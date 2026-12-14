package main

import (
	"context"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"time"
)

// pagecost (#808, D-arch-306): every 4 KB page of RAM the release build takes is measured on the BUILT release image,
// and growth needs a reason. The table (item, pages, delta against the release of main) is printed on every run.
//
// Items: cave:asm (the cave bytes before the C module: asm code and data, and the padding up to OCC_OFF), cave:c-module
// (the C module: code, constants, small data), buf:<symbol> (every static object of the C module of 4096 B or more,
// at its size: the bss and tables of the cave), kernel (the pinned kernel's image pages, from src/recipe/kernel.tsv
// once #806 puts it there; "no kernel pinned" until then).
//
// NOT measured here (they are not in the built output): buffers the code asks the kernel for at run time (the fb pool,
// SEAM's cache, the arena). They need a registry of their sizes; see the ticket (#808 QUESTION). Everything the cave
// holds, static buffers included, is counted.
//
// The list tools/h7/data/pagecost.tsv holds one line per item: item, pages, ticket, reason. The line is the ceiling of the
// item. An item without a line, above its line, or a line above what is measured (headroom would hide later growth) fails;
// a line whose item is gone is STALE and fails; growth against main needs the line to carry a ticket that the line of the
// merge base did not (a new decision for the growth). Release also fails when it holds a symbol of the probe and diagnostic
// list (tools/h7/data/pagecost_diag.tsv, D-arch-304): exact names or prefixes that only dev, playtest or a kernel test
// branch may have.

const (
	pagecostList   = "tools/h7/data/pagecost.tsv"
	pagecostDiag   = "tools/h7/data/pagecost_diag.tsv"
	pagecostKernel = "src/recipe/kernel.tsv"
	pcPage         = 4096
	pagecostAddr   = "tools/h7/data/pagecost_addr.tsv"
)

func init() {
	registerCheck(&Check{
		ID:     "pagecost",
		Short:  "the release build's pages of RAM (cave, static buffers, kernel) are measured, growth against main needs a line in pagecost.tsv, and no probe symbol is in release",
		Rule:   "D-arch-306, D-arch-304, #808",
		Inputs: []string{"src/**", pagecostList, pagecostDiag, buffersList, allocatorsFile, pagecostAddr, indirectList},
		Needs:  "build",
		Budget: 20 * time.Second,
		Run:    checkPagecost,
	})
}

// pcItem is one row of the page table.
type pcItem struct {
	Name  string
	Bytes int64
	Pages int
	Floor bool // part of it is not measured: the table says so
}

func pcPages(b int64) int { return int((b + pcPage - 1) / pcPage) }

// pcRow is one line of the list.
type pcRow struct {
	Item   string
	Pages  int
	Ticket string
	Why    string
	Line   int
}

var pcHex = regexp.MustCompile(`^[0-9A-Fa-f]{8}$`)
var pcTicket = regexp.MustCompile(`^#\d+$`)

func parsePcList(text string) (rows []pcRow, bad []Finding) {
	for i, line := range strings.Split(normNL(text), "\n") {
		if strings.TrimSpace(line) == "" || strings.HasPrefix(line, "#") {
			continue
		}
		f := strings.Split(line, "\t")
		fail := func(why string) {
			bad = append(bad, Finding{File: pagecostList, Line: i + 1, Rule: "pagecost", Msg: why + ": " + line,
				Fix: "write the line as item, pages, ticket (#N), reason (TAB separated; see the header)"})
		}
		if len(f) != 4 {
			fail(fmt.Sprintf("%d column(s), want 4", len(f)))
			continue
		}
		n, err := strconv.Atoi(f[1])
		switch {
		case f[0] == "" || err != nil || n < 0:
			fail("item or pages is wrong")
		case !pcTicket.MatchString(f[2]):
			fail("`" + f[2] + "` is not a ticket (#N)")
		case strings.TrimSpace(f[3]) == "":
			fail("the reason must be written")
		default:
			rows = append(rows, pcRow{f[0], n, f[2], f[3], i + 1})
		}
	}
	return rows, bad
}

// pcTable builds the items of one release image. objs are the sized objects of the C module (objdump -t); occSize is
// the C module's size, caveUsed the whole cave.
func pcTable(caveUsed, occSize int64, objs []dcSym, kernelPages int, rt []pcItem) []pcItem {
	items := append([]pcItem(nil), rt...)
	var bufBytes int64
	for _, o := range objs {
		if o.size >= pcPage {
			items = append(items, pcItem{Name: "buf:" + o.name, Bytes: o.size, Pages: pcPages(o.size)})
			bufBytes += o.size
		}
	}
	items = append(items, pcItem{Name: "cave:asm", Bytes: caveUsed - occSize, Pages: pcPages(caveUsed - occSize)})
	items = append(items, pcItem{Name: "cave:c-module", Bytes: occSize - bufBytes, Pages: pcPages(occSize - bufBytes)})
	if kernelPages > 0 {
		items = append(items, pcItem{Name: "kernel", Bytes: int64(kernelPages) * pcPage, Pages: kernelPages})
	}
	sort.SliceStable(items, func(i, j int) bool { return items[i].Name < items[j].Name })
	return items
}

func pcTotal(items []pcItem) (n int) {
	for _, it := range items {
		n += it.Pages
	}
	return n
}

func pcFind(items []pcItem, name string) (pcItem, bool) {
	for _, it := range items {
		if it.Name == name {
			return it, true
		}
	}
	return pcItem{}, false
}

// pcDiag is the diagnostic list: exact names and prefixes.
type pcDiag struct {
	Kind, Name, What string
}

func parsePcDiag(text string) (out []pcDiag, bad []Finding) {
	for i, line := range strings.Split(normNL(text), "\n") {
		if strings.TrimSpace(line) == "" || strings.HasPrefix(line, "#") {
			continue
		}
		f := strings.Split(line, "\t")
		if len(f) != 3 || (f[0] != "exact" && f[0] != "prefix") || f[1] == "" {
			bad = append(bad, Finding{File: pagecostDiag, Line: i + 1, Rule: "pagecost", Msg: "bad line: " + line, Fix: "write kind (exact|prefix), name, what (TAB separated)"})
			continue
		}
		out = append(out, pcDiag{f[0], f[1], f[2]})
	}
	return out, bad
}

// pcDiagHits is the set of names (nm of the C module, labels of the map) that match the diagnostic list.
func pcDiagHits(names []string, list []pcDiag) []string {
	seen := map[string]bool{}
	for _, n := range names {
		for _, d := range list {
			if d.Kind == "exact" && n == d.Name || d.Kind == "prefix" && strings.HasPrefix(n, d.Name) {
				seen[n] = true
			}
		}
	}
	var out []string
	for n := range seen {
		out = append(out, n)
	}
	sort.Strings(out)
	return out
}

// pcNames are the symbol names of a build: the C module's nm and the map's equates (OCC_x is the C symbol x).
func pcNames(nm, mp []byte) []string {
	seen := map[string]bool{}
	for _, l := range strings.Split(normNL(string(nm)), "\n") {
		if f := strings.Fields(l); len(f) == 3 {
			seen[f[2]] = true
		}
	}
	for _, l := range strings.Split(normNL(string(mp)), "\n") {
		if f := strings.Fields(l); len(f) == 2 && pcHex.MatchString(f[0]) {
			seen[strings.TrimPrefix(f[1], "OCC_")] = true
		}
	}
	var out []string
	for n := range seen {
		out = append(out, n)
	}
	sort.Strings(out)
	return out
}

type pcIn struct {
	head, base []pcItem
	hasBase    bool
	list       []pcRow
	baseList   []pcRow
	hasBaseLst bool
	bad        []Finding
	ticketOK   func(ticket string) string // "" = fine; else why not (nil: not checked)
}

func judgePagecost(in pcIn) []Finding {
	out := append([]Finding(nil), in.bad...)
	line := map[string]pcRow{}
	for _, r := range in.list {
		line[r.Item] = r
	}
	bl := map[string]pcRow{}
	for _, r := range in.baseList {
		bl[r.Item] = r
	}
	add := func(f Finding) { f.Rule = "pagecost"; out = append(out, f) }
	for _, it := range in.head {
		r, ok := line[it.Name]
		b, hadBase := pcFind(in.base, it.Name)
		grew := in.hasBase && it.Pages > b.Pages
		delta := ""
		if in.hasBase {
			delta = fmt.Sprintf(" (main: %d page(s))", b.Pages)
			if !hadBase {
				delta = " (not in main)"
			}
		}
		want := fmt.Sprintf("%s\t%d\t#TICKET\treason", it.Name, it.Pages)
		switch {
		case !ok:
			add(Finding{File: pagecostList, Msg: fmt.Sprintf("%s takes %d page(s)%s and has no line", it.Name, it.Pages, delta),
				Fix: "every page of release RAM is in the ledger; add the line `" + want + "` to " + pagecostList + " with the ticket and the reason, or remove the cost"})
		case it.Pages > r.Pages:
			add(Finding{File: pagecostList, Line: r.Line, Msg: fmt.Sprintf("%s takes %d page(s)%s, its line allows %d", it.Name, it.Pages, delta, r.Pages),
				Fix: "raise the line to the measured pages with a new ticket and the reason: `" + want + "`, or remove the cost"})
		case it.Pages < r.Pages:
			add(Finding{File: pagecostList, Line: r.Line, Msg: fmt.Sprintf("%s takes %d page(s)%s, its line allows %d: headroom would hide later growth", it.Name, it.Pages, delta, r.Pages),
				Fix: "lower the line to " + strconv.Itoa(it.Pages) + " page(s)"})
		case grew && in.hasBaseLst:
			if o, had := bl[it.Name]; had && o.Ticket == r.Ticket {
				add(Finding{File: pagecostList, Line: r.Line, Msg: fmt.Sprintf("%s grew from %d to %d page(s) and its line still carries ticket %s of the merge base", it.Name, b.Pages, it.Pages, r.Ticket),
					Fix: "growth needs the ticket and the reason of this change on the line"})
			} else if why := pcTicketWhy(in, r.Ticket); why != "" {
				add(Finding{File: pagecostList, Line: r.Line, Msg: fmt.Sprintf("%s grew from %d to %d page(s): %s", it.Name, b.Pages, it.Pages, why),
					Fix: "name the open ticket of this change on the line, and in a `Closes #N` or `Part of #N` line of a commit of the branch"})
			}
		}
	}
	for _, r := range in.list {
		if _, ok := pcFind(in.head, r.Item); !ok {
			add(Finding{File: pagecostList, Line: r.Line, Msg: fmt.Sprintf("STALE: %s (%d page(s), %s) is not in the release build any more", r.Item, r.Pages, r.Ticket),
				Fix: "delete that line from " + pagecostList})
		}
	}
	sort.SliceStable(out, func(i, j int) bool { return out[i].Msg < out[j].Msg })
	return out
}

// pcTicketWhy is "" when the ticket of a growth line is named by the branch (and open, when that could be asked).
func pcTicketWhy(in pcIn, ticket string) string {
	if in.ticketOK == nil {
		return ""
	}
	return in.ticketOK(ticket)
}

// pcDiagDerived are the symbols defined in src/dev and src/playtest and nowhere else: a release that holds one has
// diagnostic code in it (D-arch-304). files is path -> text of the commit's src/.
func pcDiagDerived(files map[string]string) map[string]string {
	dev, other := map[string]string{}, map[string]bool{}
	for p, txt := range files {
		isDev := strings.HasPrefix(p, "src/dev/") || strings.HasPrefix(p, "src/playtest/")
		var syms []*sxSym
		var globs []*sxGlob
		switch {
		case strings.HasSuffix(p, ".c"):
			syms, globs = sxCScanFile(p, txt)
		case strings.HasSuffix(p, ".asm"):
			syms, globs = sxAsmScanFile(p, txt)
		default:
			continue
		}
		for _, s := range syms {
			if isDev && (s.Exported || s.Kind == "label") {
				dev[s.Name] = p
			} else if !isDev {
				other[s.Name] = true
			}
		}
		for _, g := range globs {
			if g.Local {
				continue
			}
			if isDev && !g.IsStatic {
				dev[g.Name] = p
			} else if !isDev {
				other[g.Name] = true
			}
		}
	}
	for n := range other {
		delete(dev, n)
	}
	return dev
}

// pcPrint writes the table: one note per row, then the total, with the delta against main when it is known.
func pcPrint(e *Env, head, base []pcItem, hasBase bool, firstRT bool, kernel string) {
	if hasBase {
		e.Note("pagecost", "release pages (4 KB), delta against main:")
	} else {
		e.Note("pagecost", "release pages (4 KB), no build of main to compare:")
	}
	names := map[string]bool{}
	for _, it := range head {
		names[it.Name] = true
	}
	for _, it := range base {
		names[it.Name] = true
	}
	var ns []string
	for n := range names {
		ns = append(ns, n)
	}
	sort.Strings(ns)
	floors := 0
	for _, n := range ns {
		h, _ := pcFind(head, n)
		b, _ := pcFind(base, n)
		tag := ""
		if h.Floor {
			tag = "  FLOOR: part of it is not measured"
			floors++
		}
		if hasBase {
			e.Note("pagecost", "  %-40s %6d page(s) %9d B   %+d vs main%s", n, h.Pages, h.Bytes, h.Pages-b.Pages, tag)
		} else {
			e.Note("pagecost", "  %-40s %6d page(s) %9d B%s", n, h.Pages, h.Bytes, tag)
		}
	}
	tot := "  %-40s %6d page(s)  "
	if hasBase {
		e.Note("pagecost", tot+"           %+d vs main (%d)%s", "TOTAL", pcTotal(head), pcTotal(head)-pcTotal(base), pcTotal(base), map[bool]string{true: "; a FLOOR, the real total is higher", false: ""}[floors > 0])
	} else {
		e.Note("pagecost", tot+"%s", "TOTAL", pcTotal(head), map[bool]string{true: "; a FLOOR, the real total is higher", false: ""}[floors > 0])
	}
	if firstRT {
		e.Note("pagecost", "  FIRST MERGE of the run-time registry: main has no buffers.tsv, so the rt: rows are the baseline (counted as +0), not growth")
	}
	e.Note("pagecost", "  NOT in the table: requests past the fb pool go to the kernel (g_fbpool_kernel, a run-time counter); stock allocations (D3D, texture cache, XPhysicalAlloc by the game); kernel: %s", kernel)
}

// pcRead is the symbol table of the linked C module, and with wantDis its disassembly.
func pcRead(ctx context.Context, fb *flavBuild, wantDis bool) (symtab, dis string, err error) {
	if len(fb.A.Elf) == 0 {
		return "", "", fmt.Errorf("the cache entry holds no linked C module (rebuild with --no-cache)")
	}
	dir, err := os.MkdirTemp("", "h7-pagecost-")
	if err != nil {
		return "", "", err
	}
	defer os.RemoveAll(dir)
	elf := filepath.ToSlash(filepath.Join(dir, "occ.elf"))
	if err := os.WriteFile(elf, fb.A.Elf, 0o644); err != nil {
		return "", "", err
	}
	od := fb.sp.tc.prog("objdump")
	if symtab, err = runTool(ctx, "", od, "-t", elf); err != nil {
		return "", "", fmt.Errorf("objdump: %v", err)
	}
	if wantDis {
		if dis, err = runTool(ctx, "", od, "-d", "--no-show-raw-insn", elf); err != nil {
			return "", "", fmt.Errorf("objdump: %v", err)
		}
	}
	return symtab, dis, nil
}

// pcImage is everything read from one release image.
type pcImage struct {
	fb       *flavBuild
	objs     []dcSym
	sites    map[string]*pcSite
	indirect map[string]int
}

func pcLoad(ctx context.Context, st *buildStage, fb *flavBuild, al *allocList) (*pcImage, error) {
	symtab, dis, err := pcRead(ctx, fb, true)
	if err != nil {
		return nil, err
	}
	_, objs, _ := dcSymtab(symtab)
	im := &pcImage{fb: fb, objs: objs}
	im.sites, im.indirect = pcSitesC(dis, al)
	if end, ok := asmEnd(string(fb.A.Map)); ok {
		as, ai := pcSitesAsm(string(fb.A.Simd), string(fb.A.Map), st.Recipe.Image.Org, end, al)
		for k, v := range as {
			im.sites[k] = v
		}
		for k, v := range ai {
			im.indirect[k] = v
		}
	}
	return im, nil
}

// pcKernelPages reads the pinned kernel's page count from the kernel pin file (row `pages<TAB>N`); 0 when none is pinned.
func pcKernelPages(text string) (int, string) {
	for _, l := range strings.Split(normNL(text), "\n") {
		if f := strings.Split(l, "\t"); len(f) >= 2 && f[0] == "pages" {
			if n, err := strconv.Atoi(strings.TrimSpace(f[1])); err == nil && n > 0 {
				return n, fmt.Sprintf("%d page(s) pinned in %s", n, pagecostKernel)
			}
		}
	}
	return 0, pagecostKernel + " has no `pages` row: kernel pages not counted"
}

var pcClosesRe = regexp.MustCompile(`(?i)\b(?:closes|fixes|resolves|part of|refs)\s+#(\d+)`)

// pcBranchTickets are the tickets named by `Closes #N` / `Part of #N` lines of the commits since the merge base.
func pcBranchTickets(ctx context.Context, e *Env) map[string]bool {
	out, err := e.Git(ctx, "log", "--format=%B", e.MergeBase+"..HEAD")
	if err != nil {
		return nil
	}
	m := map[string]bool{}
	for _, x := range pcClosesRe.FindAllStringSubmatch(string(out), -1) {
		m["#"+x[1]] = true
	}
	return m
}

// pcTicketOpen asks GitHub whether a ticket is open (gh, 8 s): "" when it is; a reason when it is not, and unknown = true
// when gh cannot answer (missing, not signed in, offline).
func pcTicketOpen(ctx context.Context, ticket string) (why string, unknown bool) {
	gh, err := exec.LookPath("gh")
	if err != nil {
		return "", true
	}
	cx, cancel := context.WithTimeout(ctx, 8*time.Second)
	defer cancel()
	b, err := exec.CommandContext(cx, gh, "issue", "view", strings.TrimPrefix(ticket, "#"), "-R", "dust08-create/HaloCeHD", "--json", "state", "-q", ".state").Output()
	if err != nil {
		return "", true
	}
	if s := strings.TrimSpace(string(b)); s != "OPEN" {
		return "ticket " + ticket + " is " + strings.ToLower(s) + ", not open", false
	}
	return "", false
}

func checkPagecost(ctx context.Context, e *Env) ([]Finding, error) {
	st, err := needStage(e)
	if err != nil {
		return nil, err
	}
	rel := st.head("release")
	if rel == nil || rel.A == nil {
		return nil, nil // the release did not build: the build and cave checks say so
	}
	t, err := treeOf(ctx, e)
	if err != nil {
		return nil, err
	}
	for _, fb := range st.Head {
		how := "cold (built now)"
		if fb.Cached {
			how = "cached"
		}
		e.Note("pagecost", "build %s: %s, %.1f s", fb.Name, how, fb.Wall.Seconds())
	}
	if st.Base != nil {
		e.Note("pagecost", "build main release: %s", st.Base.how())
	}
	kp, kernel := 0, "no kernel pinned ("+pagecostKernel+" does not exist yet, #806)"
	if t.set[pagecostKernel] {
		txt, err := t.Text(ctx, pagecostKernel)
		if err != nil {
			return nil, err
		}
		kp, kernel = pcKernelPages(txt)
	}
	text := func(p string) string {
		if !t.set[p] {
			return ""
		}
		s, _ := t.Text(ctx, p)
		return s
	}
	al, err := parseAllocators(text(allocatorsFile) + "\n" + text(pagecostAddr))
	if err != nil {
		return nil, err
	}
	head, err := pcLoad(ctx, st, rel, al)
	if err != nil {
		return nil, fmt.Errorf("release: %v", err)
	}
	// the sources the sizes name (def:, arena:) and the diagnostic set: every file of src/
	srcPaths := t.Under("src", ".c", ".h", ".asm", ".inc")
	if err := t.Prefetch(ctx, srcPaths); err != nil {
		return nil, err
	}
	srcFile := func(p string) (string, bool) {
		if !t.set[p] {
			return "", false
		}
		s, err := t.Text(ctx, p)
		return s, err == nil
	}
	var out []Finding
	var rows []pcBuf
	var rt []pcItem
	if t.set[buffersList] {
		var bad []Finding
		rows, bad = parsePcBuffers(text(buffersList))
		out = append(out, bad...)
		var bad2 []Finding
		rt, bad2 = pcBufItems(rows, &pcCtx{objs: head.objs, mapText: string(rel.A.Map), sites: head.sites, file: srcFile})
		out = append(out, bad2...)
	}
	out = append(out, judgePcSites(head.sites, rows)...)
	headItems := pcTable(rel.A.CaveUsed, rel.A.OccSize, head.objs, kp, rt)

	// main's image: the merge base's build, or this one when src/ is the same tree; the registry and the ledgers are
	// read at the merge base either way
	bfb := st.Base
	if st.SameTree {
		bfb = rel
	}
	var baseItems []pcItem
	var baseInd map[string]int
	hasBase, firstRT := false, false
	if bfb != nil && bfb.Err == nil && bfb.A != nil {
		bi := head
		if bfb != rel {
			if bi, err = pcLoad(ctx, st, bfb, al); err != nil {
				e.Note("pagecost", "main's release cannot be read (%v): no delta", err)
				bi = nil
			}
		}
		if bi != nil {
			var brt []pcItem
			if bt, ok, err := mergeBaseText(ctx, e, buffersList); err == nil && ok {
				br, _ := parsePcBuffers(bt)
				brt, _ = pcBufItems(br, &pcCtx{objs: bi.objs, mapText: string(bfb.A.Map), sites: bi.sites, file: srcFile})
			} else if err == nil {
				brt, firstRT = rt, true // main has no registry: this PR's rt: rows are the baseline
			}
			bk := kp
			if bt, ok, err := mergeBaseText(ctx, e, pagecostKernel); err == nil && ok {
				bk, _ = pcKernelPages(bt)
			} else if err == nil {
				bk = 0
			}
			baseItems = pcTable(bfb.A.CaveUsed, bfb.A.OccSize, bi.objs, bk, brt)
			baseInd, hasBase = bi.indirect, true
		}
	} else {
		e.Note("pagecost", "no build of main: no delta")
	}
	pcPrint(e, headItems, baseItems, hasBase, firstRT, kernel)
	e.pages.Store(&[2][]pcItem{headItems, baseItems})

	in := pcIn{head: headItems, base: baseItems, hasBase: hasBase}
	in.list, in.bad = parsePcList(text(pagecostList))
	if bt, ok, err := mergeBaseText(ctx, e, pagecostList); err != nil {
		return nil, err
	} else if ok {
		in.hasBaseLst = true
		in.baseList, _ = parsePcList(bt)
	}
	if named := pcBranchTickets(ctx, e); named != nil && e.MergeBase != "" {
		in.ticketOK = func(tk string) string {
			if !named[tk] {
				return "ticket " + tk + " is not named by a `Closes #N` or `Part of #N` line of a commit of this branch"
			}
			why, unknown := pcTicketOpen(ctx, tk)
			if unknown {
				if e.Mode == ModeGate {
					return "gh could not say whether ticket " + tk + " is open (gh missing, not signed in or offline); the gate needs the answer"
				}
				e.Note("pagecost", "gh could not say whether ticket %s is open: not checked (the gate fails on this)", tk)
			}
			return why
		}
	}
	out = append(out, judgePagecost(in)...)

	// indirect calls and jumps: growth against main needs a line
	if hasBase {
		ir, ibad := parsePcIndirect(text(indirectList))
		out = append(out, ibad...)
		var br []pcIndRow
		if bt, ok, err := mergeBaseText(ctx, e, indirectList); err == nil && ok {
			br, _ = parsePcIndirect(bt)
		}
		tot, btot := 0, 0
		for _, n := range head.indirect {
			tot += n
		}
		for _, n := range baseInd {
			btot += n
		}
		e.Note("pagecost", "indirect call/jump(s) in the release image: %d in %d function(s) (main %d): an allocator behind a pointer cannot be followed", tot, len(head.indirect), btot)
		out = append(out, pcIndirectJudge(head.indirect, baseInd, true, ir, br)...)
	}

	// probe and diagnostic symbols: those defined only in src/dev and src/playtest, and the backstop list
	files := map[string]string{}
	for _, p := range srcPaths {
		if s, ok := srcFile(p); ok {
			files[p] = s
		}
	}
	derived := pcDiagDerived(files)
	dl, dbad := parsePcDiag(text(pagecostDiag))
	out = append(out, dbad...)
	names := pcNames(rel.A.Nm, rel.A.Map)
	var hits []string
	for _, n := range names {
		if p, ok := derived[n]; ok {
			hits = append(hits, n+" ("+p+")")
		}
	}
	hits = append(hits, pcDiagHits(names, dl)...)
	e.Note("pagecost", "diagnostic symbols: %d defined only in src/dev and src/playtest, %d in the backstop list; the release holds %d", len(derived), len(dl), len(hits))
	if len(hits) > 0 {
		sort.Strings(hits)
		if len(hits) > 12 {
			hits = append(hits[:12], fmt.Sprintf("... %d more", len(hits)-12))
		}
		out = append(out, Finding{Rule: "pagecost", Msg: "the release build holds probe or diagnostic symbol(s): " + strings.Join(hits, " "),
			Fix: "D-arch-304: put them behind the playtest or dev flavour (src/dev, src/playtest) or delete them; the backstop list is " + pagecostDiag})
	}
	return out, nil
}
