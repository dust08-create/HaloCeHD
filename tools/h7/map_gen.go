package main

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"time"
)

// The code map of one build (#753, slice S8 of #734, owner D-proc-232 Q3): what `h7 map` writes into the git-ignored
// builds/codemap/<tag>/. The map is derived, never committed: the source of the build's own commit (the map matches the
// xbe that runs), the build's symbols (.nm for the C part, .map for the asm labels) and the hand-written inputs
// docs/modules/modules.json, docs/modules/entries.toml and docs/codemap/descriptions.tsv. A missing description is a
// draft row in DRAFT_DESCRIPTIONS.tsv and a count on the entry page; it never blocks.
//
// Files: index.md (the entry page: open this one), modules/<module>.md (one page per module), SYMBOLS.tsv, CALLS.tsv,
// DRAFT_DESCRIPTIONS.tsv, map.json (machine-readable header, read by xbx).

const (
	mapModulesJSON = "docs/modules/modules.json"
	mapEntriesTOML = "docs/modules/entries.toml"
	mapDescTSV     = "docs/codemap/descriptions.tsv"
	mapKnobsTSV    = "docs/modules/knobs.tsv"
	mapEntryName   = "index.md"
	mapMaxSize     = 0x10000 // a symbol's size is the distance to the next one; a longer gap is not a size
)

var mapTagRe = regexp.MustCompile(`^[A-Za-z0-9_-][A-Za-z0-9._-]*$`)

// mapReq says what to map.
type mapReq struct {
	Root     string // the checkout (absolute, slashes)
	Tag      string
	Nm, Map  string // the build's artifacts (either may be empty)
	JSON     string // the build manifest (commit, flavour), may be empty
	From     string // where the artifacts came from, for the entry page
	WorkTree bool   // read the source from the working tree, not from the build's commit
	Out      string // the output directory (default Root/builds/codemap/Tag)
}

type mapResult struct {
	Dir, Entry             string
	Syms, Calls, Modules   int
	Missing, Bound, NmOnly int
	Notes                  []string
	Source                 string
	Commit                 string
	Elapsed                time.Duration
}

// mapManifest is the part of the build's .json the map reads.
type mapManifest struct {
	Tag      string `json:"tag"`
	Commit   string `json:"commit"`
	Describe string `json:"describe"`
	Dirty    bool   `json:"dirty"`
	Flags    struct {
		Flavour string `json:"flavour"`
		Opt     string `json:"opt"`
	} `json:"flags"`
	Built     string `json:"built_utc"`
	CaveUsed  int    `json:"cave_used"`
	CaveSize  int    `json:"cave_size"`
	XbeSHA256 string `json:"xbe_sha256"`
}

// mapFindArtifacts locates the artifacts of a tag: builds/<tag>.* of the checkout, else the owner's FTP build
// agent/ftp/default.* when its manifest names the tag (walking up from the checkout to the project folder).
func mapFindArtifacts(root, tag string) (req mapReq, err error) {
	req = mapReq{Root: root, Tag: tag}
	b := filepath.Join(root, "builds", tag)
	for _, c := range []struct {
		ext string
		dst *string
	}{{".nm", &req.Nm}, {".map", &req.Map}, {".json", &req.JSON}} {
		if _, e := os.Stat(b + c.ext); e == nil {
			*c.dst = filepath.ToSlash(b + c.ext)
		}
	}
	if req.Nm != "" || req.Map != "" {
		req.From = "builds/" + tag + ".*"
		return req, nil
	}
	if dir := mapFTPDir(root); dir != "" {
		var m mapManifest
		if raw, e := os.ReadFile(filepath.Join(dir, "default.json")); e == nil && json.Unmarshal(raw, &m) == nil && m.Tag == tag {
			req = mapReq{Root: root, Tag: tag, From: "agent/ftp/default.* (the owner's FTP build)"}
			for _, c := range []struct {
				ext string
				dst *string
			}{{".nm", &req.Nm}, {".map", &req.Map}, {".json", &req.JSON}} {
				if _, e := os.Stat(filepath.Join(dir, "default"+c.ext)); e == nil {
					*c.dst = filepath.ToSlash(filepath.Join(dir, "default"+c.ext))
				}
			}
			if req.Nm != "" || req.Map != "" {
				return req, nil
			}
		}
	}
	return req, fmt.Errorf("no builds/%s.nm or .map in %s, and agent/ftp/default.* is not that tag: build it with h7 build %s", tag, root, tag)
}

// mapFTPDir is the agent/ftp folder of the project, found by walking up from the checkout; "" when there is none.
func mapFTPDir(root string) string {
	for dir := root; ; {
		p := filepath.Join(dir, "agent", "ftp")
		if st, err := os.Stat(p); err == nil && st.IsDir() {
			return p
		}
		parent := filepath.Dir(dir)
		if parent == dir {
			return ""
		}
		dir = parent
	}
}

// mapFTPTag is the tag of the owner's FTP build, "" when there is none.
func mapFTPTag(root string) string {
	dir := mapFTPDir(root)
	if dir == "" {
		return ""
	}
	var m mapManifest
	if raw, err := os.ReadFile(filepath.Join(dir, "default.json")); err == nil && json.Unmarshal(raw, &m) == nil {
		return m.Tag
	}
	return ""
}

// ---- reading the build's symbols ----

type mapAddr struct {
	name string
	addr uint32
	typ  byte // nm letter; 'L' for an asm label of the NASM map
}

// mapParseNm reads `nm` lines: "003d2000 t slw_nop".
func mapParseNm(text string) []mapAddr {
	var out []mapAddr
	for _, line := range strings.Split(text, "\n") {
		f := strings.Fields(line)
		if len(f) != 3 || len(f[1]) != 1 {
			continue
		}
		a, err := strconv.ParseUint(f[0], 16, 32)
		if err != nil {
			continue
		}
		out = append(out, mapAddr{f[2], uint32(a), f[1][0]})
	}
	return out
}

var mapSectRe = regexp.MustCompile(`^\s+([0-9A-Fa-f]+)\s+([0-9A-Fa-f]+)\s+(\S+)\s*$`)

// mapParseNasm reads the section rows of the NASM map ("Real Virtual Name"): the asm labels with their virtual
// address. A local label (name.sub) is not a symbol of its own; the equates of "No Section" are not addresses.
func mapParseNasm(text string) []mapAddr {
	var out []mapAddr
	in := false
	for _, line := range strings.Split(text, "\n") {
		if strings.HasPrefix(line, "---- Section") {
			in = true
			continue
		}
		if strings.HasPrefix(line, "---- No Section") || strings.HasPrefix(line, "-- ") {
			in = false
			continue
		}
		if !in {
			continue
		}
		if m := mapSectRe.FindStringSubmatch(line); m != nil && !strings.Contains(m[3], ".") {
			if a, err := strconv.ParseUint(m[2], 16, 32); err == nil {
				out = append(out, mapAddr{m[3], uint32(a), 'L'})
			}
		}
	}
	return out
}

// ---- hand-written inputs ----

type mapDesc struct{ Owner, Agent string }

// mapParseDesc reads descriptions.tsv (id, kind, owner_text, agent_text).
func mapParseDesc(text string) map[string]mapDesc {
	out := map[string]mapDesc{}
	for i, line := range strings.Split(text, "\n") {
		if i == 0 || line == "" {
			continue
		}
		f := strings.SplitN(strings.TrimRight(line, "\r"), "\t", 4)
		if len(f) < 3 {
			continue
		}
		d := mapDesc{Owner: f[2]}
		if len(f) == 4 {
			d.Agent = f[3]
		}
		if _, dup := out[f[0]]; !dup {
			out[f[0]] = d
		}
	}
	return out
}

var (
	mapEntryLineRe = regexp.MustCompile(`^\s*([A-Za-z_]\w*)\s*=\s*\[(.*)\]\s*(?:#.*)?$`)
	mapQuotedRe    = regexp.MustCompile(`"([^"]*)"`)
)

// mapParseEntries reads entries.toml: module = ["symbol", ...].
func mapParseEntries(text string) map[string][]string {
	out := map[string][]string{}
	for _, line := range strings.Split(text, "\n") {
		if m := mapEntryLineRe.FindStringSubmatch(line); m != nil {
			var syms []string
			for _, q := range mapQuotedRe.FindAllStringSubmatch(m[2], -1) {
				syms = append(syms, q[1])
			}
			out[m[1]] = syms
		}
	}
	return out
}

// ---- reading the source ----

// mapSourceFromGit reads src/ and the hand-written inputs of a commit.
func mapSourceFromGit(ctx context.Context, root, commit string) (map[string]string, error) {
	return gitFiles(ctx, root, commit, func(p string) bool {
		return strings.HasPrefix(p, "src/") && !hasComponent(p, "gen") || p == mapModulesJSON || p == mapEntriesTOML || p == mapDescTSV || p == mapKnobsTSV
	}, "src", "docs/modules", mapDescTSV)
}

// gitFiles reads the files of rev under paths that keep accepts (newlines normalised) with one ls-tree and one cat-file --batch.
func gitFiles(ctx context.Context, root, rev string, keep func(string) bool, paths ...string) (map[string]string, error) {
	ls, err := gitIn(ctx, root, append([]string{"ls-tree", "-r", "-z", "--name-only", rev, "--"}, paths...)...)
	if err != nil {
		return nil, err
	}
	var want []string
	var in bytes.Buffer
	for _, p := range splitNul(ls) {
		if keep(p) {
			want = append(want, p)
			in.WriteString(rev + ":" + p + "\n")
		}
	}
	so, se, err := runCmd(ctx, root, in.Bytes(), "git", "cat-file", "--batch")
	if err != nil {
		return nil, fmt.Errorf("git cat-file --batch: %v: %s", err, strings.TrimSpace(string(se)))
	}
	bodies, err := parseBatch(so, want)
	if err != nil {
		return nil, err
	}
	files := make(map[string]string, len(want))
	for i, p := range want {
		files[p] = normNL(string(bodies[i]))
	}
	return files, nil
}

// mapSourceFromDisk reads the same set from the working tree.
func mapSourceFromDisk(root string) (map[string]string, error) {
	files := map[string]string{}
	add := func(rel string) {
		if b, err := os.ReadFile(filepath.Join(root, filepath.FromSlash(rel))); err == nil {
			files[rel] = normNL(string(b))
		}
	}
	err := filepath.WalkDir(filepath.Join(root, "src"), func(p string, d os.DirEntry, err error) error {
		if err != nil {
			return err
		}
		rel, _ := filepath.Rel(root, p)
		rel = filepath.ToSlash(rel)
		if d.IsDir() {
			if d.Name() == "gen" {
				return filepath.SkipDir
			}
			return nil
		}
		add(rel)
		return nil
	})
	if err != nil {
		return nil, err
	}
	for _, p := range []string{mapModulesJSON, mapEntriesTOML, mapDescTSV, mapKnobsTSV} {
		add(p)
	}
	return files, nil
}

// ---- the map ----

type mapSym struct {
	*sxSym
	Module    string
	AddrText  string // "0x003c9e80", several joined by "|" when the name is not unique in the build, "" when unbound
	Addr      uint32
	Bytes     int
	Desc      mapDesc
	Described bool
}

func mapModOf(file string, mods []sxModule) string {
	if m := sxOwner(file, mods); m != "" {
		return m
	}
	return "(unowned)"
}

// mapSizes indexes the build's symbols by name and gives a text symbol's size: the distance to the next one.
func mapSizes(addrs []mapAddr) (map[string][]mapAddr, func(uint32) int) {
	byName := map[string][]mapAddr{}
	var text []uint32
	for _, a := range addrs {
		byName[a.name] = append(byName[a.name], a)
		if a.typ == 'T' || a.typ == 't' || a.typ == 'L' {
			text = append(text, a.addr)
		}
	}
	sort.Slice(text, func(i, j int) bool { return text[i] < text[j] })
	return byName, func(a uint32) int {
		i := sort.Search(len(text), func(i int) bool { return text[i] > a })
		if i == len(text) || text[i]-a > mapMaxSize {
			return 0
		}
		return int(text[i] - a)
	}
}

// generateMap writes the map of one build and returns what it wrote.
func generateMap(ctx context.Context, rq mapReq) (*mapResult, error) {
	t0 := time.Now()
	if !mapTagRe.MatchString(rq.Tag) {
		return nil, fmt.Errorf("tag %q: only letters, digits, '.', '_' and '-' are allowed", rq.Tag)
	}
	res := &mapResult{}
	var man mapManifest
	if rq.JSON != "" {
		if raw, err := os.ReadFile(rq.JSON); err == nil {
			_ = json.Unmarshal(raw, &man)
		}
	}
	if man.Tag != "" && man.Tag != rq.Tag {
		return nil, fmt.Errorf("the manifest %s is of build %q, not %q: refusing to mix the symbols of two builds", rq.JSON, man.Tag, rq.Tag)
	}
	var files map[string]string
	var err error
	switch {
	case rq.WorkTree || man.Commit == "":
		files, err = mapSourceFromDisk(rq.Root)
		res.Source = "the working tree of " + rq.Root
		if man.Commit == "" {
			res.Notes = append(res.Notes, "the build manifest names no commit: the source is the working tree, which may differ from the xbe")
		}
	default:
		files, err = mapSourceFromGit(ctx, rq.Root, man.Commit)
		res.Source = "commit " + man.Commit[:min(12, len(man.Commit))]
		if err != nil {
			res.Notes = append(res.Notes, fmt.Sprintf("commit %s is not in this repository (%v): the source is the working tree, which may differ from the xbe", man.Commit[:min(12, len(man.Commit))], firstLine(err.Error())))
			files, err = mapSourceFromDisk(rq.Root)
			res.Source = "the working tree of " + rq.Root + " (not the build's commit)"
		}
	}
	if err != nil {
		return nil, err
	}
	if man.Dirty && !rq.WorkTree {
		res.Notes = append(res.Notes, "the build was made from a dirty tree: the source above is its commit, without the uncommitted changes")
	}
	res.Commit = man.Commit
	mods, err := sxParseModules(files[mapModulesJSON])
	if err != nil {
		return nil, fmt.Errorf("%s: %v", mapModulesJSON, err)
	}
	entries := mapParseEntries(files[mapEntriesTOML])
	descs := mapParseDesc(files[mapDescTSV])
	ix := sxBuild(files)

	// symbols of the build
	var addrs []mapAddr
	if rq.Nm != "" {
		raw, err := os.ReadFile(rq.Nm)
		if err != nil {
			return nil, err
		}
		addrs = append(addrs, mapParseNm(string(raw))...)
	}
	if rq.Map != "" {
		raw, err := os.ReadFile(rq.Map)
		if err != nil {
			return nil, err
		}
		addrs = append(addrs, mapParseNasm(string(raw))...)
	}
	byName, sizeOf := mapSizes(addrs)
	syms := make([]*mapSym, len(ix.Syms))
	used := map[string]bool{}
	for i, s := range ix.Syms {
		ms := &mapSym{sxSym: s, Module: mapModOf(s.File, mods)}
		d, ok := descs["function:"+s.File+":"+s.Name]
		ms.Desc, ms.Described = d, ok && strings.TrimSpace(d.Owner) != ""
		var cands []mapAddr
		for _, a := range byName[s.Name] {
			if a.typ == 'T' || a.typ == 't' || a.typ == 'L' {
				cands = append(cands, a)
			}
		}
		if len(cands) > 0 {
			used[s.Name] = true
			sort.Slice(cands, func(i, j int) bool { return cands[i].addr < cands[j].addr })
			ms.Addr = cands[0].addr
			ms.Bytes = sizeOf(cands[0].addr)
			var parts []string
			for _, c := range cands {
				parts = append(parts, fmt.Sprintf("0x%08x", c.addr))
			}
			ms.AddrText = strings.Join(parts, "|")
			res.Bound++
		}
		syms[i] = ms
	}
	res.Syms = len(syms)
	// a data cell is bound by name too (the linked C module is one text blob: nm marks most data `t`)
	gaddr := make([]string, len(ix.Globals))
	for i, g := range ix.Globals {
		var parts []string
		for _, a := range byName[g.Name] {
			parts = append(parts, fmt.Sprintf("0x%08x", a.addr))
		}
		if len(parts) > 0 {
			used[g.Name] = true
			sort.Strings(parts)
			gaddr[i] = strings.Join(parts, "|")
		}
	}
	seenNm := map[string]bool{}
	for _, a := range addrs {
		if !used[a.name] && !strings.Contains(a.name, ".") && !seenNm[a.name] {
			seenNm[a.name] = true
			res.NmOnly++
		}
	}

	// call edges by symbol key
	keyIdx := ix.ByKey
	type edge struct{ from, to *mapSym }
	var edges []edge
	for _, c := range ix.Calls {
		fi, ok1 := keyIdx[c[0]]
		ti, ok2 := keyIdx[c[1]]
		if ok1 && ok2 {
			edges = append(edges, edge{syms[fi], syms[ti]})
		}
	}
	res.Calls = len(edges)

	// modules
	type modInfo struct {
		name                   string
		files                  []string
		funcs, labels, globals int
		bytes                  int
		out, in                map[string]int // module -> calls
		outSyms                []edge
		offEntry               int
		knobs                  []sxKnob
	}
	order := []string{}
	mi := map[string]*modInfo{}
	get := func(n string) *modInfo {
		if m, ok := mi[n]; ok {
			return m
		}
		m := &modInfo{name: n, out: map[string]int{}, in: map[string]int{}}
		mi[n] = m
		order = append(order, n)
		return m
	}
	for _, m := range mods {
		get(m.Name)
	}
	for _, f := range ix.FileNames {
		m := get(mapModOf(f, mods))
		m.files = append(m.files, f)
	}
	for _, s := range syms {
		m := get(s.Module)
		if s.Kind == "label" {
			m.labels++
		} else {
			m.funcs++
		}
		m.bytes += s.Bytes
	}
	for _, g := range ix.Globals {
		get(mapModOf(g.File, mods)).globals++
	}
	entrySet := map[string]map[string]bool{}
	for m, l := range entries {
		entrySet[m] = map[string]bool{}
		for _, s := range l {
			entrySet[m][s] = true
		}
	}
	for _, e := range edges {
		if e.from.Module == e.to.Module {
			continue
		}
		a, b := get(e.from.Module), get(e.to.Module)
		a.out[e.to.Module]++
		b.in[e.from.Module]++
		a.outSyms = append(a.outSyms, e)
		if !entrySet[e.to.Module][e.to.Name] {
			a.offEntry++
		}
	}
	for _, k := range sxControls(ix, mods) {
		get(k.Module).knobs = append(get(k.Module).knobs, k)
	}
	res.Modules = len(order)

	// drafts: every symbol, file and module without an owner text
	var drafts []string
	draft := func(id, kind, owner, agent string) {
		drafts = append(drafts, strings.Join([]string{id, kind, mapCell(owner), mapCell(agent)}, "\t"))
	}
	for _, m := range mods {
		if d, ok := descs["module:"+m.Name]; !ok || strings.TrimSpace(d.Owner) == "" {
			draft("module:"+m.Name, "module", "", "")
		}
	}
	for _, f := range ix.FileNames {
		if d, ok := descs["file:"+f]; !ok || strings.TrimSpace(d.Owner) == "" {
			purpose := ""
			if ls := pySplitLines(ix.Files[f]); len(ls) > 0 {
				for _, l := range ls[:min(8, len(ls))] {
					if s := strings.Trim(pyStrip(l), " ;/*#\""); utf8Len(s) > 8 {
						purpose = sxHead(s, 180)
						break
					}
				}
			}
			draft("file:"+f, "file", purpose, "")
		}
	}
	seenID := map[string]bool{}
	for _, s := range syms {
		id := "function:" + s.File + ":" + s.Name
		if seenID[id] {
			continue
		}
		seenID[id] = true
		if !s.Described {
			draft(id, "function", s.Summary, s.Signature)
		}
	}
	res.Missing = len(drafts)

	// ---- write ----
	out := rq.Out
	if out == "" {
		out = filepath.Join(rq.Root, "builds", "codemap", rq.Tag)
	}
	res.Dir = filepath.ToSlash(out)
	res.Entry = res.Dir + "/" + mapEntryName
	tmp := out + ".tmp"
	_ = os.RemoveAll(tmp)
	if err := os.MkdirAll(filepath.Join(tmp, "modules"), 0o755); err != nil {
		return nil, err
	}
	write := func(rel, body string) error {
		return os.WriteFile(filepath.Join(tmp, filepath.FromSlash(rel)), []byte(body), 0o644)
	}

	// SYMBOLS.tsv
	var sb strings.Builder
	sb.WriteString("name\tkind\tmodule\tfile\tline\taddr\tbytes\texported\tdescription\n")
	for _, s := range syms {
		kind := "func"
		if s.Kind == "label" {
			kind = "asm"
		}
		b := ""
		if s.Bytes > 0 {
			b = strconv.Itoa(s.Bytes)
		}
		fmt.Fprintf(&sb, "%s\t%s\t%s\t%s\t%d\t%s\t%s\t%v\t%s\n", s.Name, kind, s.Module, s.File, s.Line, s.AddrText, b, s.Exported, mapCell(mapDescText(s)))
	}
	for gi, g := range ix.Globals {
		fmt.Fprintf(&sb, "%s\tdata\t%s\t%s\t%d\t%s\t\t%v\t%s\n", g.Name, mapModOf(g.File, mods), g.File, g.Line, gaddr[gi], !g.IsStatic && !g.Local, mapCell(g.Summary))
	}
	if err := write("SYMBOLS.tsv", sb.String()); err != nil {
		return nil, err
	}
	// CALLS.tsv
	sb.Reset()
	sb.WriteString("caller\tcallee\tcaller_module\tcallee_module\tcaller_file\tcallee_file\tcallee_addr\n")
	for _, e := range edges {
		fmt.Fprintf(&sb, "%s\t%s\t%s\t%s\t%s\t%s\t%s\n", e.from.Name, e.to.Name, e.from.Module, e.to.Module, e.from.File, e.to.File, e.to.AddrText)
	}
	if err := write("CALLS.tsv", sb.String()); err != nil {
		return nil, err
	}
	// DRAFT_DESCRIPTIONS.tsv
	sort.Strings(drafts)
	if err := write("DRAFT_DESCRIPTIONS.tsv", "id\tkind\towner_text\tagent_text\n"+strings.Join(drafts, "\n")+map[bool]string{true: "\n", false: ""}[len(drafts) > 0]); err != nil {
		return nil, err
	}

	// module pages
	byModule := map[string][]*mapSym{}
	for _, s := range syms {
		byModule[s.Module] = append(byModule[s.Module], s)
	}
	for _, name := range order {
		m := mi[name]
		var b strings.Builder
		fmt.Fprintf(&b, "# Module %s\n\n", name)
		if d, ok := descs["module:"+name]; ok && strings.TrimSpace(d.Owner) != "" {
			fmt.Fprintf(&b, "%s\n\n", d.Owner)
			if strings.TrimSpace(d.Agent) != "" {
				fmt.Fprintf(&b, "Technical: %s\n\n", d.Agent)
			}
		} else {
			b.WriteString("(no module description yet: a draft row is in DRAFT_DESCRIPTIONS.tsv)\n\n")
		}
		fmt.Fprintf(&b, "Build %s. %d files, %d C functions, %d asm labels, %d data cells, about %d bytes of code in this build. [Back to the index](../index.md)\n\n",
			rq.Tag, len(m.files), m.funcs, m.labels, m.globals, m.bytes)
		if es := entries[name]; len(es) > 0 {
			fmt.Fprintf(&b, "Entry points (other modules may call these): %s\n\n", strings.Join(mapCodeList(es), ", "))
		}
		b.WriteString("## Calls into other modules\n\n")
		if len(m.out) == 0 {
			b.WriteString("None.\n\n")
		} else {
			fmt.Fprintf(&b, "%d call edges, %d of them into a symbol that is not an entry point of the callee.\n\n", len(m.outSyms), m.offEntry)
			b.WriteString("| module | calls | called by this module |\n|---|---|---|\n")
			for _, o := range sortedStrKeys(m.out) {
				var names []string
				seen := map[string]bool{}
				for _, e := range m.outSyms {
					if e.to.Module == o && !seen[e.to.Name] {
						seen[e.to.Name] = true
						names = append(names, e.to.Name)
					}
				}
				sort.Strings(names)
				more := ""
				if len(names) > 12 {
					more = fmt.Sprintf(" and %d more", len(names)-12)
					names = names[:12]
				}
				fmt.Fprintf(&b, "| [%s](%s.md) | %d | %s%s |\n", o, o, m.out[o], strings.Join(mapCodeList(names), ", "), more)
			}
			b.WriteString("\n")
		}
		b.WriteString("## Called by other modules\n\n")
		if len(m.in) == 0 {
			b.WriteString("None.\n\n")
		} else {
			b.WriteString("| module | calls |\n|---|---|\n")
			for _, o := range sortedStrKeys(m.in) {
				fmt.Fprintf(&b, "| [%s](%s.md) | %d |\n", o, o, m.in[o])
			}
			b.WriteString("\n")
		}
		if len(m.knobs) > 0 {
			b.WriteString("## Knobs\n\n| knob | value | where | gate |\n|---|---|---|---|\n")
			for _, k := range m.knobs {
				fmt.Fprintf(&b, "| `%s` | %s | %s:%d | %s |\n", k.Name, mapMD(k.Value), k.File, k.Line, mapMD(sxHead(k.Gates, 100)))
			}
			b.WriteString("\n")
		}
		b.WriteString("## Files\n\n")
		for _, f := range m.files {
			d := descs["file:"+f]
			fmt.Fprintf(&b, "- `%s` %s\n", f, mapMD(d.Owner))
		}
		b.WriteString("\n## Functions\n\nAddress and bytes are from the build's symbols; bytes is the distance to the next symbol. A symbol with no address is not in this build (compiled out, or inlined).\n\n")
		b.WriteString("| symbol | address | bytes | where | what it does |\n|---|---|---|---|---|\n")
		list := byModule[name]
		sort.SliceStable(list, func(i, j int) bool {
			if list[i].File != list[j].File {
				return list[i].File < list[j].File
			}
			return list[i].Line < list[j].Line
		})
		for _, s := range list {
			by := ""
			if s.Bytes > 0 {
				by = strconv.Itoa(s.Bytes)
			}
			addr := s.AddrText
			if addr == "" {
				addr = "-"
			}
			fmt.Fprintf(&b, "| `%s` | %s | %s | %s:%d | %s |\n", s.Name, addr, by, s.File, s.Line, mapMD(mapDescText(s)))
		}
		if err := write("modules/"+name+".md", b.String()); err != nil {
			return nil, err
		}
	}

	// index.md
	var b strings.Builder
	fmt.Fprintf(&b, "# Code map of build %s\n\n", rq.Tag)
	flav := man.Flags.Flavour
	if flav == "" {
		flav = "?"
	}
	fmt.Fprintf(&b, "- Build: `%s`, %s flavour, optimization %s, commit `%s`%s, built %s\n", rq.Tag, flav, orDash(man.Flags.Opt), orDash(man.Describe), map[bool]string{true: " (dirty)", false: ""}[man.Dirty], orDash(man.Built))
	if man.CaveSize > 0 {
		fmt.Fprintf(&b, "- Cave: %d of %d bytes used\n", man.CaveUsed, man.CaveSize)
	}
	fmt.Fprintf(&b, "- Source read from: %s\n- Symbols from: %s\n", res.Source, rq.From)
	fmt.Fprintf(&b, "- Counts: %d symbols (%d with an address in this build), %d call edges, %d modules; %d build symbols have no source definition\n",
		res.Syms, res.Bound, res.Calls, res.Modules, res.NmOnly)
	for _, n := range res.Notes {
		fmt.Fprintf(&b, "- NOTE: %s\n", n)
	}
	b.WriteString("\nThis folder is generated by `h7 map` for this build and is never committed. To read the map of the build the console runs: `xbx codemap`.\n\n")
	b.WriteString("## Modules\n\nOne page per module: what it does, who calls it, its knobs, every function with its address.\n\n")
	b.WriteString("| module | what it is | files | functions | asm labels | bytes | calls out | called by |\n|---|---|---|---|---|---|---|---|\n")
	for _, name := range order {
		m := mi[name]
		what := ""
		if d, ok := descs["module:"+name]; ok {
			what = sxHead(d.Owner, 140)
		}
		fmt.Fprintf(&b, "| [%s](modules/%s.md) | %s | %d | %d | %d | %d | %d | %d |\n", name, name, mapMD(what), len(m.files), m.funcs, m.labels, m.bytes, len(m.outSyms), sumInts(m.in))
	}
	b.WriteString("\n## Tables\n\n- `SYMBOLS.tsv`: every function, asm label and data cell with its module, file:line, address and bytes\n- `CALLS.tsv`: every call edge with both modules\n")
	fmt.Fprintf(&b, "- `DRAFT_DESCRIPTIONS.tsv`: %d symbols, files or modules have no description yet; the rows are drafts to copy into docs/codemap/descriptions.tsv (they never block a build)\n", res.Missing)
	b.WriteString("- `map.json`: this header for tools\n")
	if err := write(mapEntryName, b.String()); err != nil {
		return nil, err
	}
	hdr, _ := json.MarshalIndent(map[string]any{
		"tag": rq.Tag, "commit": man.Commit, "dirty": man.Dirty, "flavour": flav, "source": res.Source, "symbols_from": rq.From,
		"entry": res.Entry, "symbols": res.Syms, "bound": res.Bound, "calls": res.Calls, "modules": res.Modules, "missing_descriptions": res.Missing,
		"notes": res.Notes, "generated_utc": time.Now().UTC().Format("2006-01-02T15:04:05Z"),
	}, "", "  ")
	if err := write("map.json", string(hdr)+"\n"); err != nil {
		return nil, err
	}
	if err := os.RemoveAll(out); err != nil {
		return nil, err
	}
	if err := os.Rename(tmp, out); err != nil {
		return nil, err
	}
	res.Elapsed = time.Since(t0)
	return res, nil
}

func utf8Len(s string) int { return len([]rune(s)) }

func firstLine(s string) string {
	l, _, _ := strings.Cut(s, "\n")
	return l
}

func orDash(s string) string {
	if s == "" {
		return "-"
	}
	return s
}

func sumInts(m map[string]int) int {
	n := 0
	for _, v := range m {
		n += v
	}
	return n
}

// mapCell makes text safe for a TSV cell.
func mapCell(s string) string {
	return strings.NewReplacer("\t", " ", "\r", " ", "\n", " ").Replace(s)
}

// mapMD makes text safe for a markdown table cell.
func mapMD(s string) string {
	return strings.NewReplacer("|", "\\|", "\r", " ", "\n", " ").Replace(s)
}

func mapCodeList(names []string) []string {
	out := make([]string, len(names))
	for i, n := range names {
		out[i] = "`" + n + "`"
	}
	return out
}

// mapDescText is the owner text of a symbol, else its source comment (marked as a draft).
func mapDescText(s *mapSym) string {
	if s.Described {
		return s.Desc.Owner
	}
	if s.Summary != "" {
		return "(draft) " + s.Summary
	}
	return "(no description)"
}
