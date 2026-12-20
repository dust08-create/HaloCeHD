package main

import (
	"context"
	"maps"
	"regexp"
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
	bbMemAllocWords = []string{
		"MmAllocateContiguousMemory", "MmAllocateContiguousMemoryEx",
		"ExAllocatePool", "ExAllocatePoolWithTag",
		"malloc", "calloc", "realloc", "alloca",
	}
	bbMemClasses  = setOf("alloc", "bss", "pair")
	bbMemBssRe    = regexp.MustCompile(`\bstatic\b[^;=\n]*\b([A-Za-z_][A-Za-z0-9_]*)\s*\[\s*(\d+)[uUlL]*\s*\]`)
	bbMemDeclRe   = regexp.MustCompile(`\bmem_contract_t\b[^;]*;`)
	bbMemProfRe   = regexp.MustCompile(`\bMEM_(?:PROFILE|PROF)_(FIXED|STEPPED|CONTINUOUS|ARENA)\b`)
	bbMemLifeRe   = regexp.MustCompile(`\bMEM_LIFE_(PERM|MAP|FRAME|DEV|TRANSIENT|PERSISTENT)\b`)
	bbMemAcqRe    = regexp.MustCompile(`\bmem_(?:acquire|req)\s*\(`)
	bbMemRelRe    = regexp.MustCompile(`\bmem_release\s*\(`)
	bbMemPermRe   = regexp.MustCompile(`\bMEM_LIFE_(PERM|PERSISTENT)\b`)
)

func init() {
	registerCheck(&Check{
		ID:     "bb-memory",
		Short:  "backbone memory walls, 4-profile mem_contract_t declarations, and acquire/release pairing",
		Rule:   "#1153, backbone.md §3.2, §6.3",
		Inputs: []string{"src/**/*.c", "src/**/*.h", "src/**/*.asm", "src/**/*.inc", memExceptions},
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

func bbMemCountSites(files map[string]string) (map[string]int, []Finding) {
	sites := map[string]int{}
	var findings []Finding
	for _, rel := range slices.Sorted(maps.Keys(files)) {
		if bbMemModule[rel] {
			continue
		}
		text := files[rel]
		asm := strings.HasSuffix(rel, ".asm") || strings.HasSuffix(rel, ".inc")
		csrc := strings.HasSuffix(rel, ".c") || strings.HasSuffix(rel, ".h")
		if csrc {
			text = bbMemMaskC(text)
		}
		n := 0
		for _, line := range strings.Split(text, "\n") {
			if asm {
				line, _, _ = strings.Cut(line, ";")
			}
			for _, w := range bbMemAllocWords {
				n += meterCount(line, strings.ToLower(w))
			}
			if csrc {
				for _, m := range bbMemBssRe.FindAllStringSubmatch(line, -1) {
					sz, err := strconv.Atoi(m[2])
					if err != nil {
						continue
					}
					byteElem := strings.Contains(line, "char") || strings.Contains(line, "u8") || strings.Contains(line, "uint8_t") || strings.Contains(line, "int8_t")
					if (byteElem && sz >= 4096) || (!byteElem && sz >= 1024) {
						n++
					}
				}
			}
		}
		if csrc {
			for _, m := range bbMemDeclRe.FindAllStringIndex(text, -1) {
				decl := text[m[0]:m[1]]
				if strings.HasPrefix(strings.TrimSpace(decl), "mem_contract_t") && (strings.Contains(decl, "(") && !strings.Contains(decl, "=")) {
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

func parseBBMemList(text string) (map[string]int, []Finding) {
	list := map[string]int{}
	var bad []Finding
	for _, ln := range dataLines(text, strings.TrimSpace, false) {
		f := strings.Split(ln.text, "\t")
		n, err := 0, error(nil)
		if len(f) == 3 {
			n, err = strconv.Atoi(strings.TrimSpace(f[2]))
		}
		if len(f) != 3 || err != nil || n < 0 || !bbMemClasses[f[1]] {
			bad = append(bad, Finding{
				File: memExceptions, Line: ln.no, Rule: "bb-memory",
				Msg: "not `path<TAB>alloc|bss|pair<TAB>sites`: " + ln.text,
				Fix: "write path, TAB, class (alloc, bss or pair), TAB, integer site count",
			})
			continue
		}
		list[f[0]] += n
	}
	return list, bad
}

func judgeBBMemory(sites, list map[string]int, extra []Finding) []Finding {
	out := append([]Finding(nil), extra...)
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

func checkBBMemory(ctx context.Context, e *Env) ([]Finding, error) {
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
	return judgeBBMemory(sites, list, append(bad, declFindings...)), nil
}
