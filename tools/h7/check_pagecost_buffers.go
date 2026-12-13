package main

import (
	"fmt"
	"regexp"
	"sort"
	"strconv"
	"strings"
)

// The registry of the run-time buffers (#808, tools/h7/data/buffers.tsv): the memory the release build asks the kernel
// for at run time is not in the built image, so each buffer has a row with its largest simultaneous size; the check
// finds the allocation sites in the built image (check_pagecost_sites.go) and requires that every one is named by a row
// and that every site a row names still exists. A row counts in the page table as `rt:<name>`.
//
// Columns: name, site (the functions that allocate it: a C function or asm:<label>, comma separated), size, flavours
// (comma separated: release, playtest, dev; only a row with release counts here), ticket, reason. The size is bytes:
// a number (decimal or 0x), `sym:NAME` (the size of a static object of the C module), `equ:NAME` (the value of an OCC_
// equate of the map), or a product of those with `*`.

const buffersList = "tools/h7/data/buffers.tsv"

type pcBuf struct {
	Name     string
	Sites    []string
	Size     string
	Release  bool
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
			fail("flavours is a comma list of release, playtest, dev")
		case !pcTicket.MatchString(b.Ticket) || strings.TrimSpace(b.Why) == "":
			fail("ticket (#N) and reason must be written")
		default:
			seen[b.Name] = true
			rows = append(rows, b)
		}
	}
	return rows, bad
}

var pcNum = regexp.MustCompile(`^(0x[0-9A-Fa-f]+|\d+)$`)

// pcSize resolves a size expression against the static objects and the map's equates.
func pcSize(expr string, objs []dcSym, mapText string) (int64, error) {
	prod := int64(1)
	for _, term := range strings.Split(expr, "*") {
		term = strings.TrimSpace(term)
		var v int64
		switch {
		case pcNum.MatchString(term):
			n, err := strconv.ParseInt(term, 0, 64)
			if err != nil {
				return 0, err
			}
			v = n
		case strings.HasPrefix(term, "sym:"):
			found := false
			for _, o := range objs {
				if o.name == term[4:] {
					v, found = o.size, true
				}
			}
			if !found {
				return 0, fmt.Errorf("no static object %s in the C module", term[4:])
			}
		case strings.HasPrefix(term, "equ:"):
			found := false
			for _, l := range strings.Split(normNL(mapText), "\n") {
				if f := strings.Fields(l); len(f) == 2 && pcHex.MatchString(f[0]) && f[1] == "OCC_"+term[4:] {
					n, _ := strconv.ParseInt(f[0], 16, 64)
					v, found = n, true
				}
			}
			if !found {
				return 0, fmt.Errorf("no equate OCC_%s in the map", term[4:])
			}
		default:
			return 0, fmt.Errorf("`%s` is not a number, sym:NAME or equ:NAME", term)
		}
		prod *= v
	}
	return prod, nil
}

// pcBufItems are the rt: items of the rows that count in release.
func pcBufItems(rows []pcBuf, objs []dcSym, mapText string) (items []pcItem, bad []Finding) {
	for _, r := range rows {
		if !r.Release {
			continue
		}
		n, err := pcSize(r.Size, objs, mapText)
		if err == nil && n == 0 {
			continue // a site that does not keep memory: it frees at once, or only looks up the export
		}
		if err != nil || n < 0 {
			why := "size is negative"
			if err != nil {
				why = err.Error()
			}
			bad = append(bad, Finding{File: buffersList, Line: r.Line, Rule: "pagecost", Msg: r.Name + ": " + why,
				Fix: "size is bytes, sym:NAME, equ:NAME or a product of them"})
			continue
		}
		items = append(items, pcItem{"rt:" + r.Name, n, pcPages(n)})
	}
	return items, bad
}

// judgePcSites: every site of the built release is named by a row, and every named site is one. Rows of other
// flavours alone do not cover a release site.
func judgePcSites(sites map[string]string, rows []pcBuf) []Finding {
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
			out = append(out, Finding{File: buffersList, Rule: "pagecost", Msg: fmt.Sprintf("the release build allocates in %s (%s) and no buffer row names it", s, sites[s]),
				Fix: "add a row to " + buffersList + ": buffer name, site " + s + ", its largest simultaneous size, flavours release, ticket, reason; or remove the allocation"})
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
