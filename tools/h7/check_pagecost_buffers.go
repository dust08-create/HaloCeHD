package main

import (
	"fmt"
	"regexp"
	"sort"
	"strconv"
	"strings"
)

// The registry of the run-time buffers (#808, tools/h7/data/buffers.tsv): the memory the release build asks the kernel
// for at run time is not in the built image, so each buffer has a row; the check finds the allocation sites in the built
// image (check_pagecost_sites.go) and requires that every one is named by a row and that every site a row names still
// exists. A row counts in the page table as `rt:<name>`.
//
// Columns: name, site (the functions that allocate it: a C function or asm:<label>, comma separated), size, flavours
// (comma separated: release, playtest, dev, and `floor` = part of it is not measured: the table says so), ticket, reason.
//
// The size is never typed as a number (the build and the source say it, so a changed constant changes the row): a sum
// (+) of products (*) of
//
//	imm:SITE        the size immediate of every allocator call of that site in the built image (the last push before the
//	                call); a call whose size is not an immediate is left out and the row becomes a floor
//	sym:NAME        the size of a static object of the C module (objdump)
//	equ:NAME        an equate or label of the map (OCC_NAME, or NAME of the asm)
//	def:PATH:NAME   a #define of that file (C) or equ / %define (asm), evaluated for the release (an #ifdef of a
//	                diagnostic switch is off, an #ifndef is on)
//	arena:          the gpu arena at the largest mode of src/asm/30_res_modes.asm and the largest ar_qbpp
//	a number        only for a factor with no name (a count of 2)
//
// 0 (imm: of a site with no call that keeps memory is an error; a literal 0) = the site keeps no memory.

const buffersList = "tools/h7/data/buffers.tsv"

type pcBuf struct {
	Name     string
	Sites    []string
	Size     string
	Release  bool
	Floor    bool
	Ticket   string
	Why      string
	Line     int
	Flavours string
}

func parsePcBuffers(text string) (rows []pcBuf, bad []Finding) {
	seen := map[string]bool{}
	for i, line := range strings.Split(normNL(text), "\n") {
		if strings.TrimSpace(line) == "" || strings.HasPrefix(line, "#") {
			continue
		}
		f := strings.Split(line, "\t")
		fail := func(why string) {
			bad = append(bad, Finding{File: buffersList, Line: i + 1, Rule: "pagecost", Msg: why + ": " + line,
				Fix: "write the line as name, site, size, flavours, ticket (#N), reason (TAB separated; see the header)"})
		}
		if len(f) != 6 {
			fail(fmt.Sprintf("%d column(s), want 6", len(f)))
			continue
		}
		b := pcBuf{Name: f[0], Size: f[2], Ticket: f[4], Why: f[5], Line: i + 1, Flavours: f[3]}
		for _, s := range strings.Split(f[1], ",") {
			if s = strings.TrimSpace(s); s != "" {
				b.Sites = append(b.Sites, s)
			}
		}
		okFl := f[3] != ""
		for _, fl := range strings.Split(f[3], ",") {
			switch fl {
			case "release":
				b.Release = true
			case "floor":
				b.Floor = true
			case "playtest", "dev":
			default:
				okFl = false
			}
		}
		switch {
		case b.Name == "" || seen[b.Name]:
			fail("name is empty or twice")
		case len(b.Sites) == 0:
			fail("a buffer needs at least one allocation site")
		case !okFl:
			fail("flavours is a comma list of release, playtest, dev, floor")
		case !pcTicket.MatchString(b.Ticket) || strings.TrimSpace(b.Why) == "":
			fail("ticket (#N) and reason must be written")
		default:
			seen[b.Name] = true
			rows = append(rows, b)
		}
	}
	return rows, bad
}

// pcCtx is what a size can be read from.
type pcCtx struct {
	objs    []dcSym
	mapText string
	sites   map[string]*pcSite
	file    func(path string) (string, bool) // the source of the commit
}

var pcNum = regexp.MustCompile(`^(0x[0-9A-Fa-f]+|\d+)$`)

// pcSz is a resolved size; Floor: some of it is not measured.
type pcSz struct {
	Bytes int64
	Floor bool
}

func (c *pcCtx) factor(term string) (pcSz, error) {
	term = strings.TrimSpace(term)
	switch {
	case pcNum.MatchString(term):
		n, err := strconv.ParseInt(term, 0, 64)
		return pcSz{n, false}, err
	case strings.HasPrefix(term, "sym:"):
		for _, o := range c.objs {
			if o.name == term[4:] {
				return pcSz{o.size, false}, nil
			}
		}
		return pcSz{}, fmt.Errorf("no static object %s in the C module", term[4:])
	case strings.HasPrefix(term, "equ:"):
		for _, l := range strings.Split(normNL(c.mapText), "\n") {
			if f := strings.Fields(l); len(f) == 2 && pcHex.MatchString(f[0]) && (f[1] == "OCC_"+term[4:] || f[1] == term[4:]) {
				n, _ := strconv.ParseInt(f[0], 16, 64)
				return pcSz{n, false}, nil
			}
		}
		return pcSz{}, fmt.Errorf("no equate %s in the map", term[4:])
	case strings.HasPrefix(term, "imm:"):
		s := c.sites[term[4:]]
		if s == nil {
			return pcSz{}, fmt.Errorf("%s is not an allocation site of the built image", term[4:])
		}
		var r pcSz
		for _, cs := range s.Sizes {
			if cs.Known {
				r.Bytes += cs.Imm
			} else {
				r.Floor = true
			}
		}
		if r.Bytes == 0 && !r.Floor {
			return pcSz{}, fmt.Errorf("%s: no allocator call with a size immediate", term[4:])
		}
		return r, nil
	case strings.HasPrefix(term, "def:"):
		i := strings.LastIndex(term, ":")
		path, name := term[4:i], term[i+1:]
		txt, ok := c.file(path)
		if !ok {
			return pcSz{}, fmt.Errorf("no file %s", path)
		}
		n, err := pcDefValue(txt, name)
		return pcSz{n, false}, err
	case term == "arena:":
		n, err := pcArena(c.file)
		return pcSz{n, false}, err
	}
	return pcSz{}, fmt.Errorf("`%s` is not a number, imm:, sym:, equ:, def: or arena:", term)
}

func (c *pcCtx) size(expr string) (pcSz, error) {
	var total pcSz
	for _, sum := range strings.Split(expr, "+") {
		prod := pcSz{1, false}
		for _, t := range strings.Split(sum, "*") {
			f, err := c.factor(t)
			if err != nil {
				return pcSz{}, err
			}
			prod.Bytes *= f.Bytes
			prod.Floor = prod.Floor || f.Floor
		}
		total.Bytes += prod.Bytes
		total.Floor = total.Floor || prod.Floor
	}
	return total, nil
}

// ---- #define values ----

var (
	pcDefC   = regexp.MustCompile(`^\s*#\s*define\s+([A-Za-z_]\w*)\s+(.*?)\s*$`)
	pcDefAsm = regexp.MustCompile(`^\s*([A-Za-z_@$?.][\w@$?#~.]*)\s+equ\s+(.*?)\s*$`)
	pcDefPct = regexp.MustCompile(`^\s*%define\s+([A-Za-z_]\w*)\s+(.*?)\s*$`)
	pcCond   = regexp.MustCompile(`^\s*#\s*(ifdef|ifndef|if|else|elif|endif)\b\s*(.*)$`)
)

// pcDefs reads the definitions of a file as the release sees them: `#ifdef X` is off (release defines no switch), `#ifndef X`
// is on, an `#if` expression is taken as on; the last active definition of a name wins.
func pcDefs(text string) map[string]string {
	defs := map[string]string{}
	type cs struct{ active, taken bool }
	var st []cs
	on := func() bool {
		for _, c := range st {
			if !c.active {
				return false
			}
		}
		return true
	}
	for _, ln := range strings.Split(normNL(text), "\n") {
		ln, _, _ = strings.Cut(ln, "//")
		if i := strings.Index(ln, "/*"); i >= 0 {
			if j := strings.Index(ln[i:], "*/"); j >= 0 {
				ln = ln[:i] + ln[i+j+2:]
			}
		}
		if m := pcCond.FindStringSubmatch(ln); m != nil {
			switch m[1] {
			case "ifdef":
				st = append(st, cs{false, false})
			case "ifndef", "if":
				st = append(st, cs{true, true})
			case "else", "elif":
				if len(st) > 0 {
					top := &st[len(st)-1]
					top.active = !top.taken
					top.taken = true
				}
			case "endif":
				if len(st) > 0 {
					st = st[:len(st)-1]
				}
			}
			continue
		}
		if !on() {
			continue
		}
		for _, re := range []*regexp.Regexp{pcDefC, pcDefAsm, pcDefPct} {
			if m := re.FindStringSubmatch(ln); m != nil {
				v, _, _ := strings.Cut(m[2], ";")
				defs[m[1]] = strings.TrimSpace(v)
				break
			}
		}
	}
	return defs
}

type pcExpr struct {
	s    string
	i    int
	defs map[string]string
	deep int
}

func pcDefValue(text, name string) (int64, error) {
	defs := pcDefs(text)
	v, ok := defs[name]
	if !ok {
		return 0, fmt.Errorf("no #define or equ %s", name)
	}
	e := &pcExpr{s: v, defs: defs}
	n, err := e.or()
	if err == nil {
		e.ws()
		if e.i != len(e.s) {
			err = fmt.Errorf("%s = `%s`: cannot evaluate past `%s`", name, v, e.s[e.i:])
		}
	}
	return n, err
}

func (e *pcExpr) ws() {
	for e.i < len(e.s) && (e.s[e.i] == ' ' || e.s[e.i] == '\t') {
		e.i++
	}
}
func (e *pcExpr) peek(op string) bool {
	e.ws()
	return strings.HasPrefix(e.s[e.i:], op)
}
func (e *pcExpr) or() (int64, error) {
	a, err := e.shift()
	for err == nil && e.peek("|") && !e.peek("||") {
		e.i++
		var b int64
		if b, err = e.shift(); err == nil {
			a |= b
		}
	}
	return a, err
}
func (e *pcExpr) shift() (int64, error) {
	a, err := e.add()
	for err == nil && (e.peek("<<") || e.peek(">>")) {
		l := e.peek("<<")
		e.i += 2
		var b int64
		if b, err = e.add(); err == nil {
			if l {
				a <<= uint(b)
			} else {
				a >>= uint(b)
			}
		}
	}
	return a, err
}
func (e *pcExpr) add() (int64, error) {
	a, err := e.mul()
	for err == nil && (e.peek("+") || e.peek("-")) {
		plus := e.peek("+")
		e.i++
		var b int64
		if b, err = e.mul(); err == nil {
			if plus {
				a += b
			} else {
				a -= b
			}
		}
	}
	return a, err
}
func (e *pcExpr) mul() (int64, error) {
	a, err := e.atom()
	for err == nil && (e.peek("*") || e.peek("/")) {
		m := e.peek("*")
		e.i++
		var b int64
		if b, err = e.atom(); err == nil {
			if m {
				a *= b
			} else if b != 0 {
				a /= b
			}
		}
	}
	return a, err
}

var pcTok = regexp.MustCompile(`^(0[xX][0-9A-Fa-f]+|\d+)[uUlL]*`)

func (e *pcExpr) atom() (int64, error) {
	e.ws()
	rest := e.s[e.i:]
	switch {
	case strings.HasPrefix(rest, "("):
		e.i++
		n, err := e.or()
		if err != nil {
			return 0, err
		}
		if !e.peek(")") {
			return 0, fmt.Errorf("`)` missing in `%s`", e.s)
		}
		e.i++
		return n, nil
	case pcTok.MatchString(rest):
		m := pcTok.FindStringSubmatch(rest)
		e.i += len(pcTok.FindString(rest))
		return strconv.ParseInt(m[1], 0, 64)
	}
	id := dcAsmIdent.FindString(rest)
	if id == "" || !strings.HasPrefix(rest, id) {
		return 0, fmt.Errorf("cannot evaluate `%s`", rest)
	}
	v, ok := e.defs[id]
	if !ok || e.deep > 20 {
		return 0, fmt.Errorf("`%s` is not defined in the file", id)
	}
	e.i += len(id)
	sub := &pcExpr{s: v, defs: e.defs, deep: e.deep + 1}
	n, err := sub.or()
	if err == nil && sub.i != len(sub.s) {
		err = fmt.Errorf("cannot evaluate `%s`", v)
	}
	return n, err
}

// pcArena is the gpu arena (src/gpu_arena.c: need = page(qp * qh) + page(AR_R6_BYTES)) at the largest mode of the mode
// table and the largest quarter format of ar_qbpp.
func pcArena(file func(string) (string, bool)) (int64, error) {
	ga, ok := file("src/gpu_arena.c")
	if !ok {
		return 0, fmt.Errorf("no src/gpu_arena.c")
	}
	modes, ok := file("src/asm/30_res_modes.asm")
	if !ok {
		return 0, fmt.Errorf("no src/asm/30_res_modes.asm")
	}
	r6, err := pcDefValue(ga, "AR_R6_BYTES")
	if err != nil {
		return 0, err
	}
	qbm := regexp.MustCompile(`ar_qbpp\[3\]\s*=\s*\{([^}]*)\}`).FindStringSubmatch(ga)
	if qbm == nil {
		return 0, fmt.Errorf("no ar_qbpp initializer in src/gpu_arena.c")
	}
	var qb int64
	for _, x := range strings.Split(qbm[1], ",") {
		if m := pcTok.FindStringSubmatch(strings.TrimSpace(x)); m != nil {
			n, _ := strconv.ParseInt(m[1], 0, 64)
			qb = max(qb, n)
		}
	}
	page := func(n int64) int64 { return (n + 0xFFF) &^ 0xFFF }
	row := regexp.MustCompile(`(?m)^\s*dd\s+(\d+),\s*(\d+),\s*0x[0-9A-Fa-f]+,`)
	var best int64
	for _, m := range row.FindAllStringSubmatch(modes, -1) {
		w, _ := strconv.ParseInt(m[1], 10, 64)
		h, _ := strconv.ParseInt(m[2], 10, 64)
		qw, qh := w>>1, h>>1
		qp := (qw*qb + 63) &^ 63
		best = max(best, page(qp*qh)+page(r6))
	}
	if best == 0 || qb == 0 {
		return 0, fmt.Errorf("no mode rows or no quarter format")
	}
	return best, nil
}

// pcBufItems are the rt: items of the rows that count in release.
func pcBufItems(rows []pcBuf, c *pcCtx) (items []pcItem, bad []Finding) {
	for _, r := range rows {
		if !r.Release {
			continue
		}
		sz, err := c.size(r.Size)
		if err != nil || sz.Bytes < 0 {
			why := "size is negative"
			if err != nil {
				why = err.Error()
			}
			bad = append(bad, Finding{File: buffersList, Line: r.Line, Rule: "pagecost", Msg: r.Name + ": " + why,
				Fix: "the size is imm:SITE, sym:NAME, equ:NAME, def:PATH:NAME or arena:, with + and *; see the header of " + buffersList})
			continue
		}
		if sz.Bytes == 0 && !sz.Floor {
			continue // a site that does not keep memory: it frees at once, or only looks up the export
		}
		items = append(items, pcItem{Name: "rt:" + r.Name, Bytes: sz.Bytes, Pages: pcPages(sz.Bytes), Floor: sz.Floor || r.Floor})
	}
	return items, bad
}

// judgePcSites: every site of the built release is named by a row, and every named site is one. Rows of other
// flavours alone do not cover a release site.
func judgePcSites(sites map[string]*pcSite, rows []pcBuf) []Finding {
	var out []Finding
	covered := map[string]bool{}
	for _, r := range rows {
		for _, s := range r.Sites {
			if r.Release {
				covered[s] = true
			}
		}
	}
	var names []string
	for s := range sites {
		names = append(names, s)
	}
	sort.Strings(names)
	for _, s := range names {
		if !covered[s] {
			out = append(out, Finding{File: buffersList, Rule: "pagecost", Msg: fmt.Sprintf("the release build allocates in %s (%s) and no buffer row names it", s, sites[s].Why),
				Fix: "add a row to " + buffersList + ": buffer name, site " + s + ", its size (imm:" + s + " when the size is an immediate), flavours release, ticket, reason; or remove the allocation"})
		}
	}
	for _, r := range rows {
		if !r.Release {
			continue
		}
		for _, s := range r.Sites {
			if _, ok := sites[s]; !ok {
				out = append(out, Finding{File: buffersList, Line: r.Line, Rule: "pagecost", Msg: fmt.Sprintf("STALE: %s names the site %s, which no longer allocates in the release build", r.Name, s),
					Fix: "remove the site from the row (and the row when it has none left)"})
			}
		}
	}
	return out
}

// pcIndirectJudge: the indirect calls and jumps per function may not grow against main without a line in indirect.tsv
// (function, count, ticket, reason); the line must carry a ticket the line of the merge base did not.
func pcIndirectJudge(head, base map[string]int, hasBase bool, rows, baseRows []pcIndRow) []Finding {
	var out []Finding
	if !hasBase {
		return nil
	}
	line := map[string]pcIndRow{}
	for _, r := range rows {
		line[r.Fn] = r
	}
	bl := map[string]pcIndRow{}
	for _, r := range baseRows {
		bl[r.Fn] = r
	}
	var fns []string
	for f := range head {
		fns = append(fns, f)
	}
	sort.Strings(fns)
	for _, f := range fns {
		h, b := head[f], base[f]
		if h <= b {
			continue
		}
		r, ok := line[f]
		switch {
		case !ok || r.Count < h:
			out = append(out, Finding{File: indirectList, Rule: "pagecost", Msg: fmt.Sprintf("%s holds %d indirect call(s) or jump(s) (main: %d): an allocator can hide behind a pointer", f, h, b),
				Fix: fmt.Sprintf("remove the indirect call, or add the line `%s\t%d\t#TICKET\treason` to %s", f, h, indirectList)})
		case bl[f].Ticket == r.Ticket && bl[f].Fn != "":
			out = append(out, Finding{File: indirectList, Line: r.Line, Rule: "pagecost", Msg: fmt.Sprintf("%s grew from %d to %d indirect call(s) and its line still carries ticket %s of the merge base", f, b, h, r.Ticket),
				Fix: "growth needs the ticket and the reason of this change on the line"})
		}
	}
	return out
}

const indirectList = "tools/h7/data/indirect.tsv"

type pcIndRow struct {
	Fn     string
	Count  int
	Ticket string
	Why    string
	Line   int
}

func parsePcIndirect(text string) (rows []pcIndRow, bad []Finding) {
	for i, line := range strings.Split(normNL(text), "\n") {
		if strings.TrimSpace(line) == "" || strings.HasPrefix(line, "#") {
			continue
		}
		f := strings.Split(line, "\t")
		n, err := 0, error(nil)
		if len(f) == 4 {
			n, err = strconv.Atoi(f[1])
		}
		if len(f) != 4 || err != nil || f[0] == "" || n < 0 || !pcTicket.MatchString(f[2]) || strings.TrimSpace(f[3]) == "" {
			bad = append(bad, Finding{File: indirectList, Line: i + 1, Rule: "pagecost", Msg: "bad line: " + line, Fix: "write function, count, ticket (#N), reason (TAB separated)"})
			continue
		}
		rows = append(rows, pcIndRow{f[0], n, f[2], f[3], i + 1})
	}
	return rows, bad
}
