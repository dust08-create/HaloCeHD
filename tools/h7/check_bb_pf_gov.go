package main

import (
	"context"
	"maps"
	"regexp"
	"slices"
	"strconv"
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
	bbPfModule    = setOf("src/pf.c", "src/pf.h", "src/pf_q.h", "src/pf_ov.c", "src/pf_contract.h")
	bbGovModule   = setOf("src/gov.c", "src/gov.h", "src/gov_contract.h")
	bbGovClasses  = setOf("pf", "gov", "shadow")
	bbPfWriteRe   = regexp.MustCompile(`\bPF_(?:SPAN|R0|T0|ADD|LEAF)\s*\(\s*(PQ_[A-Z0-9_]+)`)
	bbPfCycRe     = regexp.MustCompile(`\bpf_cyc\s*\[`)
	bbPfShadowRe  = regexp.MustCompile(`\bstatic\b[^;=\n]*\b[A-Za-z_][A-Za-z0-9_]*(?:cyc|avg|ema|usec|fps)[A-Za-z0-9_]*\s*(?:=|\[\s*\d+)`)
	bbGovDirectRe = regexp.MustCompile(`\b(?:pf_mean|gov_last[A-Za-z0-9_]*|st_fps10|dv_avail_min|mem_free)\b`)
	bbLrTabRe     = regexp.MustCompile(`(?s)\blr_tab\s*\[\s*\]\s*=\s*\{(.*?)\};`)
	bbLrRowRe     = regexp.MustCompile(`\{([^{}]+)\}`)
	bbPqRe        = regexp.MustCompile(`\b(PQ_[A-Z0-9_]+)\b`)
	bbGovLevRe    = regexp.MustCompile(`\b(GOV_LEV_[A-Z0-9_]+)\b`)
)

func init() {
	registerCheck(&Check{
		ID:     "bb-pf-gov",
		Short:  "profiler single-writer PQ_* / no pf_cyc[] shadows; governor no self-throttling & lr_tab checks",
		Rule:   "#1153, backbone.md §3.3, §3.5, §6.3",
		Inputs: []string{"src/**/*.c", "src/**/*.h", govExceptions},
		Run:    checkBBPfGov,
	})
}

func bbPfGovMaskC(text string) string {
	return sxCMaskRe.ReplaceAllStringFunc(text, func(s string) string {
		if s[0] == '/' {
			return sxBlank(s)
		}
		return s
	})
}

func bbPfGovScan(files map[string]string) (map[string]int, []Finding) {
	sites := map[string]int{}
	var findings []Finding
	pqWriters := map[string]map[string]bool{}
	levUsed := map[string]bool{}
	masked := map[string]string{}

	for _, rel := range slices.Sorted(maps.Keys(files)) {
		if (!strings.HasSuffix(rel, ".c") && !strings.HasSuffix(rel, ".h")) || strings.HasPrefix(rel, "src/dev/") {
			continue
		}
		m := bbPfGovMaskC(files[rel])
		masked[rel] = m
		if !bbGovModule[rel] {
			for _, lm := range bbGovLevRe.FindAllStringSubmatch(m, -1) {
				levUsed[lm[1]] = true
			}
		}
		if !bbPfModule[rel] {
			seenPQ := map[string]bool{}
			for _, pm := range bbPfWriteRe.FindAllStringSubmatch(m, -1) {
				pq := pm[1]
				if seenPQ[pq] {
					continue
				}
				seenPQ[pq] = true
				if pqWriters[pq] == nil {
					pqWriters[pq] = map[string]bool{}
				}
				pqWriters[pq][rel] = true
			}
			n := len(bbPfCycRe.FindAllStringIndex(m, -1))
			n += len(bbPfShadowRe.FindAllStringIndex(m, -1))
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
			findings = append(findings, Finding{
				File: ws[0], Rule: "bb-pf-gov",
				Msg: xsp("MULTI-WRITER %s written in %d files: %s", pq, len(ws), strings.Join(ws, ", ")),
				Fix: "keep a single owning writer file per PQ_* meter ID",
			})
		}
	}

	if govText, ok := masked["src/gov.c"]; ok {
		if tab := bbLrTabRe.FindStringSubmatch(govText); len(tab) == 2 {
			meterOwner := map[string]string{}
			for _, rm := range bbLrRowRe.FindAllStringSubmatch(tab[1], -1) {
				row := rm[1]
				parts := strings.Split(row, ",")
				if len(parts) < 4 {
					findings = append(findings, Finding{
						File: "src/gov.c", Rule: "bb-pf-gov",
						Msg: "lr_tab row incomplete (need axis, step range, apply callback, PQ_* meter): {" + strings.TrimSpace(row) + "}",
						Fix: "populate all required lr_tab fields (axis, max_lv, apply_cb, PQ_* meter)",
					})
					continue
				}
				if strings.Contains(row, "NULL") {
					findings = append(findings, Finding{
						File: "src/gov.c", Rule: "bb-pf-gov",
						Msg: "lr_tab row has NULL callback or meter: {" + strings.TrimSpace(row) + "}",
						Fix: "provide non-NULL apply callback and valid PQ_* meter",
					})
				}
				if pm := bbPqRe.FindStringSubmatch(row); len(pm) == 2 {
					pq := pm[1]
					if pq == "PQ_REST" {
						findings = append(findings, Finding{
							File: "src/gov.c", Rule: "bb-pf-gov",
							Msg: "lr_tab row points to PQ_REST: {" + strings.TrimSpace(row) + "}",
							Fix: "assign a dedicated non-REST PQ_* meter",
						})
					} else if prev, dup := meterOwner[pq]; dup {
						findings = append(findings, Finding{
							File: "src/gov.c", Rule: "bb-pf-gov",
							Msg: xsp("lr_tab overlapping meter %s shared by %s and %s", pq, prev, strings.TrimSpace(parts[0])),
							Fix: "assign distinct non-overlapping PQ_* meters per lever",
						})
					} else {
						meterOwner[pq] = strings.TrimSpace(parts[0])
					}
				}
				if lm := bbGovLevRe.FindStringSubmatch(row); len(lm) == 2 && !levUsed[lm[1]] {
					findings = append(findings, Finding{
						File: "src/gov.c", Rule: "bb-pf-gov",
						Msg: xsp("UNWIRED lever %s has no reader outside src/gov.c", lm[1]),
						Fix: "wire gov_level(" + lm[1] + ") at its feature site or remove the dead lever",
					})
				}
			}
		}
	}
	return sites, findings
}

func parseBBGovList(text string) (map[string]int, []Finding) {
	list := map[string]int{}
	var bad []Finding
	for _, ln := range dataLines(text, strings.TrimSpace, false) {
		f := strings.Split(ln.text, "\t")
		n, err := 0, error(nil)
		if len(f) == 3 {
			n, err = strconv.Atoi(strings.TrimSpace(f[2]))
		}
		if len(f) != 3 || err != nil || n < 0 || !bbGovClasses[f[1]] {
			bad = append(bad, Finding{
				File: govExceptions, Line: ln.no, Rule: "bb-pf-gov",
				Msg: "not `path<TAB>pf|gov|shadow<TAB>sites`: " + ln.text,
				Fix: "write path, TAB, class (pf, gov or shadow), TAB, integer site count",
			})
			continue
		}
		list[f[0]] += n
	}
	return list, bad
}

func judgeBBPfGov(sites, list map[string]int, extra []Finding) []Finding {
	out := append([]Finding(nil), extra...)
	for _, p := range slices.Sorted(maps.Keys(sites)) {
		n := sites[p]
		maxSites, ok := list[p]
		switch {
		case !ok:
			out = append(out, Finding{
				File: p, Rule: "bb-pf-gov",
				Msg: xsp("NEW: %d pf_cyc/shadow/self-throttle site(s), not on exception list", n),
				Fix: "read timing via profiling API and quality via gov_level(); " + govExceptions + " only shrinks",
			})
		case n > maxSites:
			out = append(out, Finding{
				File: p, Rule: "bb-pf-gov",
				Msg: xsp("GREW: %d site(s), exception list says %d", n, maxSites),
				Fix: "remove new direct pf_cyc[]/pf_mean/gov_last/fps/free-mem reads",
			})
		}
	}
	for _, p := range slices.Sorted(maps.Keys(list)) {
		if _, ok := sites[p]; !ok {
			out = append(out, Finding{
				File: govExceptions, Rule: "bb-pf-gov",
				Msg: xsp("STALE %s: listed with %d site(s), none left", p, list[p]),
				Fix: "delete that line from " + govExceptions,
			})
		}
	}
	return out
}

func checkBBPfGov(ctx context.Context, e *Env) ([]Finding, error) {
	t, err := treeOf(ctx, e)
	if err != nil {
		return nil, err
	}
	paths := t.Under("src", ".c", ".h")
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
	if t.set[govExceptions] {
		if listText, err = t.Text(ctx, govExceptions); err != nil {
			return nil, err
		}
	}
	list, bad := parseBBGovList(listText)
	sites, ruleFindings := bbPfGovScan(files)
	return judgeBBPfGov(sites, list, append(bad, ruleFindings...)), nil
}
