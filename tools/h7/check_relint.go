package main

import (
	"context"
	"fmt"
	"regexp"
	"strconv"
	"strings"
	"time"
)

// relint (was `tools/re lint`; ported from git:archive/gate-pre-h7:gate/crates/checks/src/relint.rs): the git-authored RE ledger
// re/names.tsv is valid (8-hex-digit addresses, trust and evidence on every row, a kind, no duplicate address or
// name, q_ names provisional) and names every absolute stock symbol of src/stock/stock.h. Runs when either file
// changes. The first problem is the finding, in the Rust twin's words.

const (
	reNames = "re/names.tsv"
	reStock = "src/stock/stock.h"
)

var (
	reTrust  = map[string]bool{"hw-verified": true, "reviewed": true, "provisional": true}
	reKinds  = map[string]bool{"func": true, "data": true, "label": true, "unknown": true}
	reLegacy = []string{"addr", "name", "signature", "comment"}
)

func init() {
	registerCheck(&Check{
		ID:     "relint",
		Short:  "re/names.tsv is a valid ledger and names every absolute stock symbol",
		Rule:   "RE ledger (tools/re lint, D-proc-81)",
		Inputs: []string{reNames, reStock},
		Budget: 5 * time.Second,
		Run:    checkRelint,
	})
}

// reUnescape reads `\\`, `\t`, `\n`, `\r`.
func reUnescape(v string) string {
	var sb strings.Builder
	for i := 0; i < len(v); i++ {
		if v[i] == '\\' && i+1 < len(v) {
			switch v[i+1] {
			case '\\':
				sb.WriteByte('\\')
			case 't':
				sb.WriteByte('\t')
			case 'n':
				sb.WriteByte('\n')
			case 'r':
				sb.WriteByte('\r')
			default:
				sb.WriteByte(v[i])
				continue
			}
			i++
			continue
		}
		sb.WriteByte(v[i])
	}
	return sb.String()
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
			return nil, fmt.Errorf("%s:%d: too many fields", path, number)
		}
		hasTrust := false
		for _, h := range header {
			if h == "trust" {
				hasTrust = true
			}
		}
		if hasTrust && len(cells) != len(header) {
			return nil, fmt.Errorf("%s:%d: missing provenance fields", path, number)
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
		return 0, fmt.Errorf("invalid literal for int() with base 16: '%s'", s)
	}
	return v, nil
}

func reProvenance(r reRow, fallback string) error {
	q := strings.HasPrefix(r["name"], "q_")
	trust, ok := r["trust"]
	if !ok {
		trust = "reviewed"
		if q {
			trust = "provisional"
		}
	}
	evidence, ok := r["evidence"]
	if !ok {
		evidence = fallback
		if q {
			evidence = "librarian q_: legacy suggestion"
		}
	}
	if !reTrust[trust] || pyStrip(evidence) == "" {
		return fmt.Errorf("invalid trust or empty evidence")
	}
	if q && trust != "provisional" {
		return fmt.Errorf("q_ names must remain provisional (rename after review)")
	}
	return nil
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
			return fmt.Sprintf("name %s used at two addresses: %08x, %08x", r["name"], other, a)
		}
		byName[r["name"]] = a
		if err := reProvenance(r, "names.tsv: legacy row"); err != nil {
			return err.Error()
		}
		if k, ok := r["kind"]; ok && !reKinds[k] {
			return "invalid kind: " + k
		}
	}
	var missing []string
	syms := reStockSymbols(stockText)
	for _, s := range syms {
		if !seen[s.Addr] {
			missing = append(missing, fmt.Sprintf("%s=0x%08x (line %d)", s.Name, s.Addr, s.Line))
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
	for _, p := range []string{reNames, reStock} {
		if !t.set[p] {
			return []Finding{{File: p, Rule: "relint", Msg: "file is missing", Fix: "restore " + p + " from main"}}, nil
		}
	}
	names, err := t.Text(ctx, reNames)
	if err != nil {
		return nil, err
	}
	stock, err := t.Text(ctx, reStock)
	if err != nil {
		return nil, err
	}
	if msg := relintJudge(names, stock); msg != "" {
		file := reNames
		if strings.HasPrefix(msg, "stock symbols missing") {
			file = reStock
		}
		return []Finding{{File: file, Rule: "relint", Msg: reEscape(msg),
			Fix: "fix the first problem named, then rerun h7 check relint: every stock symbol needs a ledger row in re/names.tsv (8-hex addr, trust, evidence, kind)"}}, nil
	}
	return nil, nil
}
