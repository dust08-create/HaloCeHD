package main

import (
	"bytes"
	"cmp"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
)

type Database struct {
	dir                string
	knowledge, byEntry map[uint64]row
	functions, xrefs   []row
	xrefsRead          bool
}

func newDatabase(dir, knowledge string) (*Database, error) {
	knowledge = cmp.Or(knowledge, filepath.Dir(filepath.Clean(dir)))
	db := &Database{dir: dir, knowledge: map[uint64]row{}, byEntry: map[uint64]row{}}
	if names := filepath.Join(knowledge, "names.tsv"); fileExists(names) {
		rows, err := readNames(names)
		if err != nil {
			return nil, err
		}
		for _, r := range rows {
			if a, ok := address(r["addr"]); ok {
				db.knowledge[a] = r
			}
		}
	}
	fns, err := db.read("functions.tsv")
	if err != nil {
		return nil, err
	}
	db.functions = fns
	for _, f := range fns {
		f["export_name"] = f["name"]
		if a, ok := address(f["entry"]); ok {
			if r := db.knowledge[a]; r != nil {
				f["name"] = cmp.Or(r["name"], f["name"])
				f["signature"] = cmp.Or(r["signature"], f["signature"])
			}
			db.byEntry[a] = f
		}
	}
	return db, nil
}

func (db *Database) read(name string) (rows []row, err error) {
	data, err := os.ReadFile(filepath.Join(db.dir, name))
	if err != nil {
		return nil, err
	}
	var hdr []string
	for i, ln := range strings.Split(string(data), "\n") {
		ln = strings.TrimRight(ln, "\r")
		if i == 0 {
			hdr = strings.Split(ln, "\t")
		} else if strings.TrimSpace(ln) != "" {
			r := row{}
			for j, c := range strings.Split(ln, "\t") {
				if j < len(hdr) {
					r[hdr[j]] = unescape(c)
				}
			}
			rows = append(rows, r)
		}
	}
	return rows, nil
}

func (db *Database) readXrefs() ([]row, error) {
	if !db.xrefsRead {
		var err error
		if db.xrefs, err = db.read("xrefs.tsv"); err != nil {
			return nil, err
		}
		db.xrefsRead = true
	}
	return db.xrefs, nil
}

func (db *Database) resolve(query string) (row, error) {
	q := strings.ToLower(query)
	var exact []row
	for _, f := range db.functions {
		if slices.Contains([]string{strings.ToLower(f["name"]), strings.ToLower(f["export_name"]), strings.ToLower(f["namespace"] + "::" + f["name"])}, q) {
			exact = append(exact, f)
		}
	}
	if len(exact) == 1 {
		return exact[0], nil
	}
	if a, ok := address(query); ok && len(exact) == 0 && db.byEntry[a] != nil {
		return db.byEntry[a], nil
	}
	if len(exact) == 0 {
		for _, f := range db.functions {
			if strings.Contains(strings.ToLower(f["name"]), q) {
				exact = append(exact, f)
			}
		}
	}
	if len(exact) == 1 {
		return exact[0], nil
	}
	if len(exact) == 0 {
		return nil, fmt.Errorf("no function: %s (use an entry address or find TEXT)", query)
	}
	var parts []string
	for _, f := range exact[:min(8, len(exact))] {
		parts = append(parts, f["entry"]+" "+f["name"])
	}
	return nil, fmt.Errorf("ambiguous function: %s", strings.Join(parts, ", "))
}

func (db *Database) provenance(entry, table string) string {
	var r map[string]string
	if a, ok := address(entry); ok {
		r = db.knowledge[a]
	}
	return "trust=" + cmp.Or(r["trust"], "provisional") + " evidence=" + compact(cmp.Or(r["evidence"], "Ghidra export: "+table+"; no git evidence"))
}

func (db *Database) label(entry string) string {
	var name string
	if a, ok := address(entry); ok {
		name = cmp.Or(db.byEntry[a]["name"], db.knowledge[a]["name"])
	}
	return strings.TrimSpace(cmp.Or(entry, "?") + " " + compact(name) + " [" + db.provenance(entry, "functions.tsv") + "]")
}

func (db *Database) neighbours(entry uint64, cmd string) (out []string, err error) {
	xs, err := db.readXrefs()
	if err != nil {
		return nil, err
	}
	field, other := "from_func", "to_func"
	if cmd == "callers" {
		field, other = "to_func", "from_func"
	}
	seen := map[string]bool{}
	for _, x := range xs {
		if a, ok := address(x[field]); x["type"] == "call" && ok && a == entry && x[other] != "" && !seen[x[other]] {
			seen[x[other]] = true
			out = append(out, db.label(x[other])+" [edge trust=provisional evidence=Ghidra export: xrefs.tsv]")
		}
	}
	return out, nil
}

func (db *Database) query(cmd, target string, lines int) (out []string, err error) {
	emit := func(s string) { out = append(out, s) }
	switch cmd {
	case "stats":
		data, err := os.ReadFile(filepath.Join(db.dir, "meta.json"))
		if err != nil {
			return nil, err
		}
		emit("trust=provisional evidence=Ghidra export: meta.json; snapshot statistics")
		dec := json.NewDecoder(bytes.NewReader(data))
		dec.UseNumber()
		if tok, err := dec.Token(); err != nil || tok != json.Delim('{') {
			return out, cmp.Or(err, fmt.Errorf("meta.json is not an object"))
		}
		for dec.More() {
			k, err := dec.Token()
			if err != nil {
				return out, err
			}
			var sb strings.Builder
			if err := pyValue(dec, &sb, true); err != nil {
				return out, err
			}
			emit(fmt.Sprintf("%s: %s", k, compact(sb.String())))
		}
		return out, nil
	case "find":
		q := strings.ToLower(target)
		for _, f := range db.functions {
			if strings.Contains(strings.ToLower(f["name"]), q) {
				emit("fn " + db.label(f["entry"]))
			}
		}
		ss, err := db.read("strings.tsv")
		for _, s := range ss {
			if strings.Contains(strings.ToLower(s["text"]), q) {
				emit(fmt.Sprintf("str %s %s <- %s [trust=provisional evidence=Ghidra export: strings.tsv]", s["addr"], compact(s["text"]), compact(s["referencing_funcs"])))
			}
		}
		return out, err
	}
	var f row
	entry, ok := address(target)
	if cmd != "xrefs" || !ok {
		if f, err = db.resolve(target); err != nil {
			return nil, err
		}
		if entry, ok = address(f["entry"]); !ok {
			return nil, fmt.Errorf("bad entry address: %s", f["entry"])
		}
	}
	switch cmd {
	case "fn":
		k := db.knowledge[entry]
		emit(fmt.Sprintf("%s %s size=%s cc=%s callers=%s callees=%s", f["entry"], compact(f["name"]), f["size"], compact(f["calling_convention"]), f["caller_count"], f["callee_count"]))
		emit(fmt.Sprintf("namespace=%s source=%s", compact(f["namespace"]), f["source"]))
		emit("export metadata trust=provisional evidence=Ghidra export: functions.tsv (size/cc/edge counts)")
		emit(db.provenance(f["entry"], "functions.tsv"))
		sig := "signature: " + compact(f["signature"])
		if k["signature"] == "" {
			sig += " [trust=provisional evidence=Ghidra export: functions.tsv]"
		}
		emit(sig)
		emit("comment: " + compact(k["comment"]))
		for _, dir := range []string{"callers", "callees"} {
			ns, err := db.neighbours(entry, dir)
			if err != nil {
				return out, err
			}
			emit(dir + ": " + cmp.Or(strings.Join(ns, "; "), "(none)"))
		}
		fn := fmt.Sprintf("%08x.c", entry)
		emit("decomp trust=provisional evidence=Ghidra export: decomp/" + fn + " (analysis snapshot)")
		data, err := os.ReadFile(filepath.Join(db.dir, "decomp", fn))
		if err != nil {
			if os.IsNotExist(err) {
				emit("decomp unavailable: " + fn)
				return out, nil
			}
			return out, err
		}
		for i, ln := range splitLines(string(data)) {
			if lines >= 0 && i >= lines {
				emit(fmt.Sprintf("... decomp trimmed to %d lines (increase --lines or use --full)", lines))
				break
			}
			emit(strings.ReplaceAll(ln, "\r", "\\r"))
		}
		return out, nil
	case "xrefs":
		xs, err := db.readXrefs()
		for _, x := range xs {
			for _, k := range []string{"from_addr", "to_addr", "from_func", "to_func"} {
				if a, ok := address(x[k]); ok && a == entry {
					emit(fmt.Sprintf("%s %s @%s -> %s @%s [edge trust=provisional evidence=Ghidra export: xrefs.tsv]",
						x["type"], db.label(x["from_func"]), x["from_addr"], db.label(x["to_func"]), x["to_addr"]))
					break
				}
			}
		}
		return out, err
	default:
		return db.neighbours(entry, cmd)
	}
}

func pyValue(dec *json.Decoder, sb *strings.Builder, top bool) error {
	tok, err := dec.Token()
	if err != nil {
		return err
	}
	switch v := tok.(type) {
	case json.Delim:
		end := "]"
		if v == '{' {
			end = "}"
		}
		sb.WriteString(string(v))
		for first := true; dec.More(); first = false {
			if !first {
				sb.WriteString(", ")
			}
			if v == '{' {
				k, err := dec.Token()
				if err != nil {
					return err
				}
				sb.WriteString(jsonString(k.(string)) + ": ")
			}
			if err := pyValue(dec, sb, false); err != nil {
				return err
			}
		}
		_, err = dec.Token()
		sb.WriteString(end)
		return err
	case string:
		if top {
			sb.WriteString(v)
		} else {
			sb.WriteString(jsonString(v))
		}
	case bool:
		if top {
			sb.WriteString(map[bool]string{true: "True", false: "False"}[v])
		} else {
			sb.WriteString(strconv.FormatBool(v))
		}
	case nil:
		sb.WriteString(map[bool]string{true: "None", false: "null"}[top])
	case json.Number:
		sb.WriteString(v.String())
	}
	return nil
}

func jsonString(s string) string {
	var buf bytes.Buffer
	enc := json.NewEncoder(&buf)
	enc.SetEscapeHTML(false)
	_ = enc.Encode(s)
	return strings.TrimRight(buf.String(), "\n")
}
