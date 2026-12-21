package main

import (
	"cmp"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
)

type row map[string]string

var (
	trustSet   = map[string]bool{"hw-verified": true, "reviewed": true, "provisional": true}
	kindSet    = map[string]bool{"func": true, "data": true, "label": true, "unknown": true}
	compactRep = strings.NewReplacer("\\", "\\\\", "\t", "\\t", "\r", "\\r", "\n", "\\n")
	escMap     = map[byte]byte{'\\': '\\', 't': '\t', 'n': '\n', 'r': '\r'}
)

func unescape(v string) string {
	if !strings.Contains(v, "\\") {
		return v
	}
	var sb strings.Builder
	for i := 0; i < len(v); i++ {
		if v[i] == '\\' && i+1 < len(v) {
			if c, ok := escMap[v[i+1]]; ok {
				sb.WriteByte(c)
				i++
				continue
			}
		}
		sb.WriteByte(v[i])
	}
	return sb.String()
}

func compact(v string) string { return compactRep.Replace(v) }

func parseHex(s string) (uint64, bool) {
	s = strings.TrimPrefix(strings.TrimPrefix(strings.TrimSpace(s), "0x"), "0X")
	if s == "" {
		return 0, false
	}
	v, err := strconv.ParseUint(s, 16, 64)
	if ne, ok := err.(*strconv.NumError); ok && ne.Err == strconv.ErrRange {
		return ^uint64(0), true
	}
	return v, err == nil
}

func address(s string) (uint64, bool) {
	t := strings.TrimPrefix(strings.TrimPrefix(s, "0x"), "0X")
	for i := range len(t) {
		if c := t[i]; !(c >= '0' && c <= '9' || c|32 >= 'a' && c|32 <= 'f') {
			return 0, false
		}
	}
	return parseHex(t)
}

func splitLines(s string) []string {
	out := strings.Split(strings.ReplaceAll(strings.ReplaceAll(s, "\r\n", "\n"), "\r", "\n"), "\n")
	if len(out) > 0 && out[len(out)-1] == "" {
		out = out[:len(out)-1]
	}
	return out
}

func readTSV(path string, legacy []string) ([]row, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	var hdr []string
	var rows []row
	for n, ln := range splitLines(string(data)) {
		if strings.TrimSpace(ln) == "" {
			continue
		}
		if strings.HasPrefix(ln, "#") {
			if c := strings.Split(strings.TrimSpace(ln[1:]), "\t"); c[0] == "addr" && len(c) > 1 {
				hdr = c
				for i, v := range hdr {
					if strings.HasPrefix(v, "kind(") {
						hdr[i] = "kind"
					} else if strings.HasPrefix(v, "confidence(") {
						hdr[i] = "confidence"
					} else if v == "note/evidence" {
						hdr[i] = "note"
					}
				}
			}
			continue
		}
		cells := strings.Split(ln, "\t")
		for i := range cells {
			cells[i] = unescape(cells[i])
		}
		if hdr == nil {
			if slices.Contains([]string{"addr", "index", "entry", "from_func"}, cells[0]) {
				hdr = cells
				continue
			}
			if legacy == nil {
				return nil, fmt.Errorf("%s:%d: missing header", path, n+1)
			}
			hdr = legacy
		}
		if len(cells) > len(hdr) || (slices.Contains(hdr, "trust") && len(cells) != len(hdr)) {
			return nil, fmt.Errorf("%s:%d: bad field count / missing provenance fields", path, n+1)
		}
		r := row{}
		for i, c := range cells {
			r[hdr[i]] = c
		}
		rows = append(rows, r)
	}
	return rows, nil
}

func readNames(path string) ([]row, error) {
	rows, err := readTSV(path, []string{"addr", "name", "signature", "comment"})
	if err != nil {
		return nil, err
	}
	seen, names := map[uint64]bool{}, map[string]uint64{}
	for _, r := range rows {
		addr, ok := parseHex(r["addr"])
		if !ok {
			return nil, fmt.Errorf("invalid literal for int() with base 16: '%s'", r["addr"])
		}
		if seen[addr] || strings.TrimSpace(r["name"]) == "" {
			return nil, fmt.Errorf("duplicate address or empty name: %s", r["addr"])
		}
		seen[addr] = true
		if prev, ok := names[r["name"]]; ok && prev != addr {
			return nil, fmt.Errorf("name %s used at two addresses: %08x, %08x", r["name"], prev, addr)
		}
		names[r["name"]] = addr
		q := strings.HasPrefix(r["name"], "q_")
		defT, defE := "reviewed", filepath.Base(path)+": legacy row"
		if q {
			defT, defE = "provisional", "librarian q_: legacy suggestion"
		}
		if _, ok := r["trust"]; !ok {
			r["trust"] = defT
		}
		if _, ok := r["evidence"]; !ok {
			r["evidence"] = defE
		}
		if !trustSet[r["trust"]] || strings.TrimSpace(r["evidence"]) == "" {
			return nil, fmt.Errorf("invalid trust or empty evidence")
		}
		if q && r["trust"] != "provisional" {
			return nil, fmt.Errorf("q_ names must remain provisional (rename after review)")
		}
		if _, ok := r["kind"]; !ok {
			r["kind"] = cmp.Or(map[bool]string{true: "func"}[r["signature"] != ""], "unknown")
		}
		if !kindSet[r["kind"]] {
			return nil, fmt.Errorf("invalid kind: %s", r["kind"])
		}
	}
	return rows, nil
}
