package ratchet

import (
	"go/parser"
	"go/token"
	"path/filepath"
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
	rTimed  = row("xbe/bench/t", "lock", "-", "5%", "none", "on")
	rest    = []string{rChecks, rBench, rBytes, rMod, rRegion, rTimed}
)

func mk(rows ...string) []byte { return []byte(hdr + strings.Join(rows, "")) }
func fx() []byte               { return mk(append([]string{rCode}, rest...)...) }

var baseVals = map[string]int64{
	"tools/h7/checks": 32, h7: 22056, "tools/code/re": 80, "tools/h7/bench": 100, bytes: 444800,
	fs: 8118, cu: 44187, "xbe/dev/region": 10485760, "xbe/bench/t": 100,
}

func vals(over map[string]int64) map[string]int64 {
	m := map[string]int64{}
	for k, v := range baseVals {
		m[k] = v
	}
	for k, v := range over {
		m[k] = v
	}
	return m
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
	for _, x := range r.Rows {
		if x.Key == key {
			return x
		}
	}
	t.Fatalf("no row %s", key)
	return Result{}
}

// want checks the verdict of one key and, when allowed >= 0, its allowed value.
func want(t *testing.T, r Report, key, verdict string, allowed int64) {
	t.Helper()
	x := get(t, r, key)
	if x.Verdict != verdict || allowed >= 0 && x.Allowed != allowed {
		t.Errorf("%s: got %s allowed %d, want %s allowed %d", key, x.Verdict, x.Allowed, verdict, allowed)
	}
}

func total(t *testing.T, r Report, verdict string) {
	t.Helper()
	if r.Verdict != verdict {
		t.Errorf("result %s, want %s: %s", r.Verdict, verdict, r.Line())
	}
}

type m = map[string]int64

func TestCase01(t *testing.T) {
	r := judge(t, fx(), m{"tools/h7/checks": 32}, nil, "", "1")
	want(t, r, "tools/h7/checks", "PASS", 32)
	total(t, r, "PASS")
}
func TestCase02(t *testing.T) {
	r := judge(t, fx(), m{"tools/h7/checks": 33}, nil, "", "1")
	want(t, r, "tools/h7/checks", "FAIL", 32)
	total(t, r, "FAIL")
}
func TestCase05(t *testing.T) {
	want(t, judge(t, fx(), m{h7: 22053}, m{h7: 3}, "", "1"), h7, "PASS", -1)
}
func TestCase06(t *testing.T) {
	want(t, judge(t, fx(), m{h7: 22056}, m{h7: 3}, "", "1"), h7, "FAIL", 22053)
}
func TestCase07(t *testing.T) {
	want(t, judge(t, fx(), m{h7: 21835}, m{h7: 500}, "", "1"), h7, "PASS", -1)
}
func TestCase08(t *testing.T) {
	want(t, judge(t, fx(), m{h7: 21836}, m{h7: 500}, "", "1"), h7, "FAIL", 21835)
}
func TestCase10(t *testing.T) {
	want(t, judge(t, fx(), m{"tools/code/re": 80}, m{"tools/code/re": 10}, "", "1"), "tools/code/re", "FAIL", 79)
}
func TestCase11(t *testing.T) {
	f := mk(append([]string{row("tools/code/*", "step", "1", "-", "none", "floor")}, rest...)...)
	want(t, judge(t, f, m{h7: 22056}, m{h7: 500}, "", "1"), h7, "PASS", -1)
	want(t, judge(t, f, m{h7: 22057}, m{h7: 500}, "", "1"), h7, "FAIL", -1)
}
func TestCase12(t *testing.T) {
	f := mk(append([]string{row("tools/code/*", "step", "1", "-", "none", "valve")}, rest...)...)
	r := judge(t, f, m{h7: 22000}, m{h7: 1}, "", "1")
	want(t, r, h7, "VALVE", -1)
	total(t, r, "FAIL")
}
func TestCase13(t *testing.T) {
	f := mk(append([]string{row("tools/code/*", "step", "1", "-", "none", "valve")}, rest...)...)
	r := judge(t, f, nil, m{h7: 0}, "", "1")
	want(t, r, h7, "PASS", -1)
	if !strings.Contains(r.Line(), "valve=1") {
		t.Error(r.Line())
	}
}
func TestCase14(t *testing.T) {
	r := judge(t, fx(), m{"tools/h7/bench": 120}, nil, "", "1")
	want(t, r, "tools/h7/bench", "REPORT", -1)
	if !get(t, r, "tools/h7/bench").Over {
		t.Error("not over")
	}
	total(t, r, "PASS")
	r = judge(t, fx(), m{"tools/h7/bench": 101}, m{"tools/h7/bench": 10}, "", "1")
	if x := get(t, r, "tools/h7/bench"); !x.Over || x.Allowed != 99 || !strings.Contains(r.Line(), "allowed=99 over") {
		t.Errorf("%+v %s", x, r.Line())
	}
}
func TestCase15(t *testing.T) {
	want(t, judge(t, fx(), m{"xbe/dev/region": 10485760}, nil, "", "1"), "xbe/dev/region", "PASS", -1)
	want(t, judge(t, fx(), m{"xbe/dev/region": 10485761}, nil, "", "1"), "xbe/dev/region", "FAIL", -1)
}
func TestCase16(t *testing.T) {
	want(t, judge(t, fx(), m{"xbe/bench/t": 105}, nil, "", "1"), "xbe/bench/t", "PASS", -1)
	want(t, judge(t, fx(), m{"xbe/bench/t": 106}, nil, "", "1"), "xbe/bench/t", "FAIL", -1)
}

const grant857 = "t\t857\t" + fs + "\t2048\n"

var case17 = m{fs: 10000, bytes: 446682}

func TestCase17(t *testing.T) {
	r := judge(t, fx(), case17, nil, grant857, "857")
	want(t, r, fs, "PASS", 10166)
	want(t, r, bytes, "PASS", 446848)
	total(t, r, "PASS")
	if l := judge(t, fx(), m{fs: 11000, bytes: 446682}, nil, grant857, "857").Line(); !strings.Contains(l, " pay=834 grant=2048") || strings.Count(l, "pay=") != 1 {
		t.Error(l)
	}
}
func TestCase18(t *testing.T) {
	want(t, judge(t, fx(), m{cu: 44500}, nil, grant857, "857"), cu, "FAIL", 44187)
	kids := m{h7: 22060, h7 + "/a.go": 5, h7 + "/b.go": 5, h7 + "/c.go": 9, h7 + "/d.go": 1, h7 + "/e.go": 2, h7 + "/f.go": 3, h7 + "/x": 8, h7 + "/x/y.go": 7}
	if l := judge(t, fx(), kids, nil, "", "1").Line(); !strings.HasSuffix(l, " pay=4 "+h7+"/c.go "+h7+"/x/y.go "+h7+"/a.go "+h7+"/b.go "+h7+"/f.go") {
		t.Error(l)
	}
}
func TestCase19(t *testing.T) {
	r := judge(t, fx(), case17, nil, grant857, "900")
	want(t, r, fs, "FAIL", -1)
	want(t, r, bytes, "FAIL", -1)
}
func TestCase20(t *testing.T) {
	for _, k := range []string{bytes, h7} {
		r := judge(t, fx(), nil, nil, "t\t857\t"+k+"\t100\n", "857")
		if len(r.BadGrants) != 1 {
			t.Error(r.BadGrants)
		}
		total(t, r, "PASS")
	}
}
func TestCase22(t *testing.T) {
	k := bytes + "/module/newmod"
	r := judge(t, fx(), m{k: 500}, nil, "", "857")
	want(t, r, k, "FAIL", 0)
	r = judge(t, fx(), m{k: 500}, nil, "t\t857\t"+k+"\t500\n", "857")
	want(t, r, k, "PASS", 500)
	total(t, r, "PASS")
}
func TestCase23(t *testing.T) {
	over := vals(nil)
	delete(over, "tools/h7/checks")
	r, _ := Judge(Input{Head: fx(), Base: fx(), HeadVal: over, BaseVal: vals(nil)})
	want(t, r, "tools/h7/checks", "UNMEASURED", -1)
	total(t, r, "FAIL")
	over = vals(nil)
	delete(over, "tools/h7/bench")
	r, _ = Judge(Input{Head: fx(), Base: fx(), HeadVal: over, BaseVal: vals(nil)})
	want(t, r, "tools/h7/bench", "REPORT", -1)
	total(t, r, "PASS")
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
	if len(r.Loosenings) != 1 || r.Loosenings[0].Token != floorToken() || r.Loosenings[0].Approved {
		t.Errorf("%+v", r.Loosenings)
	}
	if !strings.Contains(r.Line(), "loosen tools/code/* needs: valve tools/code/* "+floorToken()) {
		t.Error(r.Line())
	}
}
func TestCase25(t *testing.T) {
	r := loose(t, floorHead(), "2026-12-14\t10:00\tVALVE tools/code/* "+floorToken()+"\n")
	total(t, r, "PASS")
	if get(t, r, h7).State != "floor" {
		t.Error("not judged as floor")
	}
}
func TestCase26(t *testing.T) {
	appr := "d\tt\tvalve tools/code/* " + floorToken() + "\n" // recorded for #903: valid there, not under #904
	r, _ := Judge(Input{Head: floorHead(), Base: fx(), HeadVal: vals(nil), BaseVal: vals(nil), Approvals: []byte(appr), Ticket: "904"})
	total(t, r, "FAIL")
	total(t, loose(t, floorHead(), appr), "PASS")
}
func TestCase27(t *testing.T) {
	r := loose(t, mk(append([]string{rCode}, rest[1:]...)...), "")
	total(t, r, "FAIL")
	if len(r.Loosenings) != 1 || r.Loosenings[0].Key != "tools/h7/checks" {
		t.Errorf("%+v", r.Loosenings)
	}
}
func TestCase28(t *testing.T) {
	b, _ := Judge(Input{Head: mk(row("tools/code/*", "step", "1", "-", "none", "valve")), Base: nil,
		HeadVal: m{}, BaseVal: m{}})
	if b.Verdict != "PASS" {
		t.Error("new file must not loosen")
	}
	r, err := Judge(Input{Head: mk(rCode), Base: mk(row("tools/code/*", "step", "1", "-", "none", "valve")),
		HeadVal: m{}, BaseVal: m{}})
	if err != nil || r.Verdict != "FAIL" || len(r.Loosenings) != 1 {
		t.Errorf("%v %+v", err, r)
	}
}
func TestCase29(t *testing.T) {
	head := mk(rCode, rChecks, row("tools/h7/bench", "step", "5", "4%", "none", "on"), rBytes, rMod,
		row("xbe/dev/region", "cap", "1048576", "-", "none", "on"),
		row("xbe/bench/t", "lock", "-", "5%", "none", "valve"), row("new/row", "lock", "-", "-", "none", "on"))
	head = []byte(strings.Replace(string(head), "tools/h7/checks\tm\tlock\t-\t-\tnone\ton\t-", "tools/h7/checks\tm\tlock\t-\t-\tnone\ton\tnote", 1))
	r := loose(t, head, "")
	if len(r.Loosenings) != 0 {
		t.Errorf("%+v", r.Loosenings)
	}
}
func TestCase30(t *testing.T) {
	head := mk(rCode, rChecks, row("tools/h7/bench", "step", "3", "2%", "none", "report"), rBytes, rMod,
		row("xbe/dev/region", "cap", "20000000", "-", "none", "on"), row("xbe/bench/t", "lock", "-", "10%", "none", "on"))
	r := loose(t, head, "")
	if len(r.Loosenings) != 3 {
		t.Errorf("%+v", r.Loosenings)
	}
}
func TestCase31(t *testing.T) {
	for _, c := range []struct{ file, line string }{
		{hdr + rChecks + rChecks, "line 3"},
		{hdr + row("a", "bogus", "-", "-", "none", "on"), "line 2"},
		{hdr + row("a", "cap", "-", "-", "none", "on"), "line 2"},
		{"key\tx\n", "line 1"},
		{hdr + row("a", "lock", "-", "-", "none", "on floor"), "line 2"},
		{hdr + row("a", "lock", "-", "5%", "none", "on"), "line 2"},
		{hdr + row("xbe/bench/a", "step", "5", "5%", "none", "on"), "line 2"},
		{hdr + row("xbe/bench/a", "step", "5", "3", "none", "on"), "line 2"},
	} {
		if _, err := ParseTargets([]byte(c.file)); err == nil || !strings.Contains(err.Error(), c.line) {
			t.Errorf("%q: %v", c.file, err)
		}
	}
	if _, err := Judge(Input{Head: []byte("key\tx\n")}); err == nil {
		t.Error("Judge must report the error")
	}
}
func TestCase32(t *testing.T) {
	g := "t\t857\t" + fs + "\t100\nt\t857\t" + fs + "\t900\n"
	x := get(t, judge(t, fx(), nil, nil, g, "857"), fs)
	if x.Grant != 900 || x.Allowed != 8118+900 {
		t.Errorf("%+v", x)
	}
}
func TestCase33(t *testing.T) {
	got := judge(t, fx(), case17, nil, grant857, "857").Line()
	const exp = "ratchet PASS rows=7 on=6 report=1 floor=0 valve=0 | xbe/release/bytes 444800>446682 PASS grant=2048" +
		" | xbe/release/bytes/module/filesystem 8118>10000 PASS grant=2048"
	if got != exp {
		t.Errorf("got %q", got)
	}
	log := judge(t, fx(), case17, nil, grant857, "857").LogLines("T", "H", "857")
	if len(log) != 9 || log[6] != "T\tH\t857\txbe/release/bytes\t444800\t446682\t446848\tPASS" {
		t.Errorf("%q", log)
	}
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
		if n := CodeLines(c.name, c.text); n != c.n {
			t.Errorf("%s: %d, want %d", c.name, n, c.n)
		}
	}
	if n, err := Matches("Foo foo bar", []string{"foo", "BAR"}); n != 3 || err != nil {
		t.Errorf("%d %v", n, err)
	}
	if _, err := Matches("x", []string{"("}); err == nil {
		t.Error("bad regex")
	}
}
func TestCase36(t *testing.T) {
	exact := func(rule, p, st string) []byte {
		return mk(rCode, row(h7, rule, p, "-", "none", st))
	}
	r, err := Judge(Input{Head: exact("lock", "-", "report"), Base: mk(rCode), HeadVal: m{h7: 1}, BaseVal: m{h7: 1}})
	if err != nil || r.Verdict != "FAIL" || len(r.Loosenings) != 1 || r.Loosenings[0].Key != h7 {
		t.Errorf("%v %+v", err, r)
	}
	r, err = Judge(Input{Head: exact("step", "1", "on"), Base: mk(rCode), HeadVal: m{h7: 1}, BaseVal: m{h7: 1}})
	if err != nil || len(r.Loosenings) != 0 {
		t.Errorf("%v %+v", err, r.Loosenings)
	}
}
func TestCase37(t *testing.T) {
	f := mk(strings.Replace(rBytes, "budget", "none", 1), rMod)
	r := judge(t, f, case17, nil, grant857, "857")
	want(t, r, bytes, "FAIL", 444800)
	want(t, r, fs, "PASS", 10166)
}
func TestCase38(t *testing.T) {
	r, err := Judge(Input{Head: mk(rBytes), Unchanged: []string{"xbe/"}})
	if err != nil || r.Verdict != "PASS" || len(r.Rows) != 0 {
		t.Errorf("%v %+v", err, r)
	}
	if r, _ = Judge(Input{Head: mk(rBytes), Unchanged: []string{"tools/"}}); r.Verdict != "FAIL" {
		t.Errorf("an unmeasured on row outside the unchanged prefixes passed: %+v", r)
	}
}
func TestCase39(t *testing.T) {
	none := strings.Replace(rBytes, "budget", "none", 1)
	lz := func(base, head string) []Loosening {
		r, _ := Judge(Input{Head: mk(head), Base: mk(base), Unchanged: []string{"xbe/"}})
		return r.Loosenings
	}
	a, b := lz(none, rBytes), lz(none, strings.TrimSuffix(rBytes, "-\n")+"b\n")
	if len(lz(rBytes, none)) != 0 || len(a) != 1 || len(b) != 1 || a[0].Token == b[0].Token {
		t.Error("budget>none must not loosen, none>budget must, and the token must cover the note", a, b)
	}
}
func TestCase35(t *testing.T) {
	if a := Token("old", "new"); len(a) != 8 || Token("old", "") == a {
		t.Error(a)
	}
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
	if r := run(capRow("none"), g); len(r.BadGrants) != 1 || r.Verdict != "FAIL" {
		t.Error(r.Line())
	}
	if r, _ := Judge(Input{Head: capRow("budget"), Base: capRow("none")}); len(r.Loosenings) != 1 {
		t.Error("none>budget must loosen")
	}
}
func TestCase41(t *testing.T) {
	run := func(n int64, appr string) Report {
		r, _ := Judge(Input{Head: floorHead(), Base: floorHead(), HeadVal: vals(m{h7: 22056}), BaseVal: vals(m{Touches: n}),
			Added: m{h7: 500}, Approvals: []byte(appr), Ticket: "903"})
		return r
	}
	want(t, run(19, ""), h7, "PASS", 22056)
	r := run(20, "")
	want(t, r, h7, "FAIL", 21835)
	if len(r.Expired) != 1 || !strings.Contains(r.Line(), "keep it with: "+r.Expired[0]) {
		t.Fatal(r.Line())
	}
	want(t, run(20, r.Expired[0]), h7, "PASS", 22056)
	want(t, run(40, r.Expired[0]), h7, "FAIL", 21835)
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
	if len(foreign("x.go", "package x\nimport (\n\"fmt\"\n\"golang.org/x/y\"\n\"halo720/tools/h7\"\n)")) != 2 {
		t.Fatal("a foreign import is not seen")
	}
	files, _ := filepath.Glob("*.go")
	for _, f := range files {
		if !strings.HasSuffix(f, "_test.go") && len(foreign(f, nil)) > 0 {
			t.Errorf("%s imports outside the standard library: %v", f, foreign(f, nil))
		}
	}
}
