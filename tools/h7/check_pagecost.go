package main

import (
	"context"
	"fmt"
	"os"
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
)

func init() {
	registerCheck(&Check{
		ID:     "pagecost",
		Short:  "the release build's pages of RAM (cave, static buffers, kernel) are measured, growth against main needs a line in pagecost.tsv, and no probe symbol is in release",
		Rule:   "D-arch-306, D-arch-304, #808",
		Inputs: []string{"src/**", pagecostList, pagecostDiag, buffersList, allocatorsFile},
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
			items = append(items, pcItem{"buf:" + o.name, o.size, pcPages(o.size)})
			bufBytes += o.size
		}
	}
	items = append(items, pcItem{"cave:asm", caveUsed - occSize, pcPages(caveUsed - occSize)})
	items = append(items, pcItem{"cave:c-module", occSize - bufBytes, pcPages(occSize - bufBytes)})
	if kernelPages > 0 {
		items = append(items, pcItem{"kernel", int64(kernelPages) * pcPage, kernelPages})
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

// pcPrint writes the table: one note per row, then the total, with the delta against main when it is known.
func pcPrint(e *Env, head, base []pcItem, hasBase bool, sameTree bool, kernel string) {
	e.Note("pagecost", "release pages (4 KB)%s:", map[bool]string{true: " vs main (same src/ tree)", false: ""}[sameTree && hasBase])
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
	for _, n := range ns {
		h, _ := pcFind(head, n)
		b, _ := pcFind(base, n)
		if hasBase {
			e.Note("pagecost", "  %-40s %5d page(s) %8d B   %+d vs main", n, h.Pages, h.Bytes, h.Pages-b.Pages)
		} else {
			e.Note("pagecost", "  %-40s %5d page(s) %8d B", n, h.Pages, h.Bytes)
		}
	}
	if hasBase {
		e.Note("pagecost", "  %-40s %5d page(s)            %+d vs main (%d)", "TOTAL", pcTotal(head), pcTotal(head)-pcTotal(base), pcTotal(base))
	} else {
		e.Note("pagecost", "  %-40s %5d page(s)            (no build of main to compare)", "TOTAL", pcTotal(head))
	}
	e.Note("pagecost", "  kernel: %s", kernel)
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

func pcObjects(ctx context.Context, fb *flavBuild) ([]dcSym, error) {
	symtab, _, err := pcRead(ctx, fb, false)
	if err != nil {
		return nil, err
	}
	_, data, _ := dcSymtab(symtab)
	return data, nil
}

// pcKernelPages reads the pinned kernel's page count from src/recipe/kernel.tsv (row `pages<TAB>N`); 0 when none is pinned.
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
	kp, kernel := 0, "no kernel pinned ("+pagecostKernel+" does not exist yet, #806)"
	if t.set[pagecostKernel] {
		txt, err := t.Text(ctx, pagecostKernel)
		if err != nil {
			return nil, err
		}
		kp, kernel = pcKernelPages(txt)
	}
	symtab, dis, err := pcRead(ctx, rel, true)
	if err != nil {
		return nil, fmt.Errorf("release: %v", err)
	}
	_, objs, _ := dcSymtab(symtab)
	// the run-time buffers: the registry, and the allocation sites of the built image it must cover
	var out []Finding
	var rows []pcBuf
	var rt []pcItem
	if t.set[buffersList] {
		txt, err := t.Text(ctx, buffersList)
		if err != nil {
			return nil, err
		}
		var bad []Finding
		rows, bad = parsePcBuffers(txt)
		out = append(out, bad...)
		var bad2 []Finding
		rt, bad2 = pcBufItems(rows, objs, string(rel.A.Map))
		out = append(out, bad2...)
	}
	atext := ""
	if t.set[allocatorsFile] {
		if atext, err = t.Text(ctx, allocatorsFile); err != nil {
			return nil, err
		}
	}
	al, err := parseAllocators(atext)
	if err != nil {
		return nil, err
	}
	sites := pcSitesC(dis, al)
	if end, ok := asmEnd(string(rel.A.Map)); ok {
		for k, v := range pcSitesAsm(string(rel.A.Simd), string(rel.A.Map), st.Recipe.Image.Org, end, al) {
			sites[k] = v
		}
	}
	out = append(out, judgePcSites(sites, rows)...)
	head := pcTable(rel.A.CaveUsed, rel.A.OccSize, objs, kp, rt)
	var base []pcItem
	hasBase := false
	// src/ is the same tree at the merge base: main's image is this image; the registry and the ledger still differ per commit
	bfb := st.Base
	if st.SameTree {
		bfb = rel
	}
	switch {
	case bfb != nil && bfb.Err == nil && bfb.A != nil:
		if bo, err := pcObjects(ctx, bfb); err != nil {
			e.Note("pagecost", "main's release has no object table (%v): no delta", err)
		} else {
			var brt []pcItem
			if bt, ok, err := mergeBaseText(ctx, e, buffersList); err == nil && ok {
				br, _ := parsePcBuffers(bt)
				brt, _ = pcBufItems(br, bo, string(bfb.A.Map))
			}
			// the kernel of main is not read: a change of the pin shows as growth of the kernel item only once kernel.tsv exists on both sides
			bk := kp
			if bt, ok, err := mergeBaseText(ctx, e, pagecostKernel); err == nil && ok {
				bk, _ = pcKernelPages(bt)
			} else if err == nil {
				bk = 0
			}
			base, hasBase = pcTable(bfb.A.CaveUsed, bfb.A.OccSize, bo, bk, brt), true
		}
	default:
		e.Note("pagecost", "no build of main: no delta")
	}
	pcPrint(e, head, base, hasBase, st.SameTree, kernel)

	in := pcIn{head: head, base: base, hasBase: hasBase}
	listText := ""
	if t.set[pagecostList] {
		if listText, err = t.Text(ctx, pagecostList); err != nil {
			return nil, err
		}
	}
	in.list, in.bad = parsePcList(listText)
	if bt, ok, err := mergeBaseText(ctx, e, pagecostList); err != nil {
		return nil, err
	} else if ok {
		in.hasBaseLst = true
		in.baseList, _ = parsePcList(bt)
	}
	out = append(out, judgePagecost(in)...)

	// the probe and diagnostic symbols
	dtext := ""
	if t.set[pagecostDiag] {
		if dtext, err = t.Text(ctx, pagecostDiag); err != nil {
			return nil, err
		}
	}
	dl, dbad := parsePcDiag(dtext)
	out = append(out, dbad...)
	if hits := pcDiagHits(pcNames(rel.A.Nm, rel.A.Map), dl); len(hits) > 0 {
		if len(hits) > 12 {
			hits = append(hits[:12], fmt.Sprintf("... %d more", len(hits)-12))
		}
		out = append(out, Finding{Rule: "pagecost", Msg: "the release build holds probe or diagnostic symbol(s): " + strings.Join(hits, " "),
			Fix: "D-arch-304: put them behind the playtest or dev flavour (src/dev, src/playtest) or delete them; the list is " + pagecostDiag})
	}
	return out, nil
}
