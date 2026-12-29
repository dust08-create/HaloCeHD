package main

import (
	"maps"
	"slices"
	"strings"
)

// bb-pf-gov (#1153, backbone.md §3.3, §3.5, §6.3; modeled on check_meter.go):
// Profiler rules:
//   - Single-writer check per PQ_* ID across feature files (PF_SPAN/PF_R0/PF_T0/PF_ADD/PF_LEAF).
//   - Ban direct pf_cyc[ reads and private timing shadow arrays/averages outside pf.c/pf_ov.c.
// Governor rules:
//   - Ban self-throttling reads (pf_mean, gov_last, st_fps10, dv_avail_min, mem_free) in feature
//     files unless grandfathered in shrink-only tools/h7/data/gov_exceptions.tsv (`path<TAB>pf|gov|shadow<TAB>sites`).
//   - Validate lr_tab[] rows declare axis, step range, non-NULL apply callback, non-overlapping PQ_*
//     meter, and flag levers with no reader outside src/gov.c.

const govExceptions = "tools/h7/data/gov_exceptions.tsv"

var (
	bbPfModule       = setOf("src/pf.c", "src/pf.h", "src/pf_q.h", "src/pf_ov.c", "src/pf_contract.h")
	bbGovModule      = setOf("src/gov.c", "src/gov.h", "src/gov_v2.c", "src/gov_v2.h", "src/gov_contract.h")
	bbGovClasses     = setOf("pf", "gov", "shadow")
	bbPfWriteRe      = sxRe(`\bPF_(?:SPAN|R0|T0|ADD|LEAF)\s*\(\s*(PQ_[A-Z0-9_]+)`)
	bbPfAnyWrRe      = sxRe(`\bPF_(?:SPAN|R0|T0|ADD|LEAF)\s*\(\s*(?:PQ_)?([A-Z0-9_]+)`)
	bbPfCycRe        = sxRe(`\bpf_cyc\s*\[`)
	bbPfShadowRe     = sxRe(`\bstatic\b[^;=\n]*\b[A-Za-z_][A-Za-z0-9_]*(?:cyc|avg|ema|usec|fps)[A-Za-z0-9_]*\s*(?:=|\[\s*\d+)`)
	bbGovDirectRe    = sxRe(`\b(?:pf_mean|gov_last[A-Za-z0-9_]*|st_fps10|dv_avail_min|mem_free)\b`)
	bbLrTabRe        = sxRe(`(?s)\blr_tab\s*\[[^\]]*\][^{=]*=\s*\{(.*?)\};`)
	bbLrRowRe        = sxRe(`\{([^{}]+)\}`)
	bbPqRe           = sxRe(`\b(PQ_[A-Z0-9_]+)\b`)
	bbGovLevRe       = sxRe(`\b(GOV_LEV_[A-Z0-9_]+)\b`)
	bbGovCacheRe     = sxRe(`(?s)\bgov_cache_register\s*\(([^;]*?)\)`)
	bbGovLvWrRe      = sxRe(`(?:\+\+|--)\s*\bgov_lv\s*\[[^\]]*\]|\bgov_lv\s*\[[^\]]*\]\s*(?:[+\-*/%&|^]=|=[^=]|\+\+|--)`)
	bbMemGovStRe     = sxRe(`\bmem_gov_step\s*\(`)
	bbGovConstKnobRe = sxRe(`\bstatic\s+const\s+gov2_knob_t\b`)
	bbGovDefTabRe    = sxRe(`(?s)\bgov2_knob_defaults\s*\[[^\]]*\][^{=]*=\s*\{(.*?)\};`)
	bbGovSaveInitRe  = sxRe(`\.(?:step_)?save_us\s*=\s*[1-9]\d*`)
	bbGovSetTernRe   = sxRe(`\bgov2_set_(?:save[A-Za-z0-9_]*|live_est)\s*\([^;]*\?[^;]*:\s*[1-9]\d*[uUlL]*\s*\)`)
	bbGovSetLitRe    = sxRe(`\bgov2_set_(?:save[A-Za-z0-9_]*|live_est)\s*\([^();]*,\s*[1-9]\d*[uUlL]*\s*\)`)
	bbGovSetNzRe     = sxRe(`\bgov2_set_save_nz\b`)
	bbGovHardHyRe    = sxRe(`\bGR_HYV\b|\bgr_hyf\s*=\s*[1-9]`)
)

func init() {
	registerCheck(&Check{
		ID:     "bb-pf-gov",
		Short:  "profiler single-writer PQ_* / no pf_cyc[] shadows; governor no self-throttling & lr_tab checks",
		Rule:   "#1153, backbone.md §3.3, §3.5, §6.3",
		Inputs: sxStrs{"src/**/*.c", "src/**/*.h", govExceptions},
		Run:    checkBBPfGov,
	})
}

func bbPfGovScan(files sxStrMap) (sxIntMap, sxFindings) {
	sites := sxIntMap{}
	var findings sxFindings
	pqWriters := map[string]sxSet{}
	anyWriters := sxSet{}
	cacheMeters := map[string]string{}
	levUsed := sxSet{}
	masked := sxStrMap{}

	for _, rel := range slices.Sorted(maps.Keys(files)) {
		if (!sxHasSuffix(rel, ".c") && !sxHasSuffix(rel, ".h")) || hp(rel, "src/dev/") {
			continue
		}
		m := bbMemMaskC(files[rel])
		masked[rel] = m
		if strings.HasPrefix(rel, "src/gov") {
			findings = append(findings, bbGovCheckNoHardcodedCosts(rel, m)...)
		}
		if !bbGovModule[rel] {
			for _, lm := range bbGovLevRe.FindAllStringSubmatch(m, -1) {
				levUsed[lm[1]] = true
			}
		}
		if !bbPfModule[rel] {
			for _, pm := range bbPfWriteRe.FindAllStringSubmatch(m, -1) {
				pq := pm[1]
				if pqWriters[pq] == nil {
					pqWriters[pq] = sxSet{}
				}
				pqWriters[pq][rel] = true
			}
			for _, pm := range bbPfAnyWrRe.FindAllStringSubmatch(m, -1) {
				anyWriters["PQ_"+pm[1]] = true
			}
			if !bbGovModule[rel] {
				if !hp(rel, "src/playtest/") && bbGovLvWrRe.MatchString(m) {
					findings = append(findings, *hwFail(rel, "bb-pf-gov", "direct write to gov_lv[] outside src/gov.c", "route all lever state changes through src/gov.c lr_tab[]"))
				}
				if rel != "src/memory.c" && rel != "src/memory.h" && bbMemGovStRe.MatchString(m) {
					findings = append(findings, *hwFail(rel, "bb-pf-gov", "raw mem_gov_step() call outside src/gov.c", "delegate elastic memory stepping to src/gov.c gov_mem_arbiter_tick()"))
				}
				for _, cm := range bbGovCacheRe.FindAllStringSubmatch(m, -1) {
					args := cm[1]
					if sxContains(args, "mem_handle_t") {
						continue
					}
					pqs := bbPqRe.FindAllStringSubmatch(args, -1)
					if len(pqs) == 0 || pqs[len(pqs)-1][1] == "PQ_NONE" || pqs[len(pqs)-1][1] == "PQ_REST" {
						findings = append(findings, *hwFail(rel, "bb-pf-gov", "gov_cache_register missing dedicated non-NONE/non-REST PQ_* meter", "pass a dedicated single-writer PQ_* cache-miss meter"))
					} else {
						q := pqs[len(pqs)-1][1]
						if prev, dup := cacheMeters[q]; dup && prev != rel {
							findings = append(findings, *hwFail(rel, "bb-pf-gov", xsp("gov_cache_register duplicate meter %s also used by %s", q, prev), "assign a distinct PQ_* meter per elastic cache client"))
						}
						cacheMeters[q] = rel
					}
				}
			}
			n := len(bbPfCycRe.FindAllStringIndex(m, -1)) + len(bbPfShadowRe.FindAllStringIndex(m, -1))
			if !bbGovModule[rel] {
				n += len(bbGovDirectRe.FindAllStringIndex(m, -1))
			}
			if n > 0 {
				sites[rel] = n
			}
		}
	}

	for _, pq := range slices.Sorted(maps.Keys(pqWriters)) {
		if len(pqWriters[pq]) > 1 {
			ws := slices.Sorted(maps.Keys(pqWriters[pq]))
			findings = append(findings, *hwFail(ws[0], "bb-pf-gov", xsp("MULTI-WRITER %s written in %d files: %s", pq, len(ws), sxJoin(ws, ", ")), "keep a single owning writer file per PQ_* meter ID"))
		}
	}
	for _, q := range slices.Sorted(maps.Keys(cacheMeters)) {
		if !anyWriters[q] {
			findings = append(findings, *hwFail(cacheMeters[q], "bb-pf-gov", xsp("UNMEASURED gov_cache_register meter %s has no PF_* writer", q), "instrument the cache miss/rebuild path with PF_T0/PF_T1("+strings.TrimPrefix(q, "PQ_")+")"))
		}
	}

	if govText, ok := masked["src/gov.c"]; ok {
		if tab := bbLrTabRe.FindStringSubmatch(govText); len(tab) == 2 {
			meterOwner := sxStrMap{}
			pathOwner := sxStrMap{}
			addGov := func(msg, fix string) {
				findings = append(findings, *hwFail("src/gov.c", "bb-pf-gov", msg, fix))
			}
			for _, rm := range bbLrRowRe.FindAllStringSubmatch(tab[1], -1) {
				row := rm[1]
				parts := strings.Split(row, ",")
				if len(parts) < 4 {
					addGov("lr_tab row incomplete (need axis, step range, apply callback, PQ_* meter): {"+xtr(row)+"}",
						"populate all required lr_tab fields (axis, max_lv, apply_cb, PQ_* meter)")
					continue
				}
				if sxContains(row, "NULL") {
					addGov("lr_tab row has NULL callback or meter: {"+xtr(row)+"}",
						"provide non-NULL apply callback and valid PQ_* meter")
				}
				isPath := xtr(parts[0]) == "LR_FPATH"
				isFcl := xtr(parts[0]) == "LR_FCL"
				hasCPU := sxContains(row, "LR_CPU")
				hasGPU := sxContains(row, "LR_GPU")
				pqs := bbPqRe.FindAllStringSubmatch(row, -1)
				qCPU, qGPU := "", ""
				if len(pqs) >= 1 {
					qCPU = pqs[0][1]
				}
				if len(pqs) >= 2 {
					qGPU = pqs[1][1]
				}
				for _, pm := range pqs {
					if pm[1] == "PQ_REST" {
						addGov("lr_tab row points to PQ_REST: {"+xtr(row)+"}",
							"assign a dedicated non-REST PQ_* meter")
					}
				}
				if qCPU != "" && qCPU != "PQ_NONE" && qCPU != "PQ_REST" {
					own := meterOwner
					if isPath {
						own = pathOwner
					}
					if prev, dup := own[qCPU]; dup {
						addGov(xsp("lr_tab overlapping meter %s shared by %s and %s", qCPU, prev, xtr(parts[0])),
							"assign distinct non-overlapping PQ_* meters per lever")
					} else {
						own[qCPU] = xtr(parts[0])
					}
				}
				if !sxContains(row, "GK_NONE") && (qCPU == "" || qCPU == "PQ_NONE" || qCPU == "PQ_REST") && (qGPU == "" || qGPU == "PQ_NONE" || qGPU == "PQ_REST") && !sxContains(row, "PHB(") {
					addGov("lr_tab lever missing dedicated PQ_* stage cost: {"+xtr(row)+"}", "register a dedicated non-NONE/non-REST PQ_* stage meter or PHB(...) phase mask for every governor lever")
				}
				if (isPath || isFcl) && hasCPU && (qCPU == "" || qCPU == "PQ_NONE" || qCPU == "PQ_REST") {
					addGov("lr_tab CPU lever missing dedicated PQ_* CPU meter: {"+xtr(row)+"}", "assign an isolated CPU PQ_* meter")
				}
				if hasGPU {
					hasPhase := sxContains(row, "PHB(") || sxContains(row, "0x")
					hasQGPU := qGPU != "" && qGPU != "PQ_NONE" && qGPU != "PQ_REST"
					if isPath && !hasQGPU {
						addGov("lr_tab GPU path lever missing dedicated PQ_* GPU meter: {"+xtr(row)+"}", "assign an isolated GPU span meter (e.g. PQ_CULL_GPU / PQ_SEAM_GPU)")
					} else if !hasQGPU && !hasPhase {
						addGov("lr_tab GPU lever missing GPU meter or phase mask: {"+xtr(row)+"}", "assign a dedicated PQ_* GPU meter or PHB(...) phase mask")
					}
				}
				if lm := bbGovLevRe.FindStringSubmatch(row); len(lm) == 2 && !levUsed[lm[1]] {
					addGov(xsp("UNWIRED lever %s has no reader outside src/gov.c", lm[1]),
						"wire gov_level("+lm[1]+") at its feature site or remove the dead lever")
				}
			}
		}
	}
	return sites, findings
}

func bbGovCheckNoHardcodedCosts(rel, masked string) sxFindings {
	var out sxFindings
	fail := func(msg, fix string) {
		out = append(out, *hwFail(rel, "bb-pf-gov", "no-hardcoded-costs: "+msg, fix))
	}
	if bbGovConstKnobRe.MatchString(masked) {
		fail("static const gov2_knob_t table carries hardcoded step_save_us costs",
			"use gov2_knob_spec_t (no microsecond fields) and populate step_save_us at runtime via live profiler + EWMA")
	}
	if tab := bbGovDefTabRe.FindStringSubmatch(masked); len(tab) == 2 {
		for _, rm := range bbLrRowRe.FindAllStringSubmatch(tab[1], -1) {
			row := rm[1]
			if len(strings.Split(row, ",")) >= 5 || bbGovSaveInitRe.MatchString(row) {
				fail("gov2_knob_defaults row contains hardcoded microsecond cost: {"+xtr(row)+"}",
					"remove step_save_us/save_us initializer; seed from live profiler and online EWMA gain ID")
			}
		}
	}
	if bbGovSaveInitRe.MatchString(masked) && !bbGovDefTabRe.MatchString(masked) {
		fail("hardcoded non-zero .step_save_us/.save_us initializer",
			"initialize step_save_us to 0 and learn live via profiler + online EWMA gain ID")
	}
	if bbGovSetTernRe.MatchString(masked) {
		fail("hardcoded numeric microsecond fallback ternary in gov2_set_save*/gov2_set_live_est",
			"pass 0u when unmeasured instead of a hardcoded microsecond constant")
	}
	if bbGovSetLitRe.MatchString(masked) {
		fail("hardcoded non-zero microsecond literal passed to gov2_set_save*/gov2_set_live_est",
			"pass live profiler measurements only (0u when unmeasured)")
	}
	if bbGovSetNzRe.MatchString(masked) {
		fail("gov2_set_save_nz retains stale/hardcoded prior costs",
			"call gov2_set_live_est() directly with live profiler values (0u when unmeasured)")
	}
	if bbGovHardHyRe.MatchString(masked) {
		fail("hardcoded upscale microsecond constant (GR_HYV / non-zero gr_hyf init)",
			"initialize gr_hyf = 0.0f and learn upscale cost strictly from live gov_hy_us")
	}
	return out
}

func parseBBGovList(text string) (sxIntMap, sxFindings) {
	return parseBBList(text, govExceptions, "bb-pf-gov", "pf|gov|shadow", "write path, TAB, class (pf, gov or shadow), TAB, integer site count", bbGovClasses)
}

func judgeBBPfGov(sites, list sxIntMap, extra sxFindings) sxFindings {
	return judgeBBSites(sites, list, extra, "bb-pf-gov", govExceptions,
		"NEW: %d pf_cyc/shadow/self-throttle site(s), not on exception list",
		"read timing via profiling API and quality via gov_level(); "+govExceptions+" only shrinks",
		"GREW: %d site(s), exception list says %d",
		"remove new direct pf_cyc[]/pf_mean/gov_last/fps/free-mem reads")
}

func checkBBPfGov(ctx xctx, e *Env) (sxFindings, error) {
	files, listText, _, err := bbLoadSrc(ctx, e, govExceptions, "", ".c", ".h")
	if err != nil {
		return nil, err
	}
	list, bad := parseBBGovList(listText)
	sites, ruleFindings := bbPfGovScan(files)
	return judgeBBPfGov(sites, list, append(bad, ruleFindings...)), nil
}
