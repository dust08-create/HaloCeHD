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
		"src/memory.c", "src/memory.h", "src/mem_contract.h", "src/mem_poison.h",
		"src/fb_pool.c", "src/gpu_arena.c",
		"oxos/kernel/modules/mm_v2/oxos_mm_v2.h", "oxos/kernel/modules/mm_v2/oxos_mm_v2_core.c",
		"src/dev/dv_mem.c", "src/dev/dv_mem.h",
	)
	bbMemAllocRe       = sxRe(`(?i)\b(?:MmAllocateContiguousMemory(?:Ex)?|MmAllocateSystemMemory|ExAllocatePool(?:WithTag)?|malloc|calloc|realloc|alloca|EXALLOC_OCC|MEM_KALLOC|WL_KALLOC|GS_KALLOC|se_kalloc|KIMP_EXALLOCATEPOOL|ptr_MmAllocateContiguous|0x(?:1d6728|1d66d4|1d66a0|1d67dc|1d6704|1d6688|1923a0)[uUlL]*)\b`)
	bbMemClasses       = setOf("alloc", "bss", "pair")
	bbMemProfiles      = setOf("FIXED", "STEPPED", "CONTINUOUS", "ARENA")
	bbMemLadderClasses = setOf("Z_LRU", "ELASTIC", "RELOCATABLE_CPU", "TLSF", "PINNED_DMA", "FIXED")
	bbMemLives         = setOf("PERM", "MAP", "FRAME")
	bbMemNoDisk        = setOf("FIXED_RT", "FRAME_SCRATCH", "LOW_DMA", "HOT_NO_SPILL")
	bbMemBindRe        = sxRe(`\bmem_elastic_bind\s*\(`)
	bbMemUnbindRe      = sxRe(`\bmem_elastic_unbind\s*\(`)
	bbMemElastRe       = sxRe(`\bmem_(?:ensure|resize|need|bind_client)\s*\(`)
	bbMemLegacyElastRe = sxRe(`\bmem_(?:ensure|resize|need|bind_client|ack_shrink|pending_shrink)\s*\(`)
	bbMemSettleRe      = sxRe(`\bmem_settle_shrink\s*\(`)
	bbMemBannedIoCRe   = sxRe(`\bmem_(?:resize|hwm_tick)\s*\(`)
	bbMemZeroStageRe   = sxRe(`\bmem_elastic_bind\s*\([^,]+,[^,]+,\s*0u?\s*,`)
	bbMemStaticPerfRe  = sxRe(`\b(?:perf_us_per_\w+|\w*us_per_mb\w*|\w*perf_weight\w*|\w*static_perf\w*|\w*default_cost_us\w*|\w*fallback_cost_us\w*)\b`)
	bbMemStaticPrioRe  = sxRe(`\b(?:base_prio|eff_prio|MEM_FLAG_PRIO_MASK|MEM_PRIO_(?:FIXED|ARENA|DEFAULT|ELASTIC_MAX)|mem_set_priority|mem_get_priority|mem_temp_bump|OXOS_MM_PRIO_\w+)\b`)
	bbMemFakeNeedRe    = sxRe(`\bmem_need\s*\([^,]+,\s*[^)]*\b(?:granted(?:_bytes|_b)?|cur_bytes|alloc_bytes)\b`)
	bbMemRawAllocRe    = sxRe(`(?i)\b(?:ExAllocatePool(?:WithTag)?|MmAllocateContiguousMemory(?:Ex)?|MmAllocateSystemMemory|malloc|calloc|realloc)\s*\(`)
	bbMemStaticArrRe   = sxRe(`\bstatic\b[^;=\n]*\b(u8|uint8_t|char|u16|uint16_t|u32|uint32_t|int|float)\s+[A-Za-z_][A-Za-z0-9_]*\s*\[\s*(\d+)[uUlL]*\s*\]`)
	bbMemByteTypes = setOf("char", "u8", "uint8_t", "int8_t")
	bbMemByteRe    = sxRe(`\b(?:char|u8|uint8_t|int8_t)\b`)
	bbMemConstRe   = sxRe(`\bconst\b`)
	bbMemNonDefKw  = setOf("extern", "typedef", "return", "if", "else", "for", "while", "switch", "case", "goto")
	bbMemBssRe     = sxRe(`\bstatic\b[^;=\n]*\b([A-Za-z_][A-Za-z0-9_]*)\s*\[\s*(\d+)[uUlL]*\s*\]`)
	bbMemDefRe     = sxRe(`(?m)^[ \t]*#[ \t]*define[ \t]+([A-Za-z_][A-Za-z0-9_]*)[ \t]+(?:\([ \t]*)?(0[xX][0-9a-fA-F]+|\d+)[uUlL]*(?:[ \t]*(\*|<<)[ \t]*(0[xX][0-9a-fA-F]+|\d+)[uUlL]*)?(?:[ \t]*\))?[ \t\r]*$`)
	bbMemGlobRe    = sxRe(`(?m)^((?:(?:static|extern|typedef|const|volatile|unsigned|signed|long|short|struct|union|enum)[ \t]+)*)([A-Za-z_][A-Za-z0-9_]*)((?:[ \t]+(?:const|volatile))*)(?:[ \t]*(\*)[ \t]*|[ \t]+)([A-Za-z_][A-Za-z0-9_]*)[ \t]*\[[ \t]*(?:(0[xX][0-9a-fA-F]+|\d+)[uUlL]*|([A-Za-z_][A-Za-z0-9_]*))[ \t]*\]`)
	bbMemDeclRe   = sxRe(`\bmem_contract_t\b[^;]*;`)
	bbMemReqRe    = sxRe(`\b(?:mem_contract_t|mem_req_t|mem_client_desc_t)\b|\bmem_(?:acquire|req|bind_client)\s*\(`)
	bbMemProfRe   = sxRe(`\bMEM_(?:PROFILE|PROF)_(FIXED|STEPPED|CONTINUOUS|ARENA)\b`)
	bbMemLifeRe   = sxRe(`\bMEM_LIFE_(PERM|MAP|FRAME|DEV|TRANSIENT|PERSISTENT)\b`)
	bbMemAcqRe    = sxRe(`\bmem_(?:acquire|req|bind_client)\s*\(`)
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
		Inputs: sxStrs{"oxos/kernel/modules/mm_v2/*.c", "oxos/kernel/modules/mm_v2/*.h", "src/**/*.c", "src/**/*.h", "src/**/*.asm", "src/**/*.inc", memExceptions, memContracts},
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

func bbMemLineSites(line string, asm, csrc bool) int {
	return bbMemLineSitesTracked(line, asm, csrc, "", nil)
}

func bbMemLineSitesTracked(line string, asm, csrc bool, rel string, counted sxIntMap) (n int) {
	if asm {
		line, _, _ = sxCut(line, ";")
	} else if csrc {
		line = bbMemMaskC(line)
	}
	n = len(bbMemAllocRe.FindAllStringIndex(line, -1))
	if csrc {
		for _, m := range bbMemBssRe.FindAllStringSubmatchIndex(line, -1) {
			prefix, sym, rawSz := line[m[0]:m[2]], line[m[2]:m[3]], line[m[4]:m[5]]
			if bbMemConstRe.MatchString(prefix) {
				continue
			}
			if sz, err := strconv.Atoi(rawSz); err == nil {
				b := bbMemByteRe.MatchString(prefix) && !sxContains(prefix, "*")
				if b && sz >= 4096 || !b && sz >= 1024 {
					n++
					if counted != nil && rel != "" {
						counted[rel+"\x00"+sym]++
					}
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
		} else if rel == memExceptions && len(l) > 0 && l[0] == '+' && !hp(l, "+++") {
			// #1380/#1490 zero-veto: the exception list is shrink-only and has zero rows left, so any added row is a regression.
			if t := xtr(l[1:]); t != "" && !hp(t, "#") {
				f := *hwFail(rel, "bb-memory", "mem_exceptions.tsv is shrink-only; new entry forbidden: "+t, "remove the added exception and route the allocation through src/memory.c")
				f.Line = ln
				out = append(out, f)
			}
			if ln > 0 {
				ln++
			}
		} else if len(l) > 0 && l[0] == ' ' {
			if ln > 0 {
				ln++
			}
		} else if rel != "" && (asm || csrc) && len(l) > 0 && l[0] == '+' && !hp(l, "+++") {
			txt := l[1:]
			if ln >= 1 && ln <= len(lines) {
				txt = lines[ln-1]
			}
			if hp(rel, "src/") && bbMemSettleRe.MatchString(txt) {
				f := *hwFail(rel, "bb-memory", "forbidden client shrink veto mem_settle_shrink(): "+xtr(l[1:]), "mem_settle_shrink() is deleted (#1380); shrink synchronously via on_rebind")
				f.Line = ln
				out = append(out, f)
			} else if !bbMemSkip(rel) && bbMemLineSites(txt, asm, csrc) > 0 {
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
	client, file, profile, lifetime, backing, noneReason, pfStage, evidence, approval string
	minKB, targetKB, maxKB, stepKB, diskMaxKB, basePrio                               int
}

// bbMemImpactOK reports whether s is an integer 0..10 (vis_impact/play_impact, P217).
func bbMemImpactOK(s string) bool {
	n, err := strconv.Atoi(xtr(s))
	return err == nil && n >= 0 && n <= 10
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
		switch len(f) {
		case 10:
			mn, tg, mx, dk := atoi(f[3]), atoi(f[4]), atoi(f[5]), atoi(f[7])
			c := bbMemContract{client: xtr(f[0]), file: xtr(f[1]), profile: xtr(f[2]), backing: xtr(f[6]), evidence: xtr(f[8]), approval: xtr(f[9]), minKB: mn, targetKB: tg, maxKB: mx, diskMaxKB: dk}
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
		case 15, 17:
			mn, tg, mx, st, dk, pr := atoi(f[4]), atoi(f[5]), atoi(f[6]), atoi(f[7]), atoi(f[9]), atoi(f[12])
			c := bbMemContract{xtr(f[0]), xtr(f[1]), xtr(f[2]), xtr(f[3]), xtr(f[8]), xtr(f[10]), xtr(f[11]), xtr(f[13]), xtr(f[14]), mn, tg, mx, st, dk, pr}
			el := c.profile == "STEPPED" || c.profile == "CONTINUOUS"
			switch {
			case len(f) == 17 && (!bbMemImpactOK(f[15]) || !bbMemImpactOK(f[16])):
				msg, fix = "R1 invalid vis_impact/play_impact: "+c.client, "vis_impact and play_impact (cols 16,17) must be integers in 0..10"
			case c.client == "" || c.file == "" || !bbMemProfiles[c.profile] || !bbMemLives[c.lifetime] || mn < 0 || mn > tg || tg > mx || mx <= 0 || st < 0 || dk < 0 || c.backing != "NONE" && c.backing != "Z_LRU":
				msg, fix = "R1 invalid bounds/profile/lifetime/backing: "+ln.text, "set valid profile, lifetime (PERM|MAP|FRAME), backing (NONE|Z_LRU), 0<=min<=target<=max"
			case c.profile == "FIXED" && (mn != tg || tg != mx || st != 0 || pr != 255):
				msg, fix = "R1 invalid FIXED invariant: "+c.client, "FIXED needs min==target==max, step_kb=0, base_prio=255"
			case c.profile == "STEPPED" && (mn >= mx || st <= 0 || (mx-mn)%st != 0):
				msg, fix = "R1 invalid STEPPED invariant: "+c.client, "STEPPED needs min<max, step_kb>0, (max-min)%step==0"
			case (c.profile == "CONTINUOUS" || c.profile == "ARENA") && (mn >= mx || st != 0):
				msg, fix = "R1 invalid range/step: "+c.client, "CONTINUOUS/ARENA need min<max and step_kb=0"
			case c.profile == "ARENA" && (c.lifetime != "FRAME" || pr != 200):
				msg, fix = "R1 invalid ARENA invariant: "+c.client, "ARENA needs lifetime=FRAME and base_prio=200"
			case el && (c.pfStage == "" || c.pfStage == "NONE" || pr < 1 || pr > 254):
				msg, fix = "R1 invalid elastic pf_stage/base_prio: "+c.client, "STEPPED/CONTINUOUS need pf_stage!=NONE and base_prio in 1..254"
			case c.backing == "Z_LRU" && (dk == 0 || !el || c.noneReason != "-") || c.backing == "NONE" && (dk != 0 || !bbMemNoDisk[c.noneReason]):
				msg, fix = "R1/R5 invalid backing/none_reason: "+c.client, "Z_LRU needs STEPPED/CONTINUOUS, disk_max_kb>0, none_reason=-; NONE needs disk_max_kb=0 and valid none_reason"
			case bbMemBadEvRe.MatchString(c.evidence) || !bbMemDigitRe.MatchString(c.evidence) || bbMemBadEvRe.MatchString(c.approval):
				msg, fix = "missing HW evidence/approval: "+c.client, "record measured HW numbers and owner approval"
			default:
				cls := "ELASTIC"
				if c.backing == "Z_LRU" {
					cls = "Z_LRU"
				} else if c.profile == "FIXED" {
					cls = "FIXED"
				} else if c.profile == "ARENA" {
					cls = "TLSF"
				}
				if lerr := validateOptimalityLadderRow(c.client, cls, c.noneReason, mn, mx, dk); lerr != "" {
					msg, fix = lerr, "fix Optimality Ladder class, bounds, disk_max_kb, or justification"
					break
				}
				out[c.client] = c
				continue
			}
		default:
			msg, fix = "not 15/17-col TSV: "+ln.text, "need client,file,profile,lifetime,min_kb,target_kb,max_kb,step_kb,backing,disk_max_kb,none_reason,pf_stage,base_prio,hw_evidence,owner_approval[,vis_impact,play_impact]"
		}
		bad = append(bad, Finding{File: memContracts, Line: ln.no, Rule: "bb-memory", Msg: msg, Fix: fix})
	}
	return out, bad
}

func judgeBBMemRules(files sxStrMap, head map[string]bbMemContract, approvals string) (out sxFindings) {
	nodisk := sxSet{}
	for l := range strings.SplitSeq(normNL(approvals), "\n") {
		if f := strings.Fields(strings.ToLower(l)); len(f) == 2 && f[0] == "mem-nodisk-ok" {
			nodisk[f[1]] = true
		}
	}
	for _, k := range slices.Sorted(maps.Keys(head)) {
		c := head[k]
		src, ok := files[c.file]
		if !ok {
			continue
		}
		m := bbMemMaskC(src)
		is15 := c.lifetime != ""
		el := c.profile == "STEPPED" || c.profile == "CONTINUOUS"
		if bbMemAcqRe.MatchString(m) {
			if !sxContains(m, "MEM_PROFILE_"+c.profile) && !sxContains(m, "MEM_PROF_"+c.profile) {
				out = append(out, *hwFail(c.file, "bb-memory", "R2 profile mismatch for "+c.client+" (TSV "+c.profile+")", "match MEM_PROFILE_"+c.profile+" in "+c.file))
			}
			if is15 && c.lifetime != "PERM" && !bbMemRelRe.MatchString(m) {
				out = append(out, *hwFail(c.file, "bb-memory", "R3 missing mem_release() for non-PERM "+c.client, "pair mem_release() in "+c.file))
			}
			if bbMemBindRe.MatchString(m) && !bbMemUnbindRe.MatchString(m) && !bbMemRelRe.MatchString(m) {
				out = append(out, *hwFail(c.file, "bb-memory", "R3 mem_elastic_bind() missing closeout for "+c.client, "add mem_elastic_unbind() or mem_release()"))
			}
			if el && is15 && !bbMemElastRe.MatchString(m) {
				out = append(out, *hwFail(c.file, "bb-memory", "R4 elastic "+c.client+" never calls mem_ensure/mem_resize", "wire mem_ensure() or mem_resize() in "+c.file))
			} else if el && !is15 && !bbMemLegacyElastRe.MatchString(m) {
				out = append(out, *hwFail(c.file, "bb-memory", "R4 elastic "+c.client+" never wires resize/shrink/cache hooks", "wire mem_ensure(), mem_resize(), or shrink hooks in "+c.file))
			}
		}
		if is15 && el && c.backing == "NONE" && c.noneReason != "LOW_DMA" && c.noneReason != "HOT_NO_SPILL" && !nodisk[strings.ToLower(c.client)] {
			out = append(out, *hwFail(memContracts, "bb-memory", "R5 elastic cache "+c.client+" lacks Z_LRU or mem-nodisk-ok", "enable Z_LRU or get owner 'mem-nodisk-ok "+c.client+"'"))
		}
	}
	return out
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
	sites, cf, f, _ := bbMemCountSitesTracked(files)
	return sites, cf, f
}

func bbMemCountSitesTracked(files sxStrMap) (sxIntMap, sxSet, sxFindings, sxIntMap) {
	sites, counted := sxIntMap{}, sxIntMap{}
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
			n += bbMemLineSitesTracked(line, asm, csrc, rel, counted)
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
	return sites, contractFiles, findings, counted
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

func bbMemParseDefs(src string, dst sxIntMap) {
	pInt := func(s string) (int, bool) { v, e := strconv.ParseInt(s, 0, 64); return int(v), e == nil }
	for _, m := range bbMemDefRe.FindAllStringSubmatch(bbMemMaskC(src), -1) {
		if a, ok := pInt(m[2]); ok {
			if m[3] != "" {
				b, ok2 := pInt(m[4])
				if !ok2 || (m[3] == "<<" && (b < 0 || b >= 31)) {
					continue
				}
				if m[3] == "*" {
					a *= b
				} else {
					a <<= b
				}
			}
			dst[m[1]] = a
		}
	}
}

func bbMemScanGlobals(files sxStrMap, sites, counted sxIntMap) {
	sorted := slices.Sorted(maps.Keys(files))
	defs := sxIntMap{}
	for _, rel := range sorted {
		if !bbMemSkip(rel) && sxHasSuffix(rel, ".h") {
			bbMemParseDefs(files[rel], defs)
		}
	}
	pInt := func(s string) (int, bool) { v, e := strconv.ParseInt(s, 0, 64); return int(v), e == nil }
	for _, rel := range sorted {
		if bbMemSkip(rel) || (!sxHasSuffix(rel, ".c") && !sxHasSuffix(rel, ".h")) {
			continue
		}
		local := defs
		if sxHasSuffix(rel, ".c") {
			local = maps.Clone(defs)
			bbMemParseDefs(files[rel], local)
		}
		for _, m := range bbMemGlobRe.FindAllStringSubmatch(bbMemMaskC(files[rel]), -1) {
			q1, q3 := strings.Fields(m[1]), strings.Fields(m[3])
			if slices.Contains(q1, "extern") || slices.Contains(q1, "typedef") || slices.Contains(q1, "const") || slices.Contains(q3, "const") {
				continue
			}
			isDec := m[6] != "" && !hp(strings.ToLower(m[6]), "0x")
			if slices.Contains(q1, "static") && isDec {
				continue
			}
			var sz int
			var ok bool
			if m[6] != "" {
				sz, ok = pInt(m[6])
			} else {
				sz, ok = local[m[7]]
			}
			b := m[4] == "" && bbMemByteTypes[m[2]]
			if ok && (b && sz >= 4096 || !b && sz >= 1024) {
				sites[rel]++
				if counted != nil {
					counted[rel+"\x00"+m[5]]++
				}
			}
		}
	}
}

func bbMemHasDef(masked, sym string, isGlobal bool) bool {
	defRe := sxRe(`(?m)^([A-Za-z_][^;\n={}]*[ \t*])` + regexp.QuoteMeta(sym) + `[ \t]*(?:\[|=|;|__attribute__)`)
	for _, m := range defRe.FindAllStringSubmatch(masked, -1) {
		p := m[1]
		if strings.Count(p, "(") != strings.Count(p, ")") {
			continue
		}
		fields := strings.Fields(p)
		if len(fields) == 0 || bbMemNonDefKw[fields[0]] || slices.Contains(fields, "extern") || slices.Contains(fields, "typedef") {
			continue
		}
		if isGlobal && slices.Contains(fields, "static") {
			continue
		}
		return true
	}
	return false
}

func bbMemFindDef(sorted []string, masked sxStrMap, sym string, isGlobal bool) string {
	if i := strings.LastIndexByte(sym, '.'); i > 0 && strings.Trim(sym[i+1:], "0123456789") == "" {
		sym = sym[:i]
	}
	for _, rel := range sorted {
		if sxHasSuffix(rel, ".c") && rel != "src/occ.c" && !bbMemSkip(rel) && bbMemHasDef(masked[rel], sym, isGlobal) {
			return rel
		}
	}
	if m, ok := masked["src/occ.c"]; ok && bbMemHasDef(m, sym, isGlobal) {
		return "src/occ.c"
	}
	for _, rel := range sorted {
		if sxHasSuffix(rel, ".c") && bbMemSkip(rel) && bbMemHasDef(masked[rel], sym, isGlobal) {
			return rel
		}
	}
	return ""
}

func bbMemConsumeCounted(counted sxIntMap, src, sym string) bool {
	if len(counted) == 0 {
		return false
	}
	if k := src + "\x00" + sym; counted[k] > 0 {
		counted[k]--
		return true
	}
	if i := strings.LastIndexByte(sym, '.'); i > 0 && strings.Trim(sym[i+1:], "0123456789") == "" {
		if k := src + "\x00" + sym[:i]; counted[k] > 0 {
			counted[k]--
			return true
		}
	}
	return false
}

func bbMemScanELFFile(ef *elf.File, label string, files sxStrMap, sites, list, counted sxIntMap) (out sxFindings) {
	sorted := slices.Sorted(maps.Keys(files))
	byBase, masked := map[string][]string{}, sxStrMap{}
	for _, rel := range sorted {
		b := filepath.Base(rel)
		byBase[b] = append(byBase[b], rel)
		if sxHasSuffix(rel, ".c") {
			masked[rel] = bbMemMaskC(files[rel])
		}
	}
	syms, _ := ef.Symbols()
	cur := ""
	for _, s := range syms {
		typ := elf.ST_TYPE(s.Info)
		if typ == elf.STT_FILE {
			cur = strings.ReplaceAll(s.Name, "\\", "/")
			if i := strings.Index(cur, "src/"); i >= 0 {
				cur = cur[i:]
			} else if _, ok := files["src/"+cur]; ok {
				cur = "src/" + cur
			} else if !sxContains(cur, "/") {
				if ms := byBase[cur]; len(ms) == 1 {
					cur = ms[0]
				} else if len(ms) > 1 {
					cur = ""
				}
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
		isGlobal := elf.ST_BIND(s.Info) != elf.STB_LOCAL
		src := ""
		if !isGlobal {
			src = cur
		}
		if src == "" || src == "src/occ.c" {
			if found := bbMemFindDef(sorted, masked, s.Name, isGlobal); found != "" {
				src = found
			}
		}
		if src == "" {
			src = label
		}
		if !bbMemSkip(src) {
			if list[src] > 0 {
				if sites != nil && !bbMemConsumeCounted(counted, src, s.Name) {
					sites[src]++
				}
			} else if list[s.Name] > 0 {
				if sites != nil {
					sites[s.Name]++
				}
			} else {
				out = append(out, *hwFail(src, "bb-memory", xsp("ELF %s symbol %s is %d B (>= 4096 B)", secName, s.Name, s.Size), "move into src/memory.c via mem_acquire()"))
			}
		}
	}
	return out
}

func bbMemSkipELFPath(rel string) bool {
	rel = strings.ToLower(strings.ReplaceAll(rel, "\\", "/"))
	segs := strings.Split(rel, "/")
	base := segs[len(segs)-1]
	if sxHasSuffix(base, "dev.elf") || sxHasSuffix(base, "p.elf") {
		return true
	}
	for _, dir := range segs[:len(segs)-1] {
		if dir == "dev" || dir == "playtest" || hp(dir, "dev-") || hp(dir, "dev_") || hp(dir, "playtest-") || hp(dir, "playtest_") {
			return true
		}
	}
	return false
}

func bbMemScanELFBytes(raw []byte, label string, files sxStrMap, sites, list, counted sxIntMap) (sxFindings, bool) {
	if len(raw) == 0 {
		return nil, false
	}
	ef, err := elf.NewFile(bytes.NewReader(raw))
	if err != nil {
		return nil, false
	}
	defer ef.Close()
	return bbMemScanELFFile(ef, label, files, sites, list, counted), true
}

func bbMemScanELF(root string, files sxStrMap, sites, list, counted sxIntMap) (out sxFindings, scanned bool) {
	for _, pat := range []string{"build/*.elf", "build/*/*.elf", "builds/*.elf"} {
		ms, _ := filepath.Glob(filepath.Join(root, pat))
		slices.Sort(ms)
		for _, p := range ms {
			rel, err := filepath.Rel(root, p)
			if err != nil {
				rel = p
			}
			rel = filepath.ToSlash(rel)
			if bbMemSkipELFPath(rel) {
				continue
			}
			if ef, err := elf.Open(p); err == nil {
				out = append(out, bbMemScanELFFile(ef, rel, files, sites, list, counted)...)
				ef.Close()
				scanned = true
			}
		}
	}
	return out, scanned
}

func bbMemScanStageOrDisk(stageElf []byte, hasStage bool, root string, files sxStrMap, sites, list, counted sxIntMap) (sxFindings, bool) {
	if hasStage {
		return bbMemScanELFBytes(stageElf, "release/occ.elf", files, sites, list, counted)
	}
	return bbMemScanELF(root, files, sites, list, counted)
}

func bbMemBssFiles(text string) sxSet {
	out := sxSet{}
	for _, ln := range dataLines(text, xtr, false) {
		if f := strings.Split(ln.text, "\t"); len(f) == 3 && f[1] == "bss" {
			if n, err := strconv.Atoi(xtr(f[2])); err == nil && n > 0 {
				out[f[0]] = true
			}
		}
	}
	return out
}

func bbMemTouchedFindings(changed []string, baseList, headList sxIntMap, approvals string) (out sxFindings) {
	waived := sxSet{}
	for l := range strings.SplitSeq(normNL(approvals), "\n") {
		if f := strings.Fields(l); len(f) == 2 {
			if p, ok := strings.CutPrefix(f[1], "bb-memory/"); ok && f[0] == "waive" {
				waived[p] = true
			} else if f[0] == "mem-exception-keep" {
				waived[f[1]] = true
			}
		}
	}
	type pair struct{ oldP, newP string }
	var items []pair
	for _, raw := range changed {
		raw = xtr(raw)
		if raw == "" {
			continue
		}
		cols := strings.Split(raw, "\t")
		oldP, newP := "", ""
		switch {
		case len(cols) == 1:
			oldP, newP = cols[0], cols[0]
		case len(cols) >= 3 && (hp(cols[0], "R") || hp(cols[0], "C")):
			oldP, newP = cols[1], cols[2]
		case len(cols) >= 2:
			oldP, newP = cols[1], cols[1]
		}
		oldP = strings.ReplaceAll(xtr(oldP), "\\", "/")
		newP = strings.ReplaceAll(xtr(newP), "\\", "/")
		if newP != "" {
			items = append(items, pair{oldP, newP})
		}
	}
	slices.SortFunc(items, func(a, b pair) int {
		if c := strings.Compare(a.newP, b.newP); c != 0 {
			return c
		}
		return strings.Compare(a.oldP, b.oldP)
	})
	seen := sxSet{}
	for _, it := range items {
		if seen[it.newP] || bbMemSkip(it.newP) || (baseList[it.oldP] <= 0 && baseList[it.newP] <= 0) || headList[it.newP] <= 0 {
			continue
		}
		seen[it.newP] = true
		if waived[it.newP] {
			continue
		}
		out = append(out, *hwFail(it.newP, "bb-memory", xsp("touched %s still has %d mem_exceptions.tsv site(s)", it.newP, headList[it.newP]), "migrate into src/memory.c (mem_acquire()) or add standalone grant line: waive bb-memory/"+it.newP))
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
	sites, ctFiles, declFindings, counted := bbMemCountSitesTracked(files)
	bbMemScanGlobals(files, sites, counted)
	var stageElf []byte
	hasStage := false
	if st := e.stage.Load(); st != nil {
		hasStage = true
		if fb := st.head("release"); fb != nil {
			stageElf = fb.A.Elf
		}
	}
	elfFindings, elfScanned := bbMemScanStageOrDisk(stageElf, hasStage, e.Root, files, sites, list, counted)
	declFindings = append(declFindings, elfFindings...)
	if !elfScanned {
		for p := range bbMemBssFiles(listText) {
			if sites[p] == 0 && list[p] > 0 {
				sites[p] = list[p]
			}
		}
	}
	baseCt, approvals := map[string]bbMemContract(nil), ""
	if e.MergeBase != "" {
		declFindings = append(declFindings, bbMemDiffFindings(gitDiff(ctx, e.Root, e.MergeBase, e.Head, "-U0", "src/"), files)...)
		bRaw, _ := e.Git(ctx, "show", e.MergeBase+":"+memContracts)
		_, ap := ownerTexts(ctx, e, runTicket(ctx, e))
		baseCt, _ = parseBBMemContracts(string(bRaw))
		approvals = string(ap)
		bEx, _ := e.Git(ctx, "show", e.MergeBase+":"+memExceptions)
		diffRef := e.MergeBase
		if e.Head != "" {
			diffRef = e.MergeBase + ".." + e.Head
		}
		ch, _ := e.Git(ctx, "diff", "--name-status", "-M", diffRef, "--", "src/")
		baseList, _ := parseBBMemList(string(bEx))
		declFindings = append(declFindings, bbMemTouchedFindings(strings.Split(normNL(string(ch)), "\n"), baseList, list, approvals)...)
	}
	bad = append(bad, ctBad...)
	bad = append(bad, declFindings...)
	for rel, raw := range files {
		if bbMemSkip(rel) || !strings.HasSuffix(rel, ".c") {
			continue
		}
		m := bbMemMaskC(raw)
		if bbMemBannedIoCRe.MatchString(m) {
			bad = append(bad, *hwFail(rel, "bb-memory", "forbidden raw mem_resize()/mem_hwm_tick() outside src/memory.c (#1360 IoC)", "use mem_bind_client()/mem_need()/mem_step_grow() instead"))
		}
		if bbMemZeroStageRe.MatchString(m) {
			bad = append(bad, *hwFail(rel, "bb-memory", "mem_elastic_bind() requires non-zero pf_stage (#1360 IoC)", "pass a non-zero PQ_* stage or migrate to mem_bind_client()"))
		}
	}
	bad = append(bad, judgeBBMemFakeNeed(files)...)
	mmv2, err := bbLoadMMv2(ctx, e)
	if err != nil {
		return nil, err
	}
	bad = append(bad, judgeBBMemStaticPerf(files, mmv2)...)
	bad = append(bad, judgeBBMemStaticPrio(files, mmv2)...)
	for _, ch := range e.Changes {
		if ch.Status == 'D' {
			continue
		}
		if raw, ok := files[ch.Path]; ok {
			for _, f := range judgeBBMemStrictC(ch.Path, raw, ctFiles[ch.Path]) {
				if f.Rule != "bb-memory/fake-need" {
					bad = append(bad, f)
				}
			}
		}
	}
	bad = append(bad, judgeBBMemRules(files, headCt, approvals)...)
	return judgeBBMemory(sites, list, append(bad, judgeBBMemContracts(ctFiles, baseCt, headCt, approvals)...)), nil
}

// validateOptimalityLadderRow enforces Step 0 (#1153/#1378) Optimality Ladder invariants:
// class in {Z_LRU, ELASTIC, RELOCATABLE_CPU, TLSF, PINNED_DMA, FIXED}, floor_b <= ceil_b,
// disk_max_b > 0 iff Z_LRU, and non-empty justification for PINNED_DMA / FIXED.
func validateOptimalityLadderRow(client, cls, just string, floorB, ceilB, diskMaxB int) string {
	if !bbMemLadderClasses[cls] {
		return "bb-memory/ladder-class: invalid ladder class " + cls + " for " + client
	}
	if floorB < 0 || floorB > ceilB || ceilB <= 0 {
		return "bb-memory/ladder-bounds: floor_b > ceil_b for " + client
	}
	if (cls == "Z_LRU" && diskMaxB <= 0) || (cls != "Z_LRU" && diskMaxB != 0) {
		return "bb-memory/ladder-disk: disk_max_b > 0 required iff class==Z_LRU for " + client
	}
	if (cls == "PINNED_DMA" || cls == "FIXED") && bbMemBadEvRe.MatchString(xtr(just)) {
		return "bb-memory/ladder-just: " + cls + " row " + client + " requires non-empty justification"
	}
	return ""
}

// bbLoadMMv2 loads the OXOS mm_v2 kernel module sources (outside src/, so bbLoadSrc does not see them).
func bbLoadMMv2(ctx xctx, e *Env) (sxStrMap, error) {
	t, err := treeOf(ctx, e)
	if err != nil {
		return nil, err
	}
	paths := t.Under("oxos/kernel/modules/mm_v2", ".c", ".h")
	if err = t.Prefetch(ctx, paths); err != nil {
		return nil, err
	}
	out := sxStrMap{}
	for _, p := range paths {
		if out[p], err = t.Text(ctx, p); err != nil {
			return nil, err
		}
	}
	return out, nil
}

// judgeBBMemStaticPerf (#1380/#1490) is fail-closed: any static performance-weight constant or fallback
// (perf_us_per_mb, *us_per_mb*, perf_weight*, static_perf*, ...) in oxos/kernel/modules/mm_v2/ or src/memory.*
// is rejected. Performance-adaptive memory logic must read ONLY the live profiler (pf_cost_us / pf_stage).
func judgeBBMemStaticPerf(srcFiles, mmv2 sxStrMap) (out sxFindings) {
	scan := sxStrMap{}
	for p, s := range mmv2 {
		scan[p] = s
	}
	for p, s := range srcFiles {
		if hp(p, "src/memory.") {
			scan[p] = s
		}
	}
	for _, rel := range slices.Sorted(maps.Keys(scan)) {
		if m := bbMemStaticPerfRe.FindString(bbMemMaskC(scan[rel])); m != "" {
			out = append(out, *hwFail(rel, "bb-memory/static-perf", "static performance constant '"+m+"' forbidden (#1380/#1490: zero static perf constants)", "delete it; read live profiler cost via pf_stage -> pf_cost_us (oxos_mm_v2_sync_pf_us)"))
		}
	}
	return out
}

// judgeBBMemStaticPrio (#1380) is fail-closed: any static/constant priority identifier
// (base_prio, eff_prio, MEM_PRIO_*, MEM_FLAG_PRIO_MASK, mem_set_priority, mem_temp_bump, OXOS_MM_PRIO_*)
// anywhere in src/ or oxos/kernel/modules/mm_v2/ is rejected. Deflation order must derive solely from
// the owner-rated (vis, play) table (mm_feat_imp[]) plus live profiler measurements (pf_us[pf_stage]).
func judgeBBMemStaticPrio(srcFiles, mmv2 sxStrMap) (out sxFindings) {
	scan := sxStrMap{}
	for p, s := range mmv2 {
		scan[p] = s
	}
	for p, s := range srcFiles {
		if strings.HasSuffix(p, ".c") || strings.HasSuffix(p, ".h") {
			scan[p] = s
		}
	}
	for _, rel := range slices.Sorted(maps.Keys(scan)) {
		if m := bbMemStaticPrioRe.FindString(bbMemMaskC(scan[rel])); m != "" {
			out = append(out, *hwFail(rel, "bb-memory/static-prio", "static priority identifier '"+m+"' forbidden (#1380: zero static priorities; rank strictly by live profiler + owner vis/play ratings)", "delete it; pass parent_feat (MM_FEAT_*) + live pf_stage (PQ_*) and rank via mm_keep_score()"))
		}
	}
	return out
}
// judgeBBMemFakeNeed (#1378) bans mem_need() passing granted_bytes/cur_bytes/alloc_bytes
// across all non-exempt C files repo-wide so idle-decay shrinking can never be defeated.
func judgeBBMemFakeNeed(files sxStrMap) (out sxFindings) {
	for _, rel := range slices.Sorted(maps.Keys(files)) {
		if bbMemSkip(rel) || !strings.HasSuffix(rel, ".c") {
			continue
		}
		if bbMemFakeNeedRe.MatchString(bbMemMaskC(files[rel])) {
			out = append(out, *hwFail(rel, "bb-memory/fake-need", "mem_need() must pass live element demand, never granted/cur_bytes/alloc_bytes (#1378)", "compute actual live used/needed elements before calling mem_need()"))
		}
	}
	return out
}

// judgeBBMemStrictC checks Step 0 rules on changed C source files outside src/memory.c & oxos_mm_v2:
// (1) fake mem_need(h, granted/cur_bytes/alloc_bytes), (2) raw allocators, (3) static .bss/.data > 4 KiB.
func judgeBBMemStrictC(rel, raw string, contracted bool) (out sxFindings) {
	if bbMemSkip(rel) || !strings.HasSuffix(rel, ".c") {
		return nil
	}
	m := bbMemMaskC(raw)
	if bbMemFakeNeedRe.MatchString(m) {
		out = append(out, *hwFail(rel, "bb-memory/fake-need", "mem_need() must pass live element demand, never granted/cur_bytes/alloc_bytes (#1153)", "compute actual live used/needed elements before calling mem_need()"))
	}
	if bbMemRawAllocRe.MatchString(m) {
		out = append(out, *hwFail(rel, "bb-memory/raw-alloc", "raw kernel/libc allocator banned outside src/memory.c and oxos/kernel/modules/mm_v2/ (#1378)", "route through mem_bind_client() / oxos_mm_v2"))
	}
	if !contracted {
		for _, sm := range bbMemStaticArrRe.FindAllStringSubmatch(m, -1) {
			if bbMemConstRe.MatchString(sm[0]) {
				continue
			}
			n, _ := strconv.Atoi(sm[2])
			elem := 4
			if bbMemByteTypes[sm[1]] {
				elem = 1
			} else if sm[1] == "u16" || sm[1] == "uint16_t" {
				elem = 2
			}
			if n*elem > 4096 {
				out = append(out, *hwFail(rel, "bb-memory/static-bss", "static .bss/.data array > 4 KiB outside contracted buffers (#1378)", "bind buffer via oxos_mm_v2 / mem_bind_client()"))
			}
		}
	}
	return out
}
