package ratchet

import (
	"go/parser"
	"go/token"
	"maps"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"testing"
)

const (
	hdr   = "key\tmeasure\trule\tparam\tband\tgrow\tstate\tnote\n"
	h7    = "tools/code/h7"
	fs    = "xbe/release/bytes/module/filesystem"
	cu    = "xbe/release/bytes/module/culler"
	bytes = "xbe/release/bytes"
)

func row7(k, rule, p, band, grow, st string) string {
	return strings.Join([]string{k, "m", rule, p, band, grow, st}, "\t")
}
func row(k, rule, p, band, grow, st string) string { return row7(k, rule, p, band, grow, st) + "\t-\n" }

var (
	rCode   = row("tools/code/*", "step", "1", "-", "none", "on")
	rChecks = row("tools/h7/checks", "lock", "-", "-", "none", "on")
	rBench  = row("tools/h7/bench", "step", "5", "4%", "none", "report")
	rBytes  = row(bytes, "lock", "-", "-", "budget", "on")
	rMod    = row(bytes+"/module/*", "lock", "-", "-", "budget", "on")
	rRegion = row("xbe/dev/region", "cap", "10485760", "-", "none", "on")
	rTimed  = row("xbe/bench/t", "step", "20", "5%", "none", "on")
	rest    = []string{rChecks, rBench, rBytes, rMod, rRegion, rTimed}
)

func mk(rows ...string) []byte { return []byte(hdr + strings.Join(rows, "")) }
func fx() []byte               { return mk(append([]string{rCode}, rest...)...) }

var baseVals = map[string]int64{
	"tools/h7/checks": 32, h7: 22056, "tools/code/re": 80, "tools/h7/bench": 100, bytes: 444800,
	fs: 8118, cu: 44187, "xbe/dev/region": 10485760, "xbe/bench/t": 100,
}

func vals(over map[string]int64) map[string]int64 {
	v := maps.Clone(baseVals)
	maps.Copy(v, over)
	return v
}

func judge(t *testing.T, file []byte, over, added map[string]int64, grants, ticket string) Report {
	t.Helper()
	r, err := Judge(Input{Head: file, Base: file, HeadVal: vals(over), BaseVal: vals(nil), Added: added,
		Grants: []byte(grants), Ticket: ticket})
	if err != nil {
		t.Fatal(err)
	}
	return r
}

func get(t *testing.T, r Report, key string) Result {
	t.Helper()
	i := slices.IndexFunc(r.Rows, func(x Result) bool { return x.Key == key })
	if i < 0 {
		t.Fatalf("no row %s", key)
	}
	return r.Rows[i]
}

func chk(t *testing.T, ok bool, a ...any) {
	t.Helper()
	if !ok {
		t.Error(a...)
	}
}

// want checks the verdict of one key and, when allowed >= 0, its allowed value.
func want(t *testing.T, r Report, key, verdict string, allowed int64) {
	t.Helper()
	x := get(t, r, key)
	chk(t, x.Verdict == verdict && (allowed < 0 || x.Allowed == allowed), key, x.Verdict, x.Allowed, "want", verdict, allowed)
}

func total(t *testing.T, r Report, verdict string) {
	t.Helper()
	chk(t, r.Verdict == verdict, r.Line())
}

type m = map[string]int64

func TestVerdicts(t *testing.T) {
	floor := mk(append([]string{row("tools/code/*", "step", "1", "-", "none", "floor")}, rest...)...)
	valve := mk(append([]string{row("tools/code/*", "step", "1", "-", "none", "valve")}, rest...)...)
	rc, rg, bn := "tools/code/re", "xbe/dev/region", "tools/h7/bench"
	for _, c := range []struct {
		file      []byte
		over, add m
		key, verd string
		allowed   int64
	}{
		{nil, m{"tools/h7/checks": 32}, nil, "tools/h7/checks", "PASS", 32},
		{nil, m{"tools/h7/checks": 33}, nil, "tools/h7/checks", "FAIL", 32},
		{nil, m{h7: 22053}, m{h7: 3}, h7, "PASS", -1},
		{nil, m{h7: 22056}, m{h7: 3}, h7, "FAIL", 22053},
		{nil, m{h7: 21835}, m{h7: 500}, h7, "PASS", -1},
		{nil, m{h7: 21836}, m{h7: 500}, h7, "FAIL", 21835},
		{nil, m{rc: 80}, m{rc: 10}, rc, "FAIL", 79},
		{floor, m{h7: 22056}, m{h7: 500}, h7, "PASS", -1},
		{floor, m{h7: 22057}, m{h7: 500}, h7, "FAIL", -1},
		{valve, m{h7: 22000}, m{h7: 1}, h7, "VALVE", -1},
		{valve, nil, m{h7: 0}, h7, "PASS", -1},
		{nil, m{rg: 10485760}, nil, rg, "PASS", -1},
		{nil, m{rg: 10485761}, nil, rg, "FAIL", -1},
		{nil, m{"xbe/bench/t": 105}, nil, "xbe/bench/t", "PASS", -1},
		{nil, m{"xbe/bench/t": 106}, nil, "xbe/bench/t", "FAIL", -1},
	} {
		if c.file == nil {
			c.file = fx()
		}
		r := judge(t, c.file, c.over, c.add, "", "1")
		want(t, r, c.key, c.verd, c.allowed)
		total(t, r, map[bool]string{true: "PASS", false: "FAIL"}[c.verd == "PASS" || c.verd == "REPORT"])
	}
	r := judge(t, valve, nil, m{h7: 0}, "", "1")
	chk(t, strings.Contains(r.Line(), "valve=1") && r.Verdict == "PASS", r.Line())
	r = judge(t, fx(), m{bn: 120}, nil, "", "1")
	want(t, r, bn, "REPORT", -1)
	chk(t, get(t, r, bn).Over, "not over")
	total(t, r, "PASS")
	r = judge(t, fx(), m{bn: 101}, m{bn: 10}, "", "1")
	chk(t, get(t, r, bn).Over && get(t, r, bn).Allowed == 99 && strings.Contains(r.Line(), "allowed=99 over") && r.Verdict == "PASS", r.Line())
}

const grant857 = "t\t857\t" + fs + "\t2048\n"

var case17 = m{fs: 10000, bytes: 446682}

func TestCase17(t *testing.T) {
	r := judge(t, fx(), case17, nil, grant857, "857")
	want(t, r, fs, "PASS", 10166)
	want(t, r, bytes, "PASS", 446848)
	total(t, r, "PASS")
	l := judge(t, fx(), m{fs: 11000, bytes: 446682}, nil, grant857, "857").Line()
	chk(t, strings.Contains(l, " pay=834 grant=2048") && strings.Count(l, "pay=") == 1, l)
	want(t, judge(t, fx(), m{cu: 44500}, nil, grant857, "857"), cu, "FAIL", 44187)
	// growers: by head minus base, then by size, leaves only; the first run has non-growers (b, f) and a nonleaf (x) too
	line := func(head, base, add m) string {
		r, _ := Judge(Input{Head: fx(), Base: fx(), HeadVal: vals(head), BaseVal: vals(base), Added: add})
		return r.Line()
	}
	base := m{h7 + "/a.go": 5, h7 + "/b.go": 20, h7 + "/c.go": 3, h7 + "/d.go": 1, h7 + "/f.go": 7, h7 + "/g.go": 5, h7 + "/x": 8}
	head := m{h7: 22060, h7 + "/a.go": 5, h7 + "/b.go": 20, h7 + "/c.go": 12, h7 + "/d.go": 2, h7 + "/e.go": 4, h7 + "/f.go": 7, h7 + "/g.go": 5, h7 + "/x": 30, h7 + "/x/y.go": 7}
	k := h7 + "/"
	chk(t, strings.HasSuffix(line(head, base, nil), " pay=4 "+k+"c.go "+k+"x/y.go "+k+"e.go "+k+"d.go "+k+"b.go"), line(head, base, nil))
	chk(t, strings.HasSuffix(line(base, base, m{h7: 3}), " pay=3 "+k+"b.go "+k+"x "+k+"f.go "+k+"a.go "+k+"g.go"), line(base, base, m{h7: 3}))
	r = judge(t, fx(), case17, nil, grant857, "900")
	want(t, r, fs, "FAIL", -1)
	want(t, r, bytes, "FAIL", -1)
	for _, k := range []string{bytes, h7} {
		r := judge(t, fx(), nil, nil, "t\t857\t"+k+"\t100\n", "857")
		chk(t, len(r.BadGrants) == 1, r.BadGrants)
		total(t, r, "PASS")
	}
	r = judge(t, mk(strings.Replace(rBytes, "budget", "none", 1), rMod), case17, nil, grant857, "857")
	want(t, r, bytes, "FAIL", 444800)
	want(t, r, fs, "PASS", 10166)
	x := get(t, judge(t, fx(), nil, nil, "t\t857\t"+fs+"\t100\nt\t857\t"+fs+"\t900\n", "857"), fs)
	chk(t, x.Grant == 900 && x.Allowed == 8118+900, x)
	nk := bytes + "/module/newmod"
	want(t, judge(t, fx(), m{nk: 500}, nil, "", "857"), nk, "FAIL", 0)
	r = judge(t, fx(), m{nk: 500}, nil, "t\t857\t"+nk+"\t500\n", "857")
	want(t, r, nk, "PASS", 500)
	total(t, r, "PASS")
}
func TestCase23(t *testing.T) {
	for _, c := range [][3]string{{"tools/h7/checks", "UNMEASURED", "FAIL"}, {"tools/h7/bench", "REPORT", "PASS"}} {
		over := vals(nil)
		delete(over, c[0])
		r, _ := Judge(Input{Head: fx(), Base: fx(), HeadVal: over, BaseVal: vals(nil)})
		want(t, r, c[0], c[1], -1)
		total(t, r, c[2])
	}
}

// loose judges head against fx() with unchanged values.
func loose(t *testing.T, head []byte, approvals string) Report {
	t.Helper()
	r, err := Judge(Input{Head: head, Base: fx(), HeadVal: vals(nil), BaseVal: vals(nil), Approvals: []byte(approvals), Ticket: "903"})
	if err != nil {
		t.Fatal(err)
	}
	return r
}

var floorCode = row("tools/code/*", "step", "1", "-", "none", "floor")

func floorHead() []byte { return mk(append([]string{floorCode}, rest...)...) }
func floorToken() string {
	return Token("903\t"+row7("tools/code/*", "step", "1", "-", "none", "on")+"\t-", row7("tools/code/*", "step", "1", "-", "none", "floor")+"\t-")
}

func TestCase24(t *testing.T) {
	r := loose(t, floorHead(), "")
	total(t, r, "FAIL")
	chk(t, len(r.Loosenings) == 1 && r.Loosenings[0].Token == floorToken() && !r.Loosenings[0].Approved, r.Loosenings)
	chk(t, strings.Contains(r.Line(), "loosen tools/code/* needs: valve tools/code/* "+floorToken()), r.Line())
	appr := "2026-12-14\t10:00\tVALVE tools/code/* " + floorToken() + "\n"
	r = loose(t, floorHead(), appr)
	total(t, r, "PASS")
	chk(t, get(t, r, h7).State == "floor", "not judged as floor")
	r, _ = Judge(Input{Head: floorHead(), Base: fx(), HeadVal: vals(nil), BaseVal: vals(nil), Approvals: []byte(appr), Ticket: "904"}) // recorded for #903: not valid under #904
	total(t, r, "FAIL")
}
func TestCase27(t *testing.T) {
	r := loose(t, mk(append([]string{rCode}, rest[1:]...)...), "")
	total(t, r, "FAIL")
	chk(t, len(r.Loosenings) == 1 && r.Loosenings[0].Key == "tools/h7/checks", r.Loosenings)
}
func TestCase28(t *testing.T) {
	b, _ := Judge(Input{Head: mk(row("tools/code/*", "step", "1", "-", "none", "valve")), HeadVal: m{}, BaseVal: m{}})
	chk(t, b.Verdict == "PASS", "new file must not loosen")
	r, err := Judge(Input{Head: mk(rCode), Base: mk(row("tools/code/*", "step", "1", "5%", "none", "valve")), // an old base may break the band rules
		HeadVal: m{}, BaseVal: m{}})
	chk(t, err == nil && r.Verdict == "FAIL" && len(r.Loosenings) == 1, err, r)
}
func TestCase29(t *testing.T) {
	head := mk(rCode, rChecks, row("tools/h7/bench", "step", "5", "4%", "none", "on"), rBytes, rMod,
		row("xbe/dev/region", "cap", "1048576", "-", "none", "on"),
		row("xbe/bench/t", "step", "20", "5%", "none", "valve"), row("new/row", "lock", "-", "-", "none", "on"))
	head = []byte(strings.Replace(string(head), "tools/h7/checks\tm\tlock\t-\t-\tnone\ton\t-", "tools/h7/checks\tm\tlock\t-\t-\tnone\ton\tnote", 1))
	head2 := mk(rCode, rChecks, row("tools/h7/bench", "step", "3", "2%", "none", "report"), rBytes, rMod,
		row("xbe/dev/region", "cap", "20000000", "-", "none", "on"), row("xbe/bench/t", "step", "20", "10%", "none", "on"))
	for i, h := range [][]byte{head, head2} {
		r := loose(t, h, "")
		chk(t, len(r.Loosenings) == []int{0, 3}[i], r.Loosenings)
	}
}
func TestCase31(t *testing.T) {
	for _, c := range []struct{ file, line string }{
		{hdr + rChecks + rChecks, "line 3"},
		{hdr + row("a", "bogus", "-", "-", "none", "on"), "line 2"},
		{hdr + row("a", "cap", "-", "-", "none", "on"), "line 2"},
		{"key\tx\n", "line 1"},
		{hdr + row("a", "lock", "-", "-", "none", "on floor"), "line 2"},
		{hdr + row("a", "lock", "-", "-5%", "none", "on"), "line 2"},
		{hdr + row("a", "step", "5", "+5", "none", "on"), "line 2"},
		{hdr + row("a", "step", "-1", "-", "none", "on"), "line 2"},
	} {
		_, err := ParseTargets([]byte(c.file))
		chk(t, err != nil && strings.Contains(err.Error(), c.line), c.file, err)
	}
	_, err := Judge(Input{Head: []byte("key\tx\n")})
	chk(t, err != nil, "Judge must report the error")
}
func TestCase33(t *testing.T) {
	r := judge(t, fx(), case17, nil, grant857, "857")
	const exp = "ratchet PASS rows=7 on=6 report=1 floor=0 valve=0 | xbe/release/bytes 444800>446682 PASS grant=2048" +
		" | xbe/release/bytes/module/filesystem 8118>10000 PASS grant=2048"
	chk(t, r.Line() == exp, r.Line())
	log := r.LogLines("T", "H", "857")
	chk(t, len(log) == 9 && log[6] == "T\tH\t857\txbe/release/bytes\t444800\t446682\t446848\tPASS", log)
}
func TestCase34(t *testing.T) {
	goSrc := "package x\n\n// c\n/* block\n still */\nfunc f() {\n\ta := \"//x\" // t\n\t/* c */ b()\n}\n"
	for _, c := range []struct {
		name, text string
		n          int64
	}{
		{"a.go", goSrc, 5},
		{"a.go", "s := `a /* b`\nc := \"/*\"\nd := '\"'\ne()\n", 4},
		{"a.go", "s := `\n/* x\n`\nd()\n", 4},
		{"a.asm", "; c\n  mov eax,1 ; t\n\nlabel:\n", 2},
		{"a.sh", "#!/bin/sh\n# c\necho hi # t\n\nls\n", 2},
		{"a.md", "a\n\nb\n", 2},
	} {
		chk(t, CodeLines(c.name, c.text) == c.n, c.name, c.text)
	}
	n, err := Matches("Foo foo bar", []string{"foo", "BAR"})
	chk(t, n == 3 && err == nil, n, err)
	_, err = Matches("x", []string{"("})
	chk(t, err != nil, "bad regex")
}
func TestCase36(t *testing.T) {
	for i, h := range []string{row(h7, "lock", "-", "-", "none", "report"), row(h7, "step", "1", "-", "none", "on")} {
		r, err := Judge(Input{Head: mk(rCode, h), Base: mk(rCode), HeadVal: m{h7: 1}, BaseVal: m{h7: 1}})
		chk(t, err == nil && len(r.Loosenings) == 1-i && (i == 1 || r.Loosenings[0].Key == h7) && (r.Verdict == "FAIL") == (i == 0), err, r)
	}
}
func TestCase38(t *testing.T) {
	r, err := Judge(Input{Head: mk(rBytes), Unchanged: []string{"xbe/"}})
	chk(t, err == nil && r.Verdict == "PASS" && len(r.Rows) == 0, err, r)
	r, _ = Judge(Input{Head: mk(rBytes), Unchanged: []string{"tools/"}})
	chk(t, r.Verdict == "FAIL", "an unmeasured on row outside the unchanged prefixes passed", r)
}
func TestCase39(t *testing.T) {
	none := strings.Replace(rBytes, "budget", "none", 1)
	lz := func(base, head string) []Loosening {
		r, _ := Judge(Input{Head: mk(head), Base: mk(base), Unchanged: []string{"xbe/"}})
		return r.Loosenings
	}
	a, b := lz(none, rBytes), lz(none, strings.TrimSuffix(rBytes, "-\n")+"b\n")
	chk(t, len(lz(rBytes, none)) == 0 && len(a) == 1 && len(b) == 1 && a[0].Token != b[0].Token, "budget>none must not loosen, none>budget must, and the token must cover the note", a, b)
	chk(t, len(Token("old", "new")) == 8 && Token("old", "new") != Token("old", ""), "token")
}
func TestCase40(t *testing.T) {
	const k = "xbe/dev/region"
	capRow := func(grow string) []byte { return mk(row(k, "cap", "10485760", "-", grow, "on")) }
	run := func(file []byte, g string) Report {
		r, _ := Judge(Input{Head: file, Base: file, HeadVal: m{k: 10485800}, BaseVal: m{k: 10485760}, Grants: []byte(g), Ticket: "9"})
		return r
	}
	g := "t\t9\t" + k + "\t100\n"
	want(t, run(capRow("budget"), ""), k, "FAIL", 10485760)
	want(t, run(capRow("budget"), g), k, "PASS", 10485860)
	r := run(capRow("none"), g)
	chk(t, len(r.BadGrants) == 1 && r.Verdict == "FAIL", r.Line())
	r, _ = Judge(Input{Head: capRow("budget"), Base: capRow("none")})
	chk(t, len(r.Loosenings) == 1, "none>budget must loosen")
}
func TestCase41(t *testing.T) {
	two := mk(append([]string{row("tools/code/*", "step", "2", "-", "none", "floor")}, rest...)...) // the same key, another row text
	run := func(n, add int64, appr, ticket string, head []byte) Report {
		r, _ := Judge(Input{Head: head, Base: head, HeadVal: vals(m{h7: 22056}), BaseVal: vals(m{Touches + "tools/code/*": n}),
			Added: m{h7: add}, Approvals: []byte(appr), Ticket: ticket})
		return r
	}
	want(t, run(19, 500, "", "903", floorHead()), h7, "PASS", 22056)
	r := run(20, 0, "", "903", floorHead())
	chk(t, len(r.Expired) == 0 && !get(t, r, h7).Touched, "an untouched floor row lapsed", r.Line())
	r = run(20, 500, "", "903", floorHead())
	want(t, r, h7, "FAIL", 21835)
	chk(t, len(r.Expired) == 1 && strings.Contains(r.Line(), r.Expired[0]) && get(t, r, h7).Touched, r.Line())
	line := strings.SplitAfter(r.Expired[0], "with: ")[1]
	want(t, run(20, 500, line, "903", floorHead()), h7, "PASS", 22056)
	want(t, run(40, 500, line, "903", floorHead()), h7, "FAIL", 21835) // another touch count
	want(t, run(20, 500, line, "904", floorHead()), h7, "FAIL", 21835) // another ticket
	want(t, run(20, 500, line, "903", two), h7, "FAIL", -1)            // another row text
}
func TestAdaptiveStep(t *testing.T) {
	// Fractional steps and decoupled bands parse cleanly.
	f := mk(
		row("tools/code", "step", "1", "-", "budget", "on"),
		row("xbe/bench/ms", "step", "0.5", "4%", "none", "on"),
		row("xbe/bench/zero", "step", "0", "4%", "none", "on"),
		row("xbe/bench/lock", "lock", "-", "4%", "none", "on"),
	)
	if _, err := ParseTargets(f); err != nil {
		t.Fatal(err)
	}
	// Per-row Steps override: 0.5% of 10000 = 50 -> allowed 9950.
	r, err := Judge(Input{
		Head: f, Base: f,
		HeadVal: m{"tools/code": 9950, "xbe/bench/ms": 100, "xbe/bench/zero": 104, "xbe/bench/lock": 104},
		BaseVal: m{"tools/code": 10000, "xbe/bench/ms": 100, "xbe/bench/zero": 100, "xbe/bench/lock": 100},
		Added:   m{"tools/code": 10000},
		Steps:   map[string]float64{"tools/code": 0.5},
	})
	chk(t, err == nil && r.Verdict == "PASS", err, r.Line())
	x := get(t, r, "tools/code")
	chk(t, x.Allowed == 9950 && x.Step == 0.5 && x.DefaultStep == 1 && !x.Backoff, x)

	// Owner backoff judges at step=0 (zero-regression) and marks Backoff=true with pre-backoff Step.
	r, err = Judge(Input{
		Head: f, Base: f,
		HeadVal:   m{"tools/code": 10000, "xbe/bench/ms": 100, "xbe/bench/zero": 100, "xbe/bench/lock": 100},
		BaseVal:   m{"tools/code": 10000, "xbe/bench/ms": 100, "xbe/bench/zero": 100, "xbe/bench/lock": 100},
		Added:     m{"tools/code": 10000},
		Steps:     map[string]float64{"tools/code": 0.5},
		Approvals: []byte("backoff tools/code\n"),
	})
	chk(t, err == nil && r.Verdict == "PASS", err, r.Line())
	x = get(t, r, "tools/code")
	chk(t, x.Allowed == 10000 && x.Backoff && x.Step == 0.5, x)

	// Best low-water mark anchors noisy band rows to min(base, best) + band.
	r, err = Judge(Input{
		Head: f, Base: f,
		HeadVal: m{"tools/code": 10000, "xbe/bench/ms": 105, "xbe/bench/zero": 100, "xbe/bench/lock": 105},
		BaseVal: m{"tools/code": 10000, "xbe/bench/ms": 103, Best + "xbe/bench/ms": 100, "xbe/bench/zero": 100, "xbe/bench/lock": 103, Best + "xbe/bench/lock": 100},
	})
	chk(t, err == nil && r.Verdict == "FAIL", err, r.Line())
	want(t, r, "xbe/bench/ms", "FAIL", 104)
	want(t, r, "xbe/bench/lock", "FAIL", 104)
	chk(t, get(t, r, "xbe/bench/ms").HasBand && !get(t, r, "tools/code").HasBand, r.Rows)

	// A zero best/<key> never collapses anchor, and an unmeasured report band row sets Measured=false.
	repRow := mk(row("tools/h7/bench", "step", "5", "4%", "none", "report"))
	r, err = Judge(Input{
		Head: repRow, Base: repRow,
		HeadVal: m{},
		BaseVal: m{"tools/h7/bench": 100, Best + "tools/h7/bench": 0},
	})
	chk(t, err == nil && r.Verdict == "PASS", err, r.Line())
	bx := get(t, r, "tools/h7/bench")
	chk(t, bx.HasBand && !bx.Measured && bx.Allowed == 104, bx)

	// HalveStep snaps values < 0.1 to 0.
	chk(t, HalveStep(1) == 0.5 && HalveStep(0.5) == 0.25 && HalveStep(0.25) == 0.125 && HalveStep(0.125) == 0 && HalveStep(0) == 0, "HalveStep")

	// Tightening lock/report -> step/on must not loosen.
	base := mk(row("tools/code", "lock", "-", "-", "budget", "report"))
	head := mk(row("tools/code", "step", "1", "-", "budget", "on"))
	r, err = Judge(Input{Head: head, Base: base, HeadVal: m{"tools/code": 100}, BaseVal: m{"tools/code": 100}})
	chk(t, err == nil && len(r.Loosenings) == 0 && r.Verdict == "PASS", err, r)
}

func TestPaidPareto(t *testing.T) {
	stepRow := mk(row(bytes, "step", "1", "-", "budget", "on"))
	paid := map[string]string{bytes: "hw-frame(-1.20ms)"}

	// Paid relaxes step -> lock at <= 0 growth and prints paid=... on the report line.
	r, err := Judge(Input{
		Head: stepRow, Base: stepRow,
		HeadVal: map[string]int64{bytes: 1000}, BaseVal: map[string]int64{bytes: 1000},
		Added: map[string]int64{bytes: 1000}, Paid: paid,
	})
	chk(t, err == nil && r.Verdict == "PASS" && strings.Contains(r.Line(), "paid=hw-frame(-1.20ms)"), err, r.Line())
	want(t, r, bytes, "PASS", 1000)

	// Static growth > 0 with Paid still fails and emits the (trade: Trade #N: ...) hint.
	r, err = Judge(Input{
		Head: stepRow, Base: stepRow,
		HeadVal: map[string]int64{bytes: 1050}, BaseVal: map[string]int64{bytes: 1000},
		Added: map[string]int64{bytes: 1000}, Paid: paid,
	})
	chk(t, err == nil && r.Verdict == "FAIL" && strings.Contains(r.Line(), "(trade: Trade #N: "+bytes+" +50)"), err, r.Line())
	want(t, r, bytes, "FAIL", 1000)
}

func TestImports(t *testing.T) {
	foreign := func(name string, src any) (bad []string) {
		f, err := parser.ParseFile(token.NewFileSet(), name, src, parser.ImportsOnly)
		if err != nil {
			t.Fatal(err)
		}
		for _, i := range f.Imports {
			if p := strings.Trim(i.Path.Value, `"`); strings.Contains(strings.Split(p, "/")[0], ".") || strings.HasPrefix(p, "halo720") {
				bad = append(bad, p)
			}
		}
		return
	}
	chk(t, len(foreign("x.go", "package x\nimport (\n\"fmt\"\n\"golang.org/x/y\"\n\"halo720/tools/h7\"\n)")) == 2, "a foreign import is not seen")
	files, _ := filepath.Glob("*.go")
	for _, f := range files {
		chk(t, strings.HasSuffix(f, "_test.go") || len(foreign(f, nil)) == 0, f, "imports outside the standard library:", foreign(f, nil))
	}
}

func TestBankedShrinkage(t *testing.T) {
	// Base 100000, step 1% budget on: fee 1000, allowed 99000, bank cap two steps = 2000.
	f := mk(row(bytes, "step", "1", "-", "budget", "on"))
	run := func(head, bank int64) Report {
		r, err := Judge(Input{Head: f, Base: f, HeadVal: m{bytes: head},
			BaseVal: m{bytes: 100000, bytes + "/bank": bank}, Added: m{bytes: 100000}})
		if err != nil {
			t.Fatal(err)
		}
		return r
	}
	// (a) Surplus past the fee banks, capped at two steps in total.
	for _, c := range []struct{ head, bank, earn int64 }{
		{97500, 0, 1500}, {95000, 0, 2000}, {95000, 1500, 500}, {95000, 2500, 0}, {99000, 0, 0},
	} {
		x := get(t, run(c.head, c.bank), bytes)
		chk(t, x.Verdict == "PASS" && x.Bank == c.earn, c, x)
	}
	// (b) A non-growing PR short of its fee spends the bank and passes, reporting bank-used.
	r := run(100000, 2000)
	x := get(t, r, bytes)
	chk(t, r.Verdict == "PASS" && x.Bank == -1000 && strings.Contains(r.Line(), "bank-used=1000"), r.Line(), x)
	chk(t, len(r.Rows) == 1, "the bank balance itself was judged as a row", r.Rows)
	chk(t, get(t, run(99500, 2000), bytes).Bank == -500, "partial spend")
	// (c) Growth never spends, even with a full bank; (d) a shortfall past the bank still fails.
	for _, c := range []struct{ head, bank int64 }{{100001, 2000}, {100000, 500}, {100000, 0}} {
		r := run(c.head, c.bank)
		x := get(t, r, bytes)
		chk(t, r.Verdict == "FAIL" && x.Verdict == "FAIL" && x.Bank == 0, c, r.Line(), x)
	}
	// A grant is not bankable surplus, and bank spend stacks on a grant for a non-growing PR.
	grant := func(head, bank, amt int64) Report {
		r, err := Judge(Input{Head: f, Base: f, HeadVal: m{bytes: head}, BaseVal: m{bytes: 100000, bytes + "/bank": bank},
			Added: m{bytes: 100000}, Grants: []byte("t\t9\t" + bytes + "\t" + strconv.FormatInt(amt, 10) + "\n"), Ticket: "9"})
		if err != nil {
			t.Fatal(err)
		}
		return r
	}
	chk(t, get(t, grant(99500, 0, 1000), bytes).Bank == 0, "grant-funded surplus banked")
	chk(t, get(t, grant(100000, 2000, 500), bytes).Bank == -500, "bank did not stack on grant")
	chk(t, get(t, grant(100500, 2000, 2000), bytes).Bank == 0, "growth spent bank under a grant")
	// No fee charged (paid, backoff, untouched, report) means no bank either way.
	paid, _ := Judge(Input{Head: f, Base: f, HeadVal: m{bytes: 95000}, BaseVal: m{bytes: 100000},
		Added: m{bytes: 100000}, Paid: map[string]string{bytes: "hw-frame(-1.00ms)"}})
	chk(t, get(t, paid, bytes).Bank == 0, "paid shrink banked")
	backoff, _ := Judge(Input{Head: f, Base: f, HeadVal: m{bytes: 95000}, BaseVal: m{bytes: 100000},
		Added: m{bytes: 100000}, Approvals: []byte("backoff " + bytes + "\n")})
	chk(t, get(t, backoff, bytes).Bank == 0, "backoff shrink banked")
	untouched, _ := Judge(Input{Head: f, Base: f, HeadVal: m{bytes: 100000}, BaseVal: m{bytes: 100000, bytes + "/bank": 2000}})
	chk(t, get(t, untouched, bytes).Bank == 0, "untouched row banked or spent")
	// A bank balance under a /* row is still state, never a judged row.
	star := mk(row(bytes, "step", "1", "-", "budget", "on"), row(bytes+"/*", "step", "1", "-", "budget", "report"))
	guarded, _ := Judge(Input{Head: star, Base: star, HeadVal: m{bytes: 100000},
		BaseVal: m{bytes: 100000, bytes + "/bank": 2000}, Added: m{bytes: 100000}})
	chk(t, len(guarded.Rows) == 1 && get(t, guarded, bytes).Bank == -1000, guarded.Rows)
	rep := mk(row(bytes, "step", "1", "-", "budget", "report"))
	report, _ := Judge(Input{Head: rep, Base: rep, HeadVal: m{bytes: 95000}, BaseVal: m{bytes: 100000}, Added: m{bytes: 100000}})
	chk(t, get(t, report, bytes).Bank == 0, "report row banked")
}

func TestIssueLedgerAndPerfBank(t *testing.T) {
	// Base 100000, step 1% budget on: fee 1000, bank cap 2000.
	f := mk(row(bytes, "step", "1", "-", "budget", "on"), row("xbe/dev/region", "cap", "10485760", "-", "none", "on"))
	// 1. Slice-mode accumulates delta without charging step fee, while hard caps still enforce.
	s, err := Judge(Input{Head: f, Base: f, HeadVal: m{bytes: 100400, "xbe/dev/region": 10485760},
		BaseVal: m{bytes: 100000, "xbe/dev/region": 10485760}, Added: m{bytes: 400},
		ParentIssue: "477", IssueSlice: true})
	chk(t, err == nil && s.Verdict == "PASS" && get(t, s, bytes).IssueDelta == 400 && get(t, s, bytes).Bank == 0, err, s.Line())
	c, _ := Judge(Input{Head: f, Base: f, HeadVal: m{bytes: 100000, "xbe/dev/region": 10485761},
		BaseVal: m{bytes: 100000, "xbe/dev/region": 10485760}, ParentIssue: "477", IssueSlice: true})
	chk(t, c.Verdict == "FAIL" && get(t, c, "xbe/dev/region").Verdict == "FAIL", "hard cap bypassed in slice mode", c.Line())

	// 2. Settlement-mode banks surplus past 1% fee on issue close.
	st, err := Judge(Input{Head: f, Base: f, HeadVal: m{bytes: 99000, "xbe/dev/region": 10485760},
		BaseVal:     m{bytes: 100000, "xbe/dev/region": 10485760, IssuePrefix + "477/" + bytes: -1500},
		ParentIssue: "477", IssueSettle: true})
	chk(t, err == nil && st.Verdict == "PASS" && get(t, st, bytes).Bank == 1500, err, st.Line(), get(t, st, bytes))

	// 3. Settlement-mode draws from bank when net delta is <= 0 but short of fee.
	dr, _ := Judge(Input{Head: f, Base: f, HeadVal: m{bytes: 100000, "xbe/dev/region": 10485760},
		BaseVal:     m{bytes: 100000, "xbe/dev/region": 10485760, bytes + "/bank": 1500, IssuePrefix + "477/" + bytes: -200},
		ParentIssue: "477", IssueSettle: true})
	chk(t, dr.Verdict == "PASS" && get(t, dr, bytes).Bank == -800, dr.Line(), get(t, dr, bytes))

	// 4. Perf-to-bank credits 1 step (capped at 2 steps total) even when Paid waives the fee.
	pc, _ := Judge(Input{Head: f, Base: f, HeadVal: m{bytes: 100000, "xbe/dev/region": 10485760},
		BaseVal: m{bytes: 100000, "xbe/dev/region": 10485760, bytes + "/bank": 1500},
		Added:   m{bytes: 100000}, Paid: map[string]string{bytes: "hw-cpu(-0.75ms)"}, PerfCredit: map[string]int64{bytes: 1}})
	chk(t, pc.Verdict == "PASS" && get(t, pc, bytes).Bank == 500, pc.Line(), get(t, pc, bytes))

	// 5. Bug issue skips 1% fee, enforces <= 0 growth (savings credit bank, growth draws bank).
	bgS, _ := Judge(Input{Head: f, Base: f, HeadVal: m{bytes: 99500, "xbe/dev/region": 10485760},
		BaseVal: m{bytes: 100000, "xbe/dev/region": 10485760}, Added: m{bytes: 100000}, BugIssue: true})
	chk(t, bgS.Verdict == "PASS" && get(t, bgS, bytes).Bank == 500, bgS.Line(), get(t, bgS, bytes))
	bgG, _ := Judge(Input{Head: f, Base: f, HeadVal: m{bytes: 100400, "xbe/dev/region": 10485760},
		BaseVal: m{bytes: 100000, "xbe/dev/region": 10485760, bytes + "/bank": 500}, Added: m{bytes: 100000}, BugIssue: true})
	chk(t, bgG.Verdict == "PASS" && get(t, bgG, bytes).Bank == -400, bgG.Line(), get(t, bgG, bytes))
	bgF, _ := Judge(Input{Head: f, Base: f, HeadVal: m{bytes: 100600, "xbe/dev/region": 10485760},
		BaseVal: m{bytes: 100000, "xbe/dev/region": 10485760, bytes + "/bank": 500}, Added: m{bytes: 100000}, BugIssue: true})
	chk(t, bgF.Verdict == "FAIL" && get(t, bgF, bytes).Bank == 0, bgF.Line(), get(t, bgF, bytes))

	// 6. No-build closing PR and BugIssue+IssueSettle still settle an active parent ledger.
	nb, _ := Judge(Input{Head: f, Base: f, BaseVal: m{bytes: 100000, IssuePrefix + "477/" + bytes: 200},
		Unchanged: []string{"xbe/"}, ParentIssue: "477", IssueSettle: true})
	chk(t, nb.Verdict == "FAIL", nb.Line())
	nbZero, _ := Judge(Input{Head: f, Base: f, BaseVal: m{bytes: 100000, IssuePrefix + "477/" + bytes: 0},
		Unchanged: []string{"xbe/"}, ParentIssue: "477", IssueSettle: true})
	chk(t, nbZero.Verdict == "FAIL", nbZero.Line())
	bs, _ := Judge(Input{Head: f, Base: f, HeadVal: m{bytes: 100000, "xbe/dev/region": 10485760},
		BaseVal: m{bytes: 100000, "xbe/dev/region": 10485760, IssuePrefix + "477/" + bytes: 200},
		Added:   m{bytes: 100000}, BugIssue: true, ParentIssue: "477", IssueSettle: true})
	chk(t, bs.Verdict == "FAIL", bs.Line())

	// 7. Fail-closed step settle: missing issue/<Parent>/<key> fails even on a closing shrink or PerfCredit,
	// while an untouched sibling step+budget row without a ledger entry passes without charging a step fee.
	fStep2 := mk(row(bytes, "step", "1", "-", "budget", "on"), row("tools/code/xbx", "step", "1", "-", "budget", "on"))
	stMiss, _ := Judge(Input{Head: fStep2, Base: fStep2,
		HeadVal: m{bytes: 98000, "tools/code/xbx": 5000},
		BaseVal: m{bytes: 100000, "tools/code/xbx": 5000},
		Added:   m{bytes: 100000}, PerfCredit: m{bytes: 1}, ParentIssue: "477", IssueSettle: true})
	chk(t, stMiss.Verdict == "FAIL" && get(t, stMiss, bytes).MissingCum && get(t, stMiss, bytes).Bank == 0 &&
		strings.Contains(stMiss.Line(), "missing=issue/477/"+bytes) && get(t, stMiss, "tools/code/xbx").Verdict == "PASS",
		stMiss.Line(), get(t, stMiss, bytes), get(t, stMiss, "tools/code/xbx"))
	stSib, _ := Judge(Input{Head: fStep2, Base: fStep2,
		HeadVal: m{bytes: 99000, "tools/code/xbx": 5000},
		BaseVal: m{bytes: 100000, "tools/code/xbx": 5000, IssuePrefix + "477/" + bytes: -1500},
		Added:   m{bytes: 100000}, ParentIssue: "477", IssueSettle: true})
	chk(t, stSib.Verdict == "PASS" && get(t, stSib, "tools/code/xbx").Verdict == "PASS", stSib.Line(), get(t, stSib, "tools/code/xbx"))
}

func TestLockBudgetBankAndPerfCredit(t *testing.T) {
	f := mk(row("tools/code", "lock", "-", "-", "budget", "on"), row("oxos/kernel/bytes", "lock", "-", "-", "none", "on"))
	// 1. Shrinkage on lock+budget banks up to 2% of anchor; lock+none does not bank.
	s1, err := Judge(Input{Head: f, Base: f, HeadVal: m{"tools/code": 99500, "oxos/kernel/bytes": 990},
		BaseVal: m{"tools/code": 100000, "oxos/kernel/bytes": 1000}, Added: m{"tools/code": 100000, "oxos/kernel/bytes": 1000}})
	chk(t, err == nil && s1.Verdict == "PASS" && get(t, s1, "tools/code").Bank == 500 && get(t, s1, "oxos/kernel/bytes").Bank == 0, err, s1.Line())
	// 2. Growth spends existing tools/code/bank balance; fails when exceeding bank.
	s2, _ := Judge(Input{Head: f, Base: f, HeadVal: m{"tools/code": 100400, "oxos/kernel/bytes": 1000},
		BaseVal: m{"tools/code": 100000, "tools/code/bank": 500, "oxos/kernel/bytes": 1000}, Added: m{"tools/code": 100000}})
	chk(t, s2.Verdict == "PASS" && get(t, s2, "tools/code").Bank == -400 && strings.Contains(s2.Line(), "bank-used=400"), s2.Line())
	s3, _ := Judge(Input{Head: f, Base: f, HeadVal: m{"tools/code": 100600, "oxos/kernel/bytes": 1000},
		BaseVal: m{"tools/code": 100000, "tools/code/bank": 500, "oxos/kernel/bytes": 1000}, Added: m{"tools/code": 100000}})
	chk(t, s3.Verdict == "FAIL" && get(t, s3, "tools/code").Bank == 0, s3.Line())
	// 3. Hardware PerfCredit (>=0.50ms) banks 1% step on untouched tools/code, and offsets same-PR tool growth.
	s4, _ := Judge(Input{Head: f, Base: f, HeadVal: m{"tools/code": 100000, "oxos/kernel/bytes": 1000},
		BaseVal: m{"tools/code": 100000, "oxos/kernel/bytes": 1000}, PerfCredit: m{"tools/code": 1}})
	chk(t, s4.Verdict == "PASS" && get(t, s4, "tools/code").Bank == 1000, s4.Line())
	s5, _ := Judge(Input{Head: f, Base: f, HeadVal: m{"tools/code": 100350, "oxos/kernel/bytes": 1000},
		BaseVal: m{"tools/code": 100000, "oxos/kernel/bytes": 1000}, Added: m{"tools/code": 100000}, PerfCredit: m{"tools/code": 1}})
	chk(t, s5.Verdict == "PASS" && get(t, s5, "tools/code").Bank == 650, s5.Line(), get(t, s5, "tools/code"))
	// 4. Parent: #N slice defers lock+budget enforcement and records IssueDelta; Closes #N settles cumulatively.
	sl, _ := Judge(Input{Head: f, Base: f, HeadVal: m{"tools/code": 100300, "oxos/kernel/bytes": 1000},
		BaseVal: m{"tools/code": 100000, "oxos/kernel/bytes": 1000}, Added: m{"tools/code": 100000}, ParentIssue: "1103", IssueSlice: true})
	chk(t, sl.Verdict == "PASS" && get(t, sl, "tools/code").IssueDelta == 300 && get(t, sl, "tools/code").Bank == 0, sl.Line(), get(t, sl, "tools/code"))
	slShrink, _ := Judge(Input{Head: f, Base: f, HeadVal: m{"tools/code": 99500, "oxos/kernel/bytes": 1000},
		BaseVal: m{"tools/code": 100000, "oxos/kernel/bytes": 1000}, Added: m{"tools/code": 100000}, ParentIssue: "1103", IssueSlice: true})
	chk(t, slShrink.Verdict == "PASS" && get(t, slShrink, "tools/code").IssueDelta == -500 && get(t, slShrink, "tools/code").Bank == 0, slShrink.Line(), get(t, slShrink, "tools/code"))
	stFail, _ := Judge(Input{Head: f, Base: f, HeadVal: m{"tools/code": 100100, "oxos/kernel/bytes": 1000},
		BaseVal: m{"tools/code": 100000, "oxos/kernel/bytes": 1000, IssuePrefix + "1103/tools/code": 300}, Added: m{"tools/code": 100000}, ParentIssue: "1103", IssueSettle: true})
	chk(t, stFail.Verdict == "FAIL", stFail.Line())
	stPass, _ := Judge(Input{Head: f, Base: f, HeadVal: m{"tools/code": 99600, "oxos/kernel/bytes": 1000},
		BaseVal: m{"tools/code": 100000, "oxos/kernel/bytes": 1000, IssuePrefix + "1103/tools/code": 300}, Added: m{"tools/code": 100000}, ParentIssue: "1103", IssueSettle: true})
	chk(t, stPass.Verdict == "PASS" && get(t, stPass, "tools/code").Bank == 100, stPass.Line(), get(t, stPass, "tools/code"))
	// Missing cumulative ledger record on settle must fail closed even on a closing shrink (must not mint bank or drop prior debt).
	stMissing, _ := Judge(Input{Head: f, Base: f, HeadVal: m{"tools/code": 99800, "oxos/kernel/bytes": 1000},
		BaseVal: m{"tools/code": 100000, "oxos/kernel/bytes": 1000}, Added: m{"tools/code": 100000}, ParentIssue: "1103", IssueSettle: true})
	chk(t, stMissing.Verdict == "FAIL" && get(t, stMissing, "tools/code").Bank == 0, stMissing.Line(), get(t, stMissing, "tools/code"))
	// Untouched sibling lock+budget row (e.g., tools/h7/checks) must not fail settle when it has no issue ledger entry.
	f2 := mk(row("tools/code", "lock", "-", "-", "budget", "on"), row("tools/h7/checks", "lock", "-", "-", "budget", "on"))
	stUntouched, _ := Judge(Input{Head: f2, Base: f2, HeadVal: m{"tools/code": 99600, "tools/h7/checks": 27},
		BaseVal: m{"tools/code": 100000, "tools/h7/checks": 27, IssuePrefix + "1103/tools/code": 300},
		Added:   m{"tools/code": 100000}, ParentIssue: "1103", IssueSettle: true})
	chk(t, stUntouched.Verdict == "PASS" && get(t, stUntouched, "tools/h7/checks").Verdict == "PASS", stUntouched.Line())
	// Settling PR touching a new step key untouched by prior slices (while parent ledger exists for another key) charges normal 1% fee (neither MissingCum nor fee waiver).
	f3 := mk(row("xbe/release/bytes", "step", "1", "-", "budget", "on"), row("tools/code/xbx", "step", "1", "-", "budget", "on"))
	stNewKeyFail, _ := Judge(Input{Head: f3, Base: f3, HeadVal: m{"xbe/release/bytes": 98000, "tools/code/xbx": 100000},
		BaseVal: m{"xbe/release/bytes": 100000, "tools/code/xbx": 100000, IssuePrefix + "1103/xbe/release/bytes": 500},
		Added:   m{"xbe/release/bytes": 100000, "tools/code/xbx": 100000}, ParentIssue: "1103", IssueSettle: true})
	chk(t, stNewKeyFail.Verdict == "FAIL" && !get(t, stNewKeyFail, "tools/code/xbx").MissingCum && get(t, stNewKeyFail, "tools/code/xbx").Allowed == 99000, stNewKeyFail.Line())
	stNewKeyPass, _ := Judge(Input{Head: f3, Base: f3, HeadVal: m{"xbe/release/bytes": 98000, "tools/code/xbx": 99000},
		BaseVal: m{"xbe/release/bytes": 100000, "tools/code/xbx": 100000, IssuePrefix + "1103/xbe/release/bytes": 500},
		Added:   m{"xbe/release/bytes": 100000, "tools/code/xbx": 100000}, ParentIssue: "1103", IssueSettle: true})
	chk(t, stNewKeyPass.Verdict == "PASS" && !get(t, stNewKeyPass, "tools/code/xbx").MissingCum, stNewKeyPass.Line())
	bugSlice, _ := Judge(Input{Head: f, Base: f, HeadVal: m{"tools/code": 100100, "oxos/kernel/bytes": 1000},
		BaseVal: m{"tools/code": 100000, "oxos/kernel/bytes": 1000}, Added: m{"tools/code": 100000}, BugIssue: true, ParentIssue: "1103", IssueSlice: true})
	chk(t, bugSlice.Verdict == "FAIL", bugSlice.Line())
}
