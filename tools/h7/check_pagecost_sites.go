package main

import (
	"regexp"
	"sort"
	"strconv"
	"strings"
)

// The allocation sites of the built release image (#808): every function of the C module, and every asm label of the
// cave, that calls an allocator of tools/h7/data/allocators.tsv: a call through a kernel import slot (`call *0x1d6728`),
// a call of a function the list names (se_kalloc, fb_pool_alloc, ...), or a call of a kernel-export-by-ordinal function
// (kx_export) with a kernel allocator ordinal as an immediate within the four instructions before it. The functions the
// list names are the wrappers themselves: their callers are the sites. Read from the objdump of the linked C module and
// from the nasm listing of the cave, never from a hand list. Not seen: a call through a register or a function pointer
// whose value is not an immediate slot (listed as a count in the note), D3D creations through a vtable.

var (
	pcFnHead   = regexp.MustCompile(`^[0-9a-f]+ <([^>]+)>:$`)
	pcCallSlot = regexp.MustCompile(`\bcall\s+\*0x([0-9a-f]+)\s*$`)
	pcCallName = regexp.MustCompile(`\bcall\s+[0-9a-f]+ <([^>+]+)(?:\+0x[0-9a-f]+)?>`)
	pcImm      = regexp.MustCompile(`\$0x([0-9a-f]+)`)
	pcClone    = regexp.MustCompile(`(\.(constprop|isra|part|cold|lto_priv)\.\d+)+$`)
)

// pcSitesC scans `objdump -d --no-show-raw-insn` text.
func pcSitesC(dis string, l *allocList) map[string]string {
	sites := map[string]string{}
	cur := ""
	var recent []string
	for _, ln := range strings.Split(strings.ReplaceAll(dis, "\r\n", "\n"), "\n") {
		if m := pcFnHead.FindStringSubmatch(ln); m != nil {
			cur = pcClone.ReplaceAllString(m[1], "")
			recent = recent[:0]
			continue
		}
		if cur == "" || !strings.Contains(ln, ":\t") {
			continue
		}
		if _, isWrapper := l.names[cur]; isWrapper {
			continue
		}
		note := func(why string) {
			if sites[cur] == "" {
				sites[cur] = why
			}
		}
		if m := pcCallSlot.FindStringSubmatch(ln); m != nil {
			v, _ := strconv.ParseUint(m[1], 16, 64)
			if r, ok := l.slotVals[v]; ok {
				note("slot 0x" + m[1] + " (" + r.What + ")")
			}
		} else if m := pcCallName.FindStringSubmatch(ln); m != nil {
			callee := pcClone.ReplaceAllString(m[1], "")
			if r, ok := l.names[callee]; ok {
				note("calls " + callee + " (" + r.Class + ")")
			} else if l.ordcalls[callee] {
				for _, p := range recent {
					for _, im := range pcImm.FindAllStringSubmatch(p, -1) {
						v, _ := strconv.ParseUint(im[1], 16, 64)
						if r, ok := l.ordVals[v]; ok {
							note("ordinal " + strconv.FormatUint(v, 10) + " (" + r.What + ")")
						}
					}
				}
			}
		}
		recent = append(recent, ln)
		if len(recent) > 4 {
			recent = recent[1:]
		}
	}
	return sites
}

// pcSitesAsm scans the cave listing (`va<TAB>hex<TAB>source`) against the labels of the map: a function is an asm label
// ("asm:<label>") whose lines call or name an allocator: `call <name>` / `OCC_<name>` of a listed function, the
// `ptr_<Export>` pointer of a kernel allocator, or a kernel import slot as a number.
func pcSitesAsm(simd, mapText string, org, end int64, l *allocList) map[string]string {
	labels, _ := dcAsmLabels(mapText, org, end)
	type lab struct {
		a    int64
		name string
	}
	var ls []lab
	for n, a := range labels {
		ls = append(ls, lab{a, n})
	}
	sort.Slice(ls, func(i, j int) bool { return ls[i].a < ls[j].a || ls[i].a == ls[j].a && ls[i].name < ls[j].name })
	sites := map[string]string{}
	for _, ln := range strings.Split(simd, "\n") {
		f := strings.SplitN(ln, "\t", 3)
		if len(f) != 3 {
			continue
		}
		va, err := strconv.ParseInt(f[0], 16, 64)
		if err != nil {
			continue
		}
		i := sort.Search(len(ls), func(i int) bool { return ls[i].a > va }) - 1
		if i < 0 {
			continue
		}
		src := dcAsmMarker.ReplaceAllString(strings.TrimSpace(f[2]), "")
		src, _, _ = strings.Cut(src, ";")
		src = strings.TrimSpace(dcAsmLabel.ReplaceAllString(src, ""))
		if src == "" {
			continue
		}
		why := ""
		if w := strings.Fields(strings.ToLower(src)); len(w) == 0 || w[0] != "call" {
			continue // a store of the pointer or a data line is not a call
		}
		for _, id := range dcAsmIdent.FindAllString(src, -1) {
			id = strings.TrimPrefix(id, "OCC_")
			if r, ok := l.names[id]; ok {
				why = "names " + id + " (" + r.Class + ")"
			} else if x, ok := strings.CutPrefix(id, "ptr_"); ok {
				if r, ok := l.names[x]; ok && r.Class == "kernel" {
					why = "pointer " + id + " (" + r.What + ")"
				}
			}
		}
		if why != "" {
			if _, isWrapper := l.names[ls[i].name]; !isWrapper && sites["asm:"+ls[i].name] == "" {
				sites["asm:"+ls[i].name] = why
			}
		}
	}
	return sites
}
