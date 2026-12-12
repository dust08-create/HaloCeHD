package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
)

// Database is the headless Ghidra export (functions.tsv, xrefs.tsv, strings.tsv, meta.json, decomp/)
// overlaid with the git-authored names.tsv. Same output format as the retired re.py.

type Database struct {
	dir       string
	knowledge map[uint64]row
	functions []row
	byEntry   map[uint64]row
	xrefs     []row
	xrefsRead bool
}

func newDatabase(dir, knowledge string) (*Database, error) {
	if knowledge == "" {
		knowledge = filepath.Dir(filepath.Clean(dir))
	}
	db := &Database{dir: dir, knowledge: map[uint64]row{}, byEntry: map[uint64]row{}}
	names := filepath.Join(knowledge, "names.tsv")
	if _, err := os.Stat(names); err == nil {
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
		if k, ok := address(f["entry"]); ok {
			if r := db.knowledge[k]; r != nil {
				for _, key := range []string{"name", "signature"} {
					if r[key] != "" {
						f[key] = r[key]
					}
				}
			}
		}
	}
	for _, f := range fns {
		if a, ok := address(f["entry"]); ok {
			db.byEntry[a] = f
		}
	}
	return db, nil
}

// read parses one export TSV. Deliberately no CSV quoting: the wire format uses backslash escapes.
func (db *Database) read(name string) ([]row, error) {
	data, err := os.ReadFile(filepath.Join(db.dir, name))
	if err != nil {
		return nil, err
	}
	var header []string
	var rows []row
	for i, line := range strings.Split(string(data), "\n") {
		line = strings.TrimRight(line, "\r")
		if i == 0 {
			header = strings.Split(line, "\t")
			continue
		}
		if strings.TrimSpace(line) == "" {
			continue
		}
		cells := strings.Split(line, "\t")
		r := row{}
		for j := 0; j < len(header) && j < len(cells); j++ {
			r[header[j]] = unescape(cells[j])
		}
		rows = append(rows, r)
	}
	return rows, nil
}

func (db *Database) readXrefs() ([]row, error) {
	if !db.xrefsRead {
		x, err := db.read("xrefs.tsv")
		if err != nil {
			return nil, err
		}
		db.xrefs, db.xrefsRead = x, true
	}
	return db.xrefs, nil
}

func (db *Database) resolve(query string) (row, error) {
	q := strings.ToLower(query)
	var exact []row
	for _, f := range db.functions {
		if q == strings.ToLower(f["name"]) || q == strings.ToLower(f["export_name"]) || q == strings.ToLower(f["namespace"]+"::"+f["name"]) {
			exact = append(exact, f)
		}
	}
	if len(exact) == 1 {
		return exact[0], nil
	}
	if a, ok := address(query); ok && len(exact) == 0 {
		if f, ok := db.byEntry[a]; ok {
			return f, nil
		}
	}
	matches := exact
	if len(matches) == 0 {
		for _, f := range db.functions {
			if strings.Contains(strings.ToLower(f["name"]), q) {
				matches = append(matches, f)
			}
		}
	}
	switch len(matches) {
	case 1:
		return matches[0], nil
	case 0:
		return nil, fmt.Errorf("no function: %s (use an entry address or find TEXT)", query)
	}
	var parts []string
	for i, f := range matches {
		if i == 8 {
			break
		}
		parts = append(parts, f["entry"]+" "+f["name"])
	}
	return nil, fmt.Errorf("ambiguous function: %s", strings.Join(parts, ", "))
}

func (db *Database) known(entry string) row {
	if a, ok := address(entry); ok {
		return db.knowledge[a]
	}
	return nil
}

func (db *Database) provenance(entry, table string) string {
	r := db.known(entry)
	trust, ev := "provisional", "Ghidra export: "+table+"; no git evidence"
	if v, ok := r["trust"]; ok {
		trust = v
	}
	if v, ok := r["evidence"]; ok {
		ev = v
	}
	return "trust=" + trust + " evidence=" + compact(ev)
}

func (db *Database) label(entry string) string {
	var name string
	if a, ok := address(entry); ok {
		if f, ok := db.byEntry[a]; ok {
			name = f["name"]
		} else {
			name = db.knowledge[a]["name"]
		}
	}
	e := entry
	if e == "" {
		e = "?"
	}
	return strings.TrimSpace(e + " " + compact(name) + " [" + db.provenance(entry, "functions.tsv") + "]")
}

func (db *Database) neighbours(entry uint64, command string) ([]string, error) {
	xs, err := db.readXrefs()
	if err != nil {
		return nil, err
	}
	field, other := "from_func", "to_func"
	if command == "callers" {
		field, other = "to_func", "from_func"
	}
	seen := map[string]bool{}
	var out []string
	for _, x := range xs {
		if a, ok := address(x[field]); x["type"] == "call" && ok && a == entry && x[other] != "" && !seen[x[other]] {
			seen[x[other]] = true
			out = append(out, db.label(x[other])+" [edge trust=provisional evidence=Ghidra export: xrefs.tsv]")
		}
	}
	return out, nil
}

func joinOrNone(v []string) string {
	if len(v) == 0 {
		return "(none)"
	}
	return strings.Join(v, "; ")
}

// query returns the output lines; a non-nil error means the lines before it were produced first.
func (db *Database) query(command, target string, lines int) ([]string, error) {
	var out []string
	emit := func(s string) { out = append(out, s) }
	switch command {
	case "stats":
		data, err := os.ReadFile(filepath.Join(db.dir, "meta.json"))
		if err != nil {
			return nil, err
		}
		emit("trust=provisional evidence=Ghidra export: meta.json; snapshot statistics")
		dec := json.NewDecoder(bytes.NewReader(data))
		dec.UseNumber()
		tok, err := dec.Token()
		if err != nil {
			return out, err
		}
		if d, ok := tok.(json.Delim); !ok || d != '{' {
			return out, fmt.Errorf("meta.json is not an object")
		}
		for dec.More() {
			k, err := dec.Token()
			if err != nil {
				return out, err
			}
			var sb strings.Builder
			top := true
			v, err := pyValue(dec, &sb, top)
			if err != nil {
				return out, err
			}
			_ = v
			emit(fmt.Sprintf("%s: %s", k, compact(sb.String())))
		}
		return out, nil
	case "find":
		needle := strings.ToLower(target)
		for _, f := range db.functions {
			if strings.Contains(strings.ToLower(f["name"]), needle) {
				emit("fn " + db.label(f["entry"]))
			}
		}
		ss, err := db.read("strings.tsv")
		if err != nil {
			return out, err
		}
		for _, s := range ss {
			if strings.Contains(strings.ToLower(s["text"]), needle) {
				emit(fmt.Sprintf("str %s %s <- %s [trust=provisional evidence=Ghidra export: strings.tsv]", s["addr"], compact(s["text"]), compact(s["referencing_funcs"])))
			}
		}
		return out, nil
	}
	var f row
	var entry uint64
	if a, ok := address(target); command == "xrefs" && ok {
		entry = a
	} else {
		var err error
		if f, err = db.resolve(target); err != nil {
			return nil, err
		}
		a, ok := address(f["entry"])
		if !ok {
			return nil, fmt.Errorf("bad entry address: %s", f["entry"])
		}
		entry = a
	}
	switch command {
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
		cs, err := db.neighbours(entry, "callers")
		if err != nil {
			return out, err
		}
		emit("callers: " + joinOrNone(cs))
		es, err := db.neighbours(entry, "callees")
		if err != nil {
			return out, err
		}
		emit("callees: " + joinOrNone(es))
		filename := fmt.Sprintf("%08x.c", entry)
		emit("decomp trust=provisional evidence=Ghidra export: decomp/" + filename + " (analysis snapshot)")
		data, err := os.ReadFile(filepath.Join(db.dir, "decomp", filename))
		if err != nil {
			if os.IsNotExist(err) {
				emit("decomp unavailable: " + filename)
				return out, nil
			}
			return out, err
		}
		for i, line := range splitLines(string(data)) {
			if lines >= 0 && i >= lines {
				emit(fmt.Sprintf("... decomp trimmed to %d lines (increase --lines or use --full)", lines))
				break
			}
			emit(strings.ReplaceAll(line, "\r", "\\r"))
		}
		return out, nil
	case "xrefs":
		xs, err := db.readXrefs()
		if err != nil {
			return nil, err
		}
		for _, x := range xs {
			hit := false
			for _, k := range []string{"from_addr", "to_addr", "from_func", "to_func"} {
				if a, ok := address(x[k]); ok && a == entry {
					hit = true
				}
			}
			if hit {
				emit(fmt.Sprintf("%s %s @%s -> %s @%s [edge trust=provisional evidence=Ghidra export: xrefs.tsv]",
					x["type"], db.label(x["from_func"]), x["from_addr"], db.label(x["to_func"]), x["to_addr"]))
			}
		}
		return out, nil
	default:
		return db.neighbours(entry, command)
	}
}

// pyValue writes a JSON value the way Python str()/json.dumps(ensure_ascii=False) would show it:
// a top-level scalar by str(), containers with ", " and ": " separators.
func pyValue(dec *json.Decoder, sb *strings.Builder, top bool) (bool, error) {
	tok, err := dec.Token()
	if err != nil {
		return false, err
	}
	switch v := tok.(type) {
	case json.Delim:
		if v == '{' {
			sb.WriteString("{")
			first := true
			for dec.More() {
				if !first {
					sb.WriteString(", ")
				}
				first = false
				k, err := dec.Token()
				if err != nil {
					return false, err
				}
				kb, _ := k.(string)
				sb.WriteString(jsonString(kb) + ": ")
				if _, err := pyValue(dec, sb, false); err != nil {
					return false, err
				}
			}
			_, err = dec.Token()
			sb.WriteString("}")
			return true, err
		}
		sb.WriteString("[")
		first := true
		for dec.More() {
			if !first {
				sb.WriteString(", ")
			}
			first = false
			if _, err := pyValue(dec, sb, false); err != nil {
				return false, err
			}
		}
		_, err = dec.Token()
		sb.WriteString("]")
		return true, err
	case string:
		if top {
			sb.WriteString(v)
		} else {
			sb.WriteString(jsonString(v))
		}
	case bool:
		switch {
		case top && v:
			sb.WriteString("True")
		case top:
			sb.WriteString("False")
		default:
			sb.WriteString(strconv.FormatBool(v))
		}
	case nil:
		if top {
			sb.WriteString("None")
		} else {
			sb.WriteString("null")
		}
	case json.Number:
		sb.WriteString(v.String())
	}
	return false, nil
}

// jsonString quotes like Python json.dumps(ensure_ascii=False).
func jsonString(s string) string {
	var buf bytes.Buffer
	enc := json.NewEncoder(&buf)
	enc.SetEscapeHTML(false)
	_ = enc.Encode(s)
	return strings.TrimRight(buf.String(), "\n")
}
