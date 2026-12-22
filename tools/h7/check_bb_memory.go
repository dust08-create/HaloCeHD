package main

import (
	"maps"
	"slices"
	"strconv"
	"strings"
)

// bb-memory (#1153, backbone.md §3.2, §6.3; modeled on check_meter.go):
// 1. Raw allocators (MmAllocateContiguousMemory*, ExAllocatePool*, malloc/calloc/realloc/alloca)
//    and oversized static .bss buffers (>= 4096 B or >= 1024 word elements) outside the memory module
//    must be listed in shrink-only tools/h7/data/mem_exceptions.tsv (`path<TAB>alloc|bss|pair<TAB>sites`).
// 2. Every `mem_contract_t` declaration/initializer outside src/mem_contract.h must declare one of
//    the 4 profiles (FIXED, STEPPED, CONTINUOUS, ARENA) and a lifetime (MEM_LIFE_*).
// 3. Feature files calling mem_acquire()/mem_req() must pair mem_release() unless persistent or on
//    the shrink-only exception list (`pair`).

const memExceptions = "tools/h7/data/mem_exceptions.tsv"

var (
	bbMemModule = setOf(
		"src/memory.c", "src/memory.h", "src/mem_contract.h",
		"src/fb_pool.c", "src/gpu_arena.c",
		"src/dev/dv_mem.c", "src/dev/dv_mem.h",
	)
	bbMemAllocRe  = sxRe(`(?i)\b(?:MmAllocateContiguousMemory(?:Ex)?|ExAllocatePool(?:WithTag)?|malloc|calloc|realloc|alloca|EXALLOC_OCC|MEM_KALLOC|WL_KALLOC|GS_KALLOC|se_kalloc|KIMP_EXALLOCATEPOOL|ptr_MmAllocateContiguous|0x(?:1d6728|1d66d4|1d66a0|1d67dc|1d6704|1d6688|1923a0)[uUlL]*)\b`)
	bbMemClasses  = setOf("alloc", "bss", "pair")
	bbMemBssRe    = sxRe(`\bstatic\b[^;=\n]*\b[A-Za-z_][A-Za-z0-9_]*\s*\[\s*(\d+)[uUlL]*\s*\]`)
	bbMemDeclRe   = sxRe(`\bmem_contract_t\b[^;]*;`)
	bbMemProfRe   = sxRe(`\bMEM_(?:PROFILE|PROF)_(FIXED|STEPPED|CONTINUOUS|ARENA)\b`)
	bbMemLifeRe   = sxRe(`\bMEM_LIFE_(PERM|MAP|FRAME|DEV|TRANSIENT|PERSISTENT)\b`)
	bbMemAcqRe    = sxRe(`\bmem_(?:acquire|req)\s*\(`)
	bbMemRelRe    = sxRe(`\bmem_release\s*\(`)
	bbMemPermRe   = sxRe(`\bMEM_LIFE_(PERM|PERSISTENT)\b`)
)

func init() {
	registerCheck(&Check{
		ID:     "bb-memory",
		Short:  "backbone memory walls, 4-profile mem_contract_t declarations, and acquire/release pairing",
		Rule:   "#1153, backbone.md §3.2, §6.3",
		Inputs: sxStrs{"src/**/*.c", "src/**/*.h", "src/**/*.asm", "src/**/*.inc", memExceptions},
		Run:    checkBBMemory,
	})
}

func bbMemMaskC(text string) string {
	return sxCMaskRe.ReplaceAllStringFunc(text, func(s string) string {
		if s[0] == '/' {
			return sxBlank(s)
		}
		return s
	})
}

func bbMemSkip(rel string) bool {
	return bbMemModule[rel] || hp(rel, "src/dev/") || hp(rel, "src/playtest/")
}

func bbMemLineSites(line string, asm, csrc bool) (n int) {
	if asm {
		line, _, _ = sxCut(line, ";")
	} else if csrc {
		line = bbMemMaskC(line)
	}
	n = len(bbMemAllocRe.FindAllStringIndex(line, -1))
	if csrc {
		for _, m := range bbMemBssRe.FindAllStringSubmatch(line, -1) {
			if sz, err := strconv.Atoi(m[1]); err == nil {
				b := sxContains(line, "char") || sxContains(line, "u8") || sxContains(line, "uint8_t") || sxContains(line, "int8_t")
				if b && sz >= 4096 || !b && sz >= 1024 {
					n++
				}
			}
		}
	}
	return n
}

func bbMemDiffFindings(diff string) (out sxFindings) {
	rel := ""
	for l := range strings.SplitSeq(normNL(diff), "\n") {
		if p, ok := strings.CutPrefix(l, "+++ b/"); ok {
			rel = p
		} else if rel != "" && !bbMemSkip(rel) && len(l) > 1 && l[0] == '+' && l[1] != '+' {
			asm, csrc := sxHasSuffix(rel, ".asm") || sxHasSuffix(rel, ".inc"), sxHasSuffix(rel, ".c") || sxHasSuffix(rel, ".h")
			if (asm || csrc) && bbMemLineSites(l[1:], asm, csrc) > 0 {
				out = append(out, *hwFail(rel, "bb-memory", "added/modified allocation bypasses memory manager: "+xtr(l[1:]), "route new or changed allocations through src/memory.c and src/mem_contract.h"))
			}
		}
	}
	return out
}

func bbMemCountSites(files sxStrMap) (sxIntMap, sxFindings) {
	sites := sxIntMap{}
	var findings sxFindings
	for _, rel := range slices.Sorted(maps.Keys(files)) {
		if bbMemSkip(rel) {
			continue
		}
		text := files[rel]
		asm := sxHasSuffix(rel, ".asm") || sxHasSuffix(rel, ".inc")
		csrc := sxHasSuffix(rel, ".c") || sxHasSuffix(rel, ".h")
		if csrc {
			text = bbMemMaskC(text)
		}
		n := 0
		for _, line := range strings.Split(text, "\n") {
			n += bbMemLineSites(line, asm, csrc)
		}
		if csrc {
			for _, m := range bbMemDeclRe.FindAllStringIndex(text, -1) {
				decl := text[m[0]:m[1]]
				if hp(xtr(decl), "mem_contract_t") && (sxContains(decl, "(") && !sxContains(decl, "=")) {
					continue
				}
				if !bbMemProfRe.MatchString(decl) || !bbMemLifeRe.MatchString(decl) {
					lineNo := 1 + strings.Count(text[:m[0]], "\n")
					findings = append(findings, Finding{
						File: rel, Line: lineNo, Rule: "bb-memory",
						Msg: "mem_contract_t declaration missing profile (FIXED|STEPPED|CONTINUOUS|ARENA) or MEM_LIFE_* lifetime",
						Fix: "specify both MEM_PROFILE_{FIXED|STEPPED|CONTINUOUS|ARENA} and MEM_LIFE_* on every mem_contract_t",
					})
				}
			}
			acq := len(bbMemAcqRe.FindAllStringIndex(text, -1))
			relCnt := len(bbMemRelRe.FindAllStringIndex(text, -1))
			if acq > relCnt && !bbMemPermRe.MatchString(text) {
				n += acq - relCnt
			}
		}
		if n > 0 {
			sites[rel] = n
		}
	}
	return sites, findings
}

func parseBBList(text, file, rule, spec, fix string, cls sxSet) (sxIntMap, sxFindings) {
	list := sxIntMap{}
	var bad sxFindings
	for _, ln := range dataLines(text, xtr, false) {
		f := strings.Split(ln.text, "\t")
		n, err := 0, error(nil)
		if len(f) == 3 {
			n, err = strconv.Atoi(xtr(f[2]))
		}
		if len(f) != 3 || err != nil || n < 0 || !cls[f[1]] {
			fnd := *hwFail(file, rule, "not `path<TAB>"+spec+"<TAB>sites`: "+ln.text, fix)
			fnd.Line = ln.no
			bad = append(bad, fnd)
			continue
		}
		list[f[0]] += n
	}
	return list, bad
}

func parseBBMemList(text string) (sxIntMap, sxFindings) {
	return parseBBList(text, memExceptions, "bb-memory", "alloc|bss|pair", "write path, TAB, class (alloc, bss or pair), TAB, integer site count", bbMemClasses)
}

func judgeBBMemory(sites, list sxIntMap, extra sxFindings) sxFindings {
	out := append(sxFindings(nil), extra...)
	for _, p := range slices.Sorted(maps.Keys(sites)) {
		n := sites[p]
		maxSites, ok := list[p]
		switch {
		case !ok:
			out = append(out, Finding{
				File: p, Rule: "bb-memory",
				Msg: xsp("NEW: %d memory bypass/unpaired/oversized-BSS site(s), not on exception list", n),
				Fix: "route allocations through src/mem_contract.h with requester-owned mem_release(); " + memExceptions + " only shrinks",
			})
		case n > maxSites:
			out = append(out, Finding{
				File: p, Rule: "bb-memory",
				Msg: xsp("GREW: %d site(s), exception list says %d", n, maxSites),
				Fix: "remove new raw allocator, oversized static BSS, or unpaired acquire call",
			})
		}
	}
	for _, p := range slices.Sorted(maps.Keys(list)) {
		if _, ok := sites[p]; !ok {
			out = append(out, Finding{
				File: memExceptions, Rule: "bb-memory",
				Msg: xsp("STALE %s: listed with %d site(s), none left", p, list[p]),
				Fix: "delete that line from " + memExceptions,
			})
		}
	}
	return out
}

func checkBBMemory(ctx xctx, e *Env) (sxFindings, error) {
	t, err := treeOf(ctx, e)
	if err != nil {
		return nil, err
	}
	paths := t.Under("src", ".c", ".h", ".asm", ".inc")
	if err := t.Prefetch(ctx, paths); err != nil {
		return nil, err
	}
	files := map[string]string{}
	for _, p := range paths {
		if files[p], err = t.Text(ctx, p); err != nil {
			return nil, err
		}
	}
	listText := ""
	if t.set[memExceptions] {
		if listText, err = t.Text(ctx, memExceptions); err != nil {
			return nil, err
		}
	}
	list, bad := parseBBMemList(listText)
	sites, declFindings := bbMemCountSites(files)
	if e.MergeBase != "" {
		declFindings = append(declFindings, bbMemDiffFindings(gitDiff(ctx, e.Root, e.MergeBase, e.Head, "-U0", "src/"))...)
	}
	return judgeBBMemory(sites, list, append(bad, declFindings...)), nil
}
