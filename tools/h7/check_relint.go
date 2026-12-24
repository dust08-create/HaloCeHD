package main

import (
	"context"
	"regexp"
	"slices"
	"strconv"
	"strings"
)

// relint (was `tools/re lint`; ported from git:archive/gate-pre-h7:gate/crates/checks/src/relint.rs): the git-authored RE ledger
// re/names.tsv is valid (8-hex-digit addresses, trust and evidence on every row, a kind, no duplicate address or
// name, q_ names provisional) and names every absolute stock symbol of src/stock/stock.h. Runs when either file
// changes. The first problem is the finding, in the Rust twin's words.

const (
	reNames = "re/names.tsv"
	reStock = "src/stock/stock.h"
	reImage = "src/recipe/image.tsv"
)

var (
	reTrust  = setOf("hw-verified", "reviewed", "provisional")
	reKinds  = setOf("func", "data", "label", "unknown")
	reLegacy = []string{"addr", "name", "signature", "comment"}
)

func init() {
	registerCheck(&Check{
		ID:     "relint",
		Short:  "re/names.tsv is a valid ledger and names every absolute stock symbol",
		Rule:   "RE ledger (tools/re lint, D-proc-81)",
		Inputs: []string{reNames, reStock, reImage},
		Run:    checkRelint,
	})
}

// reUnescape reads `\\`, `\t`, `\n`, `\r`.
func reUnescape(v string) string {
	return strings.NewReplacer(`\\`, `\`, `\t`, "\t", `\n`, "\n", `\r`, "\r").Replace(v)
}

func reEscape(v string) string {
	return strings.NewReplacer("\\", "\\\\", "\t", "\\t", "\r", "\\r", "\n", "\\n").Replace(v)
}

type reRow map[string]string

func reReadTSV(path, text string) ([]reRow, error) {
	var header []string
	var rows []reRow
	for i, line := range pySplitLines(text) {
		number := i + 1
		if pyStrip(line) == "" {
			continue
		}
		if rest, ok := strings.CutPrefix(line, "#"); ok {
			cells := strings.Split(pyStrip(rest), "\t")
			if cells[0] == "addr" && len(cells) > 1 {
				header = nil
				for _, v := range cells {
					switch {
					case strings.HasPrefix(v, "kind("):
						v = "kind"
					case strings.HasPrefix(v, "confidence("):
						v = "confidence"
					case v == "note/evidence":
						v = "note"
					}
					header = append(header, v)
				}
			}
			continue
		}
		parts := strings.Split(line, "\t")
		cells := make([]string, len(parts))
		for k, p := range parts {
			cells[k] = reUnescape(p)
		}
		if header == nil {
			switch cells[0] {
			case "addr", "index", "entry", "from_func":
				header = cells
				continue
			}
			header = reLegacy
		}
		if len(cells) > len(header) {
			return nil, xef("%s:%d: too many fields", path, number)
		}
		if slices.Contains(header, "trust") && len(cells) != len(header) {
			return nil, xef("%s:%d: missing provenance fields", path, number)
		}
		r := reRow{}
		for k, c := range cells {
			r[header[k]] = c
		}
		rows = append(rows, r)
	}
	return rows, nil
}

func reHex(s string) (uint64, error) {
	t := strings.ReplaceAll(pyStrip(s), "_", "")
	t = strings.TrimPrefix(strings.TrimPrefix(t, "0x"), "0X")
	v, err := strconv.ParseUint(t, 16, 64)
	if err != nil {
		return 0, xef("invalid literal for int() with base 16: '%s'", s)
	}
	return v, nil
}

var (
	reStockDef = regexp.MustCompile(`^\s*#define\s+(STK_\w+)\s+(0x[0-9a-fA-F]+)[uUlL]*\b`)
	reAddr8    = regexp.MustCompile(`^(?:0x)?[0-9a-fA-F]{8}$`)
)

type stockSym struct {
	Addr uint64
	Name string
	Line int
}

// reStockSymbols lists every absolute stock VA `#define STK_x 0x...` in [0x10000, 0x3b5000).
func reStockSymbols(text string) []stockSym {
	var out []stockSym
	for i, line := range pySplitLines(text) {
		m := reStockDef.FindStringSubmatch(line)
		if m == nil {
			continue
		}
		if a, err := reHex(m[2]); err == nil && a >= 0x10000 && a < 0x3b5000 {
			out = append(out, stockSym{a, m[1], i + 1})
		}
	}
	return out
}

// relintJudge returns the first problem, or "" when the ledger is valid.
func relintJudge(namesText, stockText string) string {
	rows, err := reReadTSV(reNames, namesText)
	if err != nil {
		return err.Error()
	}
	for _, r := range rows {
		if !reAddr8.MatchString(r["addr"]) {
			return "address must have 8 hex digits: " + r["addr"]
		}
		if !reTrust[r["trust"]] || pyStrip(r["evidence"]) == "" {
			return "invalid trust or empty evidence"
		}
		if k, ok := r["kind"]; !ok || !reKinds[k] {
			return "invalid or missing kind: " + r["kind"]
		}
	}
	seen := map[uint64]bool{}
	byName := map[string]uint64{}
	for _, r := range rows {
		a, err := reHex(r["addr"])
		if err != nil {
			return err.Error()
		}
		if seen[a] || pyStrip(r["name"]) == "" {
			return "duplicate address or empty name: " + r["addr"]
		}
		seen[a] = true
		if other, ok := byName[r["name"]]; ok && other != a {
			return xsp("name %s used at two addresses: %08x, %08x", r["name"], other, a)
		}
		byName[r["name"]] = a
		if strings.HasPrefix(r["name"], "q_") && r["trust"] != "provisional" {
			return "q_ names must remain provisional (rename after review)"
		}
	}
	var missing []string
	syms := reStockSymbols(stockText)
	for _, s := range syms {
		if !seen[s.Addr] {
			missing = append(missing, xsp("%s=0x%08x (line %d)", s.Name, s.Addr, s.Line))
		}
	}
	if len(missing) > 0 {
		return "stock symbols missing from ledger: " + strings.Join(missing, ", ")
	}
	return ""
}

func checkRelint(ctx context.Context, e *Env) ([]Finding, error) {
	t, err := treeOf(ctx, e)
	if err != nil {
		return nil, err
	}
	texts, miss, err := t.requireTexts(ctx, "relint", reNames, reStock)
	if err != nil || miss != nil {
		return miss, err
	}
	if msg := relintJudge(texts[0], texts[1]); msg != "" {
		file := reNames
		if strings.HasPrefix(msg, "stock symbols missing") {
			file = reStock
		}
		return []Finding{{File: file, Rule: "relint", Msg: reEscape(msg),
			Fix: "fix the first problem named, then rerun h7 check relint: every stock symbol needs a ledger row in re/names.tsv (8-hex addr, trust, evidence, kind)"}}, nil
	}
	return checkImageRETargets(ctx, e, texts[0])
}

func checkImageREDiff(diffText, imageText, namesText string) []Finding {
	rows, err := reReadTSV(reNames, namesText)
	if err != nil {
		return []Finding{{File: reNames, Rule: "relint/image-re", Msg: err.Error(), Fix: "verify with re.exe and fix re/names.tsv"}}
	}
	exact, funcs := map[uint64]bool{}, []uint64(nil)
	for _, r := range rows {
		va, err := reHex(r["addr"])
		if err != nil {
			continue
		}
		ev := pyStrip(r["evidence"])
		tr := pyStrip(r["trust"])
		exact[va] = (tr == "reviewed" || tr == "hw-verified") && ev != "" && ev != "-"
		if pyStrip(r["kind"]) == "func" {
			funcs = append(funcs, va)
		}
	}
	slices.Sort(funcs)
	var spans [][2]uint64
	for _, l := range pySplitLines(imageText) {
		k, v, ok := strings.Cut(pyStrip(l), "\t")
		kind, _, _ := strings.Cut(k, "@")
		f := strings.Split(v, ":")
		if va, err := reHex(f[0]); ok && kind == "patch" && len(f) == 3 && f[1] != "" && err == nil {
			spans = append(spans, [2]uint64{va, va + uint64(strings.Count(f[1], ",")+1)})
		}
	}
	lineNo, out := 0, []Finding(nil)
	for _, l := range pySplitLines(diffText) {
		if _, a, ok := strings.Cut(l, " +"); strings.HasPrefix(l, "@@ ") && ok {
			lineNo, _ = strconv.Atoi(strings.SplitN(strings.SplitN(a, " ", 2)[0], ",", 2)[0])
		} else if strings.HasPrefix(l, " ") {
			lineNo++
		} else if strings.HasPrefix(l, "+") && !strings.HasPrefix(l, "+++") {
			lineNo++
			k, v, ok := strings.Cut(pyStrip(l[1:]), "\t")
			kind, _, _ := strings.Cut(k, "@")
			f := strings.Split(v, ":")
			if !ok || strings.HasPrefix(k, "#") || len(f) != 3 || !strings.Contains(" patch rel32 d32 abs32 ", " "+kind+" ") {
				continue
			}
			raw := f[0]
			if kind == "rel32" {
				raw = f[1]
			}
			va, err := reHex(raw)
			if err != nil || va < 0x10000 || va > 0x200000 || (kind != "patch" && kind != "rel32" && slices.ContainsFunc(spans, func(s [2]uint64) bool { return va >= s[0] && va < s[1] })) {
				continue
			}
			rev, ok := exact[va]
			if !ok {
				i, _ := slices.BinarySearch(funcs, va)
				rev = i > 0 && exact[funcs[i-1]] && va-funcs[i-1] <= 0x2000
			}
			if !rev {
				out = append(out, Finding{
					File: reImage, Line: lineNo - 1, Rule: "relint/image-re",
					Msg: xsp("stock target 0x%X lacks reviewed re/names.tsv entry with evidence", va),
					Fix: "verify with re.exe and add/promote a reviewed or hw-verified row in re/names.tsv",
				})
			}
		}
	}
	return out
}

func checkImageRETargets(ctx context.Context, e *Env, namesText string) ([]Finding, error) {
	if e.Base == "" || e.Head == "" || e.Base == e.Head {
		return nil, nil
	}
	diff, err := gitIn(ctx, e.Root, "diff", "-U0", e.Base+".."+e.Head, "--", reImage)
	if err != nil {
		return nil, err
	}
	if pyStrip(string(diff)) == "" {
		return nil, nil
	}
	t, err := treeOf(ctx, e)
	if err != nil {
		return nil, err
	}
	imgText, err := t.Text(ctx, reImage)
	if err != nil {
		return nil, err
	}
	return checkImageREDiff(string(diff), imgText, namesText), nil
}
