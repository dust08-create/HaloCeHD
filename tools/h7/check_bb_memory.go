package main

import (
	"bytes"
	"debug/elf"
	"maps"
	"path/filepath"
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

const (
	memExceptions = "tools/h7/data/mem_exceptions.tsv"
	memContracts  = "tools/h7/data/mem_contracts.tsv"
)

var (
	bbMemModule = setOf(
		"src/memory.c", "src/memory.h", "src/mem_contract.h",
		"src/fb_pool.c", "src/gpu_arena.c",
		"src/dev/dv_mem.c", "src/dev/dv_mem.h",
	)
	bbMemAllocRe  = sxRe(`(?i)\b(?:MmAllocateContiguousMemory(?:Ex)?|ExAllocatePool(?:WithTag)?|malloc|calloc|realloc|alloca|EXALLOC_OCC|MEM_KALLOC|WL_KALLOC|GS_KALLOC|se_kalloc|KIMP_EXALLOCATEPOOL|ptr_MmAllocateContiguous|0x(?:1d6728|1d66d4|1d66a0|1d67dc|1d6704|1d6688|1923a0)[uUlL]*)\b`)
	bbMemClasses  = setOf("alloc", "bss", "pair")
	bbMemProfiles = setOf("FIXED", "STEPPED", "CONTINUOUS", "ARENA")
	bbMemBssRe    = sxRe(`\bstatic\b[^;=\n]*\b[A-Za-z_][A-Za-z0-9_]*\s*\[\s*(\d+)[uUlL]*\s*\]`)
	bbMemDefRe    = sxRe(`(?m)^\s*#\s*define\s+([A-Za-z_][A-Za-z0-9_]*)\s+\(?\s*(0x[0-9a-fA-F]+|\d+)(?:\s*([*]|<<)\s*(0x[0-9a-fA-F]+|\d+))?\s*\)?`)
	bbMemGlobRe   = sxRe(`(?m)^(static\s+)?(?:(?:unsigned|signed|long|short|struct|union|enum|volatile)\s+)*[A-Za-z_][A-Za-z0-9_]*\s+\*?[A-Za-z_][A-Za-z0-9_]*\s*\[\s*([A-Za-z0-9_]+)[uUlL]*\s*\]`)
	bbMemDeclRe   = sxRe(`\bmem_contract_t\b[^;]*;`)
	bbMemReqRe    = sxRe(`\b(?:mem_contract_t|mem_req_t)\b|\bmem_(?:acquire|req)\s*\(`)
	bbMemProfRe   = sxRe(`\bMEM_(?:PROFILE|PROF)_(FIXED|STEPPED|CONTINUOUS|ARENA)\b`)
	bbMemLifeRe   = sxRe(`\bMEM_LIFE_(PERM|MAP|FRAME|DEV|TRANSIENT|PERSISTENT)\b`)
	bbMemAcqRe    = sxRe(`\bmem_(?:acquire|req)\s*\(`)
	bbMemRelRe    = sxRe(`\bmem_release\s*\(`)
	bbMemPermRe   = sxRe(`\bMEM_LIFE_(PERM|PERSISTENT)\b`)
	bbMemHunkRe   = sxRe(`^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@`)
	bbMemDigitRe  = sxRe(`\d`)
	bbMemBadEvRe  = sxRe(`(?i)^(?:|tbd|todo|none|n/a|na|guess|estimate|pending|\?+)$`)
)

func init() {
	registerCheck(&Check{
		ID:     "bb-memory",
		Short:  "backbone memory walls, 4-profile mem_contract_t declarations, and acquire/release pairing",
		Rule:   "#1153, backbone.md §3.2, §6.3",
		Needs:  "build",
		Inputs: sxStrs{"src/**/*.c", "src/**/*.h", "src/**/*.asm", "src/**/*.inc", memExceptions, memContracts},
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

func bbLoadSrc(ctx xctx, e *Env, f1, f2 string, exts ...string) (sxStrMap, string, string, error) {
	t, err := treeOf(ctx, e)
	if err != nil {
		return nil, "", "", err
	}
	paths := t.Under("src", exts...)
	if err = t.Prefetch(ctx, paths); err != nil {
		return nil, "", "", err
	}
	files := sxStrMap{}
	for _, p := range paths {
		if files[p], err = t.Text(ctx, p); err != nil {
			return nil, "", "", err
		}
	}
	opt := func(p string) (s string) {
		if err == nil && p != "" && t.set[p] {
			s, err = t.Text(ctx, p)
		}
		return s
	}
	return files, opt(f1), opt(f2), err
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

func bbMemDiffFindings(diff string, files sxStrMap) (out sxFindings) {
	rel := ""
	var lines []string
	var asm, csrc bool
	ln := 0
	for l := range strings.SplitSeq(normNL(diff), "\n") {
		if p, ok := strings.CutPrefix(l, "+++ b/"); ok {
			rel, asm, csrc = p, sxHasSuffix(p, ".asm") || sxHasSuffix(p, ".inc"), sxHasSuffix(p, ".c") || sxHasSuffix(p, ".h")
			lines = nil
			if src, ok := files[rel]; ok {
				if csrc {
					src = bbMemMaskC(src)
				}
				lines = strings.Split(normNL(src), "\n")
			}
		} else if m := bbMemHunkRe.FindStringSubmatch(l); m != nil {
			ln, _ = strconv.Atoi(m[1])
		} else if rel != "" && !bbMemSkip(rel) && (asm || csrc) && len(l) > 0 && l[0] == '+' && !hp(l, "+++") {
			txt := l[1:]
			if ln >= 1 && ln <= len(lines) {
				txt = lines[ln-1]
			}
			if bbMemLineSites(txt, asm, csrc) > 0 {
				f := *hwFail(rel, "bb-memory", "added/modified allocation bypasses memory manager: "+xtr(l[1:]), "route through src/memory.c and src/mem_contract.h")
				f.Line = ln
				out = append(out, f)
			}
			if ln > 0 {
				ln++
			}
		}
	}
	return out
}

type bbMemContract struct {
	client, file, profile, backing, evidence, approval string
	minKB, targetKB, maxKB, diskMaxKB                  int
}

func parseBBMemContracts(text string) (map[string]bbMemContract, sxFindings) {
	out, atoi := map[string]bbMemContract{}, func(s string) int {
		if n, err := strconv.Atoi(xtr(s)); err == nil {
			return n
		}
		return -1
	}
	var bad sxFindings
	for _, ln := range dataLines(text, xtr, false) {
		f, msg, fix := strings.Split(ln.text, "\t"), "", ""
		if len(f) != 10 {
			msg, fix = "not 10-col TSV: "+ln.text, "need client,file,profile,min_kb,target_kb,max_kb,backing,disk_max_kb,hw_evidence,owner_approval"
		} else {
			mn, tg, mx, dk := atoi(f[3]), atoi(f[4]), atoi(f[5]), atoi(f[7])
			c := bbMemContract{xtr(f[0]), xtr(f[1]), xtr(f[2]), xtr(f[6]), xtr(f[8]), xtr(f[9]), mn, tg, mx, dk}
			switch {
			case c.client == "" || c.file == "" || !bbMemProfiles[c.profile] || mn < 0 || mn > tg || tg > mx || mx <= 0 || dk < 0 || c.backing != "NONE" && c.backing != "Z_LRU":
				msg, fix = "invalid contract bounds/profile/backing: "+ln.text, "set valid profile, backing (NONE|Z_LRU), 0<=min<=target<=max (max>0), disk_max_kb>=0"
			case c.profile == "FIXED" && (mn != tg || tg != mx) || c.profile != "FIXED" && mn == mx:
				msg, fix = "invalid profile range: "+c.client, "FIXED needs min==target==max; elastic needs min<max"
			case c.backing == "Z_LRU" && (dk == 0 || c.profile == "FIXED" || c.profile == "ARENA") || c.backing == "NONE" && dk != 0:
				msg, fix = "invalid backing "+c.backing+": "+c.client, "Z_LRU needs STEPPED/CONTINUOUS and disk_max_kb>0; NONE needs disk_max_kb=0"
			case bbMemBadEvRe.MatchString(c.evidence) || !bbMemDigitRe.MatchString(c.evidence) || bbMemBadEvRe.MatchString(c.approval):
				msg, fix = "missing HW evidence/approval: "+c.client, "record measured HW numbers and owner approval"
			default:
				out[c.client] = c
				continue
			}
		}
		bad = append(bad, Finding{File: memContracts, Line: ln.no, Rule: "bb-memory", Msg: msg, Fix: fix})
	}
	return out, bad
}

func judgeBBMemContracts(contractFiles sxSet, base, head map[string]bbMemContract, approvals string) (out sxFindings) {
	byFile := sxSet{}
	for _, c := range head {
		byFile[c.file] = true
	}
	for _, rel := range slices.Sorted(maps.Keys(contractFiles)) {
		if !byFile[rel] {
			out = append(out, *hwFail(rel, "bb-memory", "UNREGISTERED MEMORY CONTRACT: "+rel+" not in "+memContracts, "measure HW peak/profiler cost, design FIXED vs elastic range in "+memContracts+", and get owner 'mem-contract-ok <client>'"))
		}
	}
	if base != nil {
		approved := sxSet{}
		for l := range strings.SplitSeq(normNL(approvals), "\n") {
			if f := strings.Fields(strings.ToLower(l)); len(f) == 2 && f[0] == "mem-contract-ok" {
				approved[f[1]] = true
			}
		}
		for _, k := range slices.Sorted(maps.Keys(head)) {
			h := head[k]
			if b, ok := base[k]; !ok || b != h {
				if !approved[strings.ToLower(k)] && !approved["all"] {
					out = append(out, *hwFail(memContracts, "bb-memory", xsp("OWNER APPROVAL REQUIRED: %s (%s %s %d..%d..%d %s/%dKB)", k, h.file, h.profile, h.minKB, h.targetKB, h.maxKB, h.backing, h.diskMaxKB), "owner posts 'mem-contract-ok "+k+"'"))
				}
			}
		}
	}
	return out
}

func bbMemCountSites(files sxStrMap) (sxIntMap, sxSet, sxFindings) {
	sites := sxIntMap{}
	contractFiles := sxSet{}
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
			if bbMemReqRe.MatchString(text) {
				contractFiles[rel] = true
			}
			nonPermDecls := 0
			for _, m := range bbMemDeclRe.FindAllStringIndex(text, -1) {
				decl := text[m[0]:m[1]]
				if hp(xtr(decl), "mem_contract_t") && (sxContains(decl, "(") && !sxContains(decl, "=")) {
					continue
				}
				if !bbMemProfRe.MatchString(decl) || !bbMemLifeRe.MatchString(decl) {
					fnd := *hwFail(rel, "bb-memory", "mem_contract_t missing profile or MEM_LIFE_*", "specify MEM_PROFILE_{FIXED|STEPPED|CONTINUOUS|ARENA} and MEM_LIFE_*")
					fnd.Line = 1 + strings.Count(text[:m[0]], "\n")
					findings = append(findings, fnd)
				}
				if !bbMemPermRe.MatchString(decl) {
					nonPermDecls++
				}
			}
			acq := len(bbMemAcqRe.FindAllStringIndex(text, -1))
			relCnt := len(bbMemRelRe.FindAllStringIndex(text, -1))
			if acq > 0 {
				needRel := nonPermDecls
				if needRel == 0 && !bbMemPermRe.MatchString(text) {
					needRel = acq
				}
				if needRel > acq {
					needRel = acq
				}
				if needRel > relCnt {
					n += needRel - relCnt
				}
			}
		}
		if n > 0 {
			sites[rel] = n
		}
	}
	return sites, contractFiles, findings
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

func judgeBBSites(sites, list sxIntMap, extra sxFindings, rule, listFile, newFmt, newFix, grewFmt, grewFix string) sxFindings {
	out := append(sxFindings(nil), extra...)
	for _, p := range slices.Sorted(maps.Keys(sites)) {
		n := sites[p]
		if maxSites, ok := list[p]; !ok {
			out = append(out, *hwFail(p, rule, xsp(newFmt, n), newFix))
		} else if n > maxSites {
			out = append(out, *hwFail(p, rule, xsp(grewFmt, n, maxSites), grewFix))
		}
	}
	for _, p := range slices.Sorted(maps.Keys(list)) {
		if _, ok := sites[p]; !ok {
			out = append(out, *hwFail(listFile, rule, xsp("STALE %s: listed with %d site(s), none left", p, list[p]), "delete that line from "+listFile))
		}
	}
	return out
}

func judgeBBMemory(sites, list sxIntMap, extra sxFindings) sxFindings {
	return judgeBBSites(sites, list, extra, "bb-memory", memExceptions,
		"NEW: %d memory bypass/unpaired/oversized-BSS site(s), not on exception list",
		"route allocations through src/mem_contract.h with requester-owned mem_release(); "+memExceptions+" only shrinks",
		"GREW: %d site(s), exception list says %d",
		"remove new raw allocator, oversized static BSS, or unpaired acquire call")
}

func bbMemScanGlobals(files sxStrMap, sites sxIntMap) {
	defs, pInt := sxIntMap{}, func(s string) (int, bool) { v, e := strconv.ParseInt(s, 0, 64); return int(v), e == nil }
	for _, src := range files {
		for _, m := range bbMemDefRe.FindAllStringSubmatch(bbMemMaskC(src), -1) {
			if a, ok := pInt(m[2]); ok {
				if b, ok2 := pInt(m[4]); ok2 && m[3] == "*" {
					a *= b
				} else if ok2 && m[3] == "<<" {
					a <<= b
				}
				defs[m[1]] = a
			}
		}
	}
	for rel, src := range files {
		if bbMemSkip(rel) || (!sxHasSuffix(rel, ".c") && !sxHasSuffix(rel, ".h")) {
			continue
		}
		for _, m := range bbMemGlobRe.FindAllStringSubmatch(bbMemMaskC(src), -1) {
			if _, dec := strconv.Atoi(m[2]); hp(m[0], "extern ") || hp(m[0], "typedef ") || sxContains(m[0], "const ") || (m[1] != "" && dec == nil) {
				continue
			}
			sz, ok := pInt(m[2])
			if !ok {
				sz, ok = defs[m[2]]
			}
			b := sxContains(m[0], "char") || sxContains(m[0], "u8") || sxContains(m[0], "uint8_t") || sxContains(m[0], "int8_t")
			if ok && (b && sz >= 4096 || !b && sz >= 1024) {
				sites[rel]++
			}
		}
	}
}

func bbMemScanELFFile(ef *elf.File, label string, files sxStrMap, sites, list sxIntMap) (out sxFindings) {
	sorted := slices.Sorted(maps.Keys(files))
	syms, _ := ef.Symbols()
	cur := ""
	for _, s := range syms {
		typ := elf.ST_TYPE(s.Info)
		if typ == elf.STT_FILE {
			cur = filepath.ToSlash(s.Name)
			if i := strings.Index(cur, "src/"); i >= 0 {
				cur = cur[i:]
			} else if _, ok := files["src/"+cur]; ok {
				cur = "src/" + cur
			}
			continue
		}
		if s.Size < 4096 || s.Name == "" || (typ != elf.STT_OBJECT && typ != elf.STT_NOTYPE) {
			continue
		}
		secName := "COMMON"
		if s.Section != elf.SHN_COMMON {
			if int(s.Section) >= len(ef.Sections) {
				continue
			}
			sec := ef.Sections[s.Section]
			if sec.Type != elf.SHT_NOBITS && (sec.Type != elf.SHT_PROGBITS || sec.Flags&elf.SHF_WRITE == 0 || hp(sec.Name, ".rodata")) {
				continue
			}
			secName = sec.Name
		}
		src := cur
		if src == "" || elf.ST_BIND(s.Info) != elf.STB_LOCAL || src == "src/occ.c" {
			defRe := sxRe(`\b` + regexp.QuoteMeta(s.Name) + `\s*(?:\[|=|;)`)
			for _, rel := range sorted {
				if sxHasSuffix(rel, ".c") && rel != "src/occ.c" && defRe.MatchString(bbMemMaskC(files[rel])) {
					src = rel
					break
				}
			}
		}
		if src == "" {
			src = label
		}
		if !bbMemSkip(src) {
			if list[src] > 0 {
				if sites != nil && sites[src] == 0 {
					sites[src] = 1
				}
			} else if list[s.Name] == 0 {
				out = append(out, *hwFail(src, "bb-memory", xsp("ELF %s symbol %s is %d B (>= 4096 B)", secName, s.Name, s.Size), "move into src/memory.c via mem_acquire()"))
			}
		}
	}
	return out
}

func bbMemScanELF(root string, files sxStrMap, sites, list sxIntMap) (out sxFindings) {
	for _, pat := range []string{"build/*.elf", "build/*/*.elf", "builds/*.elf"} {
		ms, _ := filepath.Glob(filepath.Join(root, pat))
		for _, p := range ms {
			base := filepath.Base(p)
			if sxHasSuffix(base, "dev.elf") || sxHasSuffix(base, "p.elf") {
				continue
			}
			if ef, err := elf.Open(p); err == nil {
				out = append(out, bbMemScanELFFile(ef, filepath.ToSlash(p), files, sites, list)...)
				ef.Close()
			}
		}
	}
	return out
}

func bbMemTouchedFindings(changed []string, baseList, headList sxIntMap, approvals string) (out sxFindings) {
	for _, p := range slices.Sorted(slices.Values(changed)) {
		p = filepath.ToSlash(xtr(p))
		if !sxHasSuffix(p, ".c") || bbMemSkip(p) || baseList[p] <= 0 || headList[p] <= 0 {
			continue
		}
		if sxContains(approvals, "waive bb-memory/"+p) || sxContains(approvals, "mem-exception-keep "+p) {
			continue
		}
		out = append(out, *hwFail(p, "bb-memory", xsp("touched %s still has %d mem_exceptions.tsv site(s)", p, headList[p]), "migrate into src/memory.c (mem_acquire()) or add grant: waive bb-memory/"+p))
	}
	return out
}

func checkBBMemory(ctx xctx, e *Env) (sxFindings, error) {
	files, listText, ctText, err := bbLoadSrc(ctx, e, memExceptions, memContracts, ".c", ".h", ".asm", ".inc")
	if err != nil {
		return nil, err
	}
	list, bad := parseBBMemList(listText)
	headCt, ctBad := parseBBMemContracts(ctText)
	sites, ctFiles, declFindings := bbMemCountSites(files)
	bbMemScanGlobals(files, sites)
	if st := e.stage.Load(); st != nil {
		if fb := st.head("release"); fb != nil && len(fb.A.Elf) > 0 {
			if ef, err := elf.NewFile(bytes.NewReader(fb.A.Elf)); err == nil {
				declFindings = append(declFindings, bbMemScanELFFile(ef, "release/occ.elf", files, sites, list)...)
				ef.Close()
			}
		}
	} else {
		declFindings = append(declFindings, bbMemScanELF(e.Root, files, sites, list)...)
	}
	baseCt, approvals := map[string]bbMemContract(nil), ""
	if e.MergeBase != "" {
		declFindings = append(declFindings, bbMemDiffFindings(gitDiff(ctx, e.Root, e.MergeBase, e.Head, "-U0", "src/"), files)...)
		bRaw, _ := e.Git(ctx, "show", e.MergeBase+":"+memContracts)
		_, ap := ownerTexts(ctx, e, runTicket(ctx, e))
		baseCt, _ = parseBBMemContracts(string(bRaw))
		approvals = string(ap)
		bEx, _ := e.Git(ctx, "show", e.MergeBase+":"+memExceptions)
		ch, _ := e.Git(ctx, "diff", "--name-only", e.MergeBase+".."+e.Head, "--", "src/")
		baseList, _ := parseBBMemList(string(bEx))
		declFindings = append(declFindings, bbMemTouchedFindings(strings.Fields(string(ch)), baseList, list, approvals)...)
	}
	bad = append(bad, ctBad...)
	bad = append(bad, declFindings...)
	return judgeBBMemory(sites, list, append(bad, judgeBBMemContracts(ctFiles, baseCt, headCt, approvals)...)), nil
}
