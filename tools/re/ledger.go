package main

import (
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
)

// The RE wire format: backslash-escaped TSV (no CSV quoting) and the git-authored names.tsv ledger.
// Ported from the retired knowledge.py (read_tsv, provenance, read_names).

type row map[string]string

var (
	trustSet    = map[string]bool{"hw-verified": true, "reviewed": true, "provisional": true}
	kindSet     = map[string]bool{"func": true, "data": true, "label": true, "unknown": true}
	namesLegacy = []string{"addr", "name", "signature", "comment"}
)

func unescape(v string) string {
	if !strings.Contains(v, "\\") {
		return v
	}
	var sb strings.Builder
	for i := 0; i < len(v); i++ {
		if v[i] == '\\' && i+1 < len(v) {
			switch v[i+1] {
			case '\\':
				sb.WriteByte('\\')
				i++
				continue
			case 't':
				sb.WriteByte('\t')
				i++
				continue
			case 'n':
				sb.WriteByte('\n')
				i++
				continue
			case 'r':
				sb.WriteByte('\r')
				i++
				continue
			}
		}
		sb.WriteByte(v[i])
	}
	return sb.String()
}

func compact(v string) string {
	r := strings.NewReplacer("\\", "\\\\", "\t", "\\t", "\r", "\\r", "\n", "\\n")
	return r.Replace(v)
}

// parseHex mirrors Python int(text, 16): optional sign-free 0x prefix, surrounding spaces.
func parseHex(s string) (uint64, bool) {
	s = strings.TrimSpace(s)
	s = strings.TrimPrefix(strings.TrimPrefix(s, "0x"), "0X")
	if s == "" {
		return 0, false
	}
	v, err := strconv.ParseUint(s, 16, 64)
	if err != nil {
		if ne, ok := err.(*strconv.NumError); ok && ne.Err == strconv.ErrRange {
			return ^uint64(0), true
		}
		return 0, false
	}
	return v, true
}

func hexLiteral(s string) (uint64, error) {
	v, ok := parseHex(s)
	if !ok {
		return 0, fmt.Errorf("invalid literal for int() with base 16: '%s'", s)
	}
	return v, nil
}

// address returns the value of a bare hex token (optional 0x), as re.py's address() did.
func address(s string) (uint64, bool) {
	t := strings.TrimPrefix(strings.TrimPrefix(s, "0x"), "0X")
	if t == "" {
		return 0, false
	}
	for i := 0; i < len(t); i++ {
		c := t[i]
		if !(c >= '0' && c <= '9' || c >= 'a' && c <= 'f' || c >= 'A' && c <= 'F') {
			return 0, false
		}
	}
	return parseHex(t)
}

func splitLines(s string) []string {
	s = strings.ReplaceAll(s, "\r\n", "\n")
	s = strings.ReplaceAll(s, "\r", "\n")
	out := strings.Split(s, "\n")
	if len(out) > 0 && out[len(out)-1] == "" {
		out = out[:len(out)-1]
	}
	return out
}

// readTSV reads backslash-escaped TSV, accepting comment headers and legacy files.
func readTSV(path string, legacy []string) ([]row, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	var header []string
	var rows []row
	for n, line := range splitLines(string(data)) {
		number := n + 1
		if strings.TrimSpace(line) == "" {
			continue
		}
		if strings.HasPrefix(line, "#") {
			cells := strings.Split(strings.TrimSpace(line[1:]), "\t")
			if cells[0] == "addr" && len(cells) > 1 {
				header = make([]string, len(cells))
				for i, v := range cells {
					switch {
					case strings.HasPrefix(v, "kind("):
						v = "kind"
					case strings.HasPrefix(v, "confidence("):
						v = "confidence"
					case v == "note/evidence":
						v = "note"
					}
					header[i] = v
				}
			}
			continue
		}
		cells := strings.Split(line, "\t")
		for i := range cells {
			cells[i] = unescape(cells[i])
		}
		if header == nil {
			switch cells[0] {
			case "addr", "index", "entry", "from_func":
				header = cells
				continue
			}
			if legacy == nil {
				return nil, fmt.Errorf("%s:%d: missing header", path, number)
			}
			header = legacy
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
		r := row{}
		for i, c := range cells {
			r[header[i]] = c
		}
		rows = append(rows, r)
	}
	return rows, nil
}

func provenanceOf(r row, fallback string) (string, string, error) {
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
	if !trustSet[trust] || strings.TrimSpace(evidence) == "" {
		return "", "", fmt.Errorf("invalid trust or empty evidence")
	}
	if q && trust != "provisional" {
		return "", "", fmt.Errorf("q_ names must remain provisional (rename after review)")
	}
	return trust, evidence, nil
}

func readNames(path string) ([]row, error) {
	rows, err := readTSV(path, namesLegacy)
	if err != nil {
		return nil, err
	}
	seen := map[uint64]bool{}
	names := map[string]uint64{}
	for _, r := range rows {
		addr, err := hexLiteral(r["addr"])
		if err != nil {
			return nil, err
		}
		if seen[addr] || strings.TrimSpace(r["name"]) == "" {
			return nil, fmt.Errorf("duplicate address or empty name: %s", r["addr"])
		}
		seen[addr] = true
		if prev, ok := names[r["name"]]; ok && prev != addr {
			return nil, fmt.Errorf("name %s used at two addresses: %08x, %08x", r["name"], prev, addr)
		}
		names[r["name"]] = addr
		r["trust"], r["evidence"], err = provenanceOf(r, filepath.Base(path)+": legacy row")
		if err != nil {
			return nil, err
		}
		if _, ok := r["kind"]; !ok {
			if r["signature"] != "" {
				r["kind"] = "func"
			} else {
				r["kind"] = "unknown"
			}
		}
		if !kindSet[r["kind"]] {
			return nil, fmt.Errorf("invalid kind: %s", r["kind"])
		}
	}
	return rows, nil
}
