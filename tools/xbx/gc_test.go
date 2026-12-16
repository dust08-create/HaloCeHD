package main

import (
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// No test may clean the real project folders: the automatic hooks are off for the whole package.
func TestMain(m *testing.M) {
	os.Setenv("XBX_GC", "off")
	// #823: the verify window of toggle is a timeout the fake console either meets in 120 ms or never meets
	timingsOverride = map[string]string{"toggle_verify_ms": "500"}
	installProofGap = 60 * time.Millisecond
	framesPoll = 30 * time.Millisecond
	stuckEvery = 200 * time.Millisecond
	timingsOverride["deploy_hello_ms"] = "50"
	timingsOverride["menu_after_press_ms"] = "40" // the fake console moves on at once
	timingsOverride["ensure_menu_ms"] = "100"
	timingsOverride["menu_gap_frames"] = "10" // the fake console's carousel never slides
	os.Exit(m.Run())
}

var gcNow = time.Date(2026, 12, 8, 12, 0, 0, 0, time.UTC)

func gcWrite(t *testing.T, p string, size int, age time.Duration) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(p), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(p, make([]byte, size), 0o644); err != nil {
		t.Fatal(err)
	}
	mt := gcNow.Add(-age)
	if err := os.Chtimes(p, mt, mt); err != nil {
		t.Fatal(err)
	}
}

func gcRun(t *testing.T, root string, rule gcRule, dry bool, prot map[string]bool) GCResult {
	t.Helper()
	return gcRunRule(rule, []string{root}, gcNow, prot, dry)
}

func names(root string) string {
	var n []string
	es, _ := os.ReadDir(root)
	for _, e := range es {
		n = append(n, e.Name())
	}
	return strings.Join(n, ",")
}

const day = 24 * time.Hour

func TestGCByAgeKeepsNewestN(t *testing.T) {
	t.Parallel()
	root := t.TempDir()
	d := filepath.Join(root, "shots")
	gcWrite(t, filepath.Join(d, "old1.png"), 10, 10*day)
	gcWrite(t, filepath.Join(d, "old2.png"), 10, 9*day)
	gcWrite(t, filepath.Join(d, "new.png"), 10, time.Hour)
	gcWrite(t, filepath.Join(d, "note.txt"), 10, 30*day) // not matched by the pattern
	r := gcRule{Kind: "shots", Mode: "files", Pattern: "*.png", Dir: d, Age: 3 * day, Keep: 1}
	res := gcRun(t, root, r, false, nil)
	if got := names(d); got != "new.png,note.txt" || res.UnitsFreed != 2 || res.BytesFreed != 20 {
		t.Fatalf("age: left %q, %+v", got, res)
	}
	// keep-newest-N beats age: everything is old, the newest 2 stay
	gcWrite(t, filepath.Join(d, "a.png"), 1, 20*day)
	gcWrite(t, filepath.Join(d, "b.png"), 1, 21*day)
	gcWrite(t, filepath.Join(d, "c.png"), 1, 22*day)
	r.Keep = 2
	gcRun(t, root, r, false, nil)
	if got := names(d); got != "new.png,a.png,note.txt" && got != "a.png,new.png,note.txt" {
		t.Fatalf("keep 2: left %q", got)
	}
}

func TestGCBySizeDeletesOldestFirst(t *testing.T) {
	t.Parallel()
	root := t.TempDir()
	d := filepath.Join(root, "shots")
	for i, age := range []time.Duration{5 * time.Hour, 4 * time.Hour, 3 * time.Hour, 2 * time.Hour, time.Hour} {
		gcWrite(t, filepath.Join(d, string(rune('a'+i))+".png"), 100, age)
	}
	r := gcRule{Kind: "shots", Mode: "files", Pattern: "*.png", Dir: d, Max: 250}
	res := gcRun(t, root, r, false, nil)
	if got := names(d); got != "d.png,e.png" || res.BytesAfter != 200 || res.BytesBefore != 500 {
		t.Fatalf("size: left %q %+v", got, res)
	}
	// Max 0 is no cap
	r.Max = 0
	if res := gcRun(t, root, r, false, nil); res.UnitsFreed != 0 {
		t.Fatalf("no cap deleted: %+v", res)
	}
}

func TestGCDryRunDeletesNothing(t *testing.T) {
	t.Parallel()
	root := t.TempDir()
	d := filepath.Join(root, "shots")
	gcWrite(t, filepath.Join(d, "a.png"), 10, 30*day)
	gcWrite(t, filepath.Join(d, "b.png"), 10, 31*day)
	r := gcRule{Kind: "shots", Mode: "files", Pattern: "*.png", Dir: d, Age: day}
	res := gcRun(t, root, r, true, nil)
	if res.UnitsFreed != 2 || len(res.Names) != 2 || names(d) != "a.png,b.png" {
		t.Fatalf("dry run: %+v left %q", res, names(d))
	}
}

func TestGCDirsAndCrossDirSize(t *testing.T) {
	t.Parallel()
	root := t.TempDir()
	d := filepath.Join(root, "telem")
	gcWrite(t, filepath.Join(d, "a_1", "x.bin"), 100, 20*day)
	gcWrite(t, filepath.Join(d, "a_1", "sub", "y.bin"), 100, 20*day)
	gcWrite(t, filepath.Join(d, "b_2", "x.bin"), 100, time.Hour)
	r := gcRule{Kind: "telem", Mode: "dirs", Pattern: "*", Dir: d, Age: 14 * day}
	res := gcRun(t, root, r, false, nil)
	if names(d) != "b_2" || res.BytesFreed != 200 {
		t.Fatalf("dirs: left %q %+v", names(d), res)
	}
}

func TestGCNeverTouchesKeepOrProtectedNames(t *testing.T) {
	t.Parallel()
	root := t.TempDir()
	for _, p := range []string{
		filepath.Join(root, "agent", "keep", "ev.png"),
		filepath.Join(root, "agent", "scenes.local.tsv"),
		filepath.Join(root, ".claude", "pm", "owner-log.tsv"),
		filepath.Join(root, "x", ".git", "HEAD"),
	} {
		if gcSafe([]string{root}, root, p) {
			t.Errorf("%s is deletable", p)
		}
	}
	// a keep/ folder inside a cleaned folder is skipped, its files stay
	d := filepath.Join(root, "shots")
	gcWrite(t, filepath.Join(d, "keep", "ev.png"), 10, 90*day)
	gcWrite(t, filepath.Join(d, "old.png"), 10, 90*day)
	r := gcRule{Kind: "shots", Mode: "files", Pattern: "*.png", Dir: d, Age: day}
	gcRun(t, root, r, false, nil)
	if !exists(filepath.Join(d, "keep", "ev.png")) || exists(filepath.Join(d, "old.png")) {
		t.Fatal("keep/ not respected")
	}
	// a folder outside the allowed roots is never cleaned
	other := t.TempDir()
	gcWrite(t, filepath.Join(other, "z.png"), 10, 90*day)
	res := gcRun(t, root, gcRule{Kind: "shots", Mode: "files", Pattern: "*.png", Dir: other, Age: day}, false, nil)
	if !exists(filepath.Join(other, "z.png")) || res.UnitsFreed != 0 {
		t.Fatalf("deleted outside the roots: %+v", res)
	}
}

func TestKeepCommandPinsAgainstGC(t *testing.T) {
	root := t.TempDir()
	os.MkdirAll(filepath.Join(root, "agent"), 0o755)
	t.Setenv("XBX_ROOT", root)
	t.Setenv("XBX_AGENT", filepath.Join(root, "agent"))
	d := filepath.Join(root, "HaloCeHD", "screenshots")
	p := filepath.Join(d, "evidence.png")
	gcWrite(t, p, 10, 90*day)
	gcWrite(t, filepath.Join(d, "junk.png"), 10, 90*day)
	var out, errb strings.Builder
	if code := realMain([]string{"keep", p}, &out, &errb); code != ExitRefused || !strings.Contains(errb.String(), "no-note") {
		t.Fatalf("keep without a note: %d %q", code, errb.String())
	}
	out.Reset()
	if code := realMain([]string{"--ticket", "651", "keep", p, "--note", "water visible"}, &out, &errb); code != ExitOK {
		t.Fatalf("keep: %d %q %q", code, out.String(), errb.String())
	}
	if exists(p) {
		t.Fatal("the file was not moved")
	}
	tsv, _ := os.ReadFile(filepath.Join(root, "agent", "keep", "keep.tsv"))
	if !strings.Contains(string(tsv), "water visible") || !strings.Contains(string(tsv), "\t651\t") {
		t.Fatalf("keep.tsv: %q", tsv)
	}
	r := gcRule{Kind: "shots", Mode: "files", Pattern: "*.png", Dir: d, Age: day}
	gcRunRule(r, gcRoots(), gcNow, nil, false)
	kept, _ := filepath.Glob(filepath.Join(root, "agent", "keep", "*evidence.png"))
	if len(kept) != 1 {
		t.Fatal("the kept file is gone")
	}
	// outside the project is refused
	if code := realMain([]string{"keep", filepath.Join(t.TempDir(), "x"), "--note", "n"}, &out, &errb); code != ExitRefused {
		t.Fatalf("outside: %d", code)
	}
}

func TestGCRotatesTheLog(t *testing.T) {
	t.Parallel()
	root := t.TempDir()
	d := filepath.Join(root, "agent")
	gcWrite(t, filepath.Join(d, "xbx.log.tsv"), 300, 0)
	gcWrite(t, filepath.Join(d, "xbx.log.tsv.1"), 11, 0)
	gcWrite(t, filepath.Join(d, "xbx.log.tsv.2"), 22, 0)
	r := gcRule{Kind: "log", Mode: "rotate", Pattern: "xbx.log.tsv", Dir: d, Max: 200, Keep: 2}
	if res := gcRun(t, root, r, true, nil); res.UnitsFreed != 0 || fsize(filepath.Join(d, "xbx.log.tsv")) != 300 {
		t.Fatalf("dry run rotated: %+v", res)
	}
	gcRun(t, root, r, false, nil)
	if fsize(filepath.Join(d, "xbx.log.tsv")) != -1 || fsize(filepath.Join(d, "xbx.log.tsv.1")) != 300 || fsize(filepath.Join(d, "xbx.log.tsv.2")) != 11 || exists(filepath.Join(d, "xbx.log.tsv.3")) {
		t.Fatalf("rotation: %q", names(d))
	}
	// under the cap: untouched
	gcWrite(t, filepath.Join(d, "xbx.log.tsv"), 50, 0)
	gcRun(t, root, r, false, nil)
	if fsize(filepath.Join(d, "xbx.log.tsv")) != 50 {
		t.Fatal("a small log was rotated")
	}
}

func fsize(p string) int64 {
	if fi, err := os.Stat(p); err == nil {
		return fi.Size()
	}
	return -1
}

func TestGCBuildsKeepProvenAndNewestPerFlavour(t *testing.T) {
	t.Parallel()
	root := t.TempDir()
	d := filepath.Join(root, "builds")
	mk := func(tag string, age time.Duration) {
		for _, ext := range []string{".xbe", ".nm", ".map", ".json"} {
			gcWrite(t, filepath.Join(d, tag+ext), 5, age)
		}
	}
	mk("t630pta1", 10*time.Hour) // oldest pta, proven: stays
	mk("t630pta2", 9*time.Hour)  // deleted
	mk("t630pta3", 3*time.Hour)
	mk("t630pta4", 2*time.Hour)
	mk("t630mpta1", 8*time.Hour)                                   // another flavour: its own count
	gcWrite(t, filepath.Join(d, "g210c.build_all.txt"), 5, 90*day) // not a build tag: untouched
	r := gcRule{Kind: "builds", Mode: "tags", Pattern: "*", Dir: d, Keep: 2}
	res := gcRun(t, root, r, false, map[string]bool{"t630pta1": true})
	if res.UnitsFreed != 1 || exists(filepath.Join(d, "t630pta2.xbe")) || exists(filepath.Join(d, "t630pta2.nm")) {
		t.Fatalf("builds: %+v left %q", res, names(d))
	}
	for _, keep := range []string{"t630pta1.nm", "t630pta3.map", "t630pta4.xbe", "t630mpta1.xbe", "g210c.build_all.txt"} {
		if !exists(filepath.Join(d, keep)) {
			t.Errorf("%s was deleted", keep)
		}
	}
	// the sidecars go with the image, never alone
	if got := flavour("t630xpta3"); got != "xpta" {
		t.Fatalf("flavour %q", got)
	}
}

func TestGCSymsDirsAndStale(t *testing.T) {
	t.Parallel()
	root := t.TempDir()
	syms := filepath.Join(root, "agent", "syms")
	builds := filepath.Join(root, "builds")
	for tag, age := range map[string]time.Duration{"t1pta1": 200 * day, "t1pta2": 100 * day, "t1pta3": 10 * day, "t1pta4": 100 * day, "t1pta5": 100 * day, "t1pta6": 100 * day} {
		gcWrite(t, filepath.Join(syms, tag, tag+".nm"), 5, age)
	}
	gcWrite(t, filepath.Join(builds, "t1pta6.xbe"), 5, 0) // its build still exists
	r := gcRule{Kind: "syms", Mode: "tagdirs", Pattern: "*", Dir: syms, Age: 90 * day, BuildsDir: builds,
		Deployed: map[string]bool{"t1pta1": true, "t1pta6": true}, Fresh: map[string]bool{"t1pta4": true}}
	gcRun(t, root, r, false, map[string]bool{"t1pta5": true})
	// pta1: deployed and its build is gone (the only copy): stays. pta2: old, never deployed: goes.
	// pta3: young. pta4: copied this run. pta5: on the console. pta6: deployed but the build exists: old, goes.
	if names(syms) != "t1pta1,t1pta3,t1pta4,t1pta5" {
		t.Fatalf("syms: %q", names(syms))
	}
	// the size cap deletes oldest first among the unlocked
	r.Max, r.Age = 5, 0
	gcRun(t, root, r, false, map[string]bool{"t1pta5": true})
	if names(syms) != "t1pta1,t1pta4,t1pta5" {
		t.Fatalf("size cap: %q", names(syms))
	}
	// stale: builds/ has newer, different bytes under the same tag
	gcWrite(t, filepath.Join(builds, "t1pta4.nm"), 0, 0)
	os.WriteFile(filepath.Join(builds, "t1pta4.nm"), []byte("different"), 0o644)
	os.Chtimes(filepath.Join(builds, "t1pta4.nm"), gcNow, gcNow)
	if got := staleSyms(builds, syms); len(got) != 1 || got[0] != "t1pta4" {
		t.Fatalf("stale: %v", got)
	}
	// same bytes, newer mtime: not stale
	os.WriteFile(filepath.Join(builds, "t1pta4.nm"), make([]byte, 5), 0o644)
	os.Chtimes(filepath.Join(builds, "t1pta4.nm"), gcNow, gcNow)
	if got := staleSyms(builds, syms); len(got) != 0 {
		t.Fatalf("same bytes reported stale: %v", got)
	}
}

func TestGCTableParses(t *testing.T) {
	t.Parallel()
	p := filepath.Join("data", "gc.tsv")
	rows, err := readTSVFile(p)
	if err != nil || len(rows) < 7 {
		t.Fatalf("%v %d", err, len(rows))
	}
	kinds := map[string]bool{}
	for _, r := range rows {
		g, err := parseGCRow(r)
		if err != nil {
			t.Fatal(err)
		}
		kinds[g.Kind] = true
	}
	for _, k := range []string{"shots", "telem", "crash", "ram", "log", "builds", "syms"} {
		if !kinds[k] {
			t.Errorf("no rule for %s", k)
		}
	}
}

// A 100-shot run stays under the cap: with the hook on, the folder is cleaned as the shots are written.
func TestHundredShotsStayUnderCap(t *testing.T) {
	t.Parallel()
	root := t.TempDir()
	d := filepath.Join(root, "shots")
	r := gcRule{Kind: "shots", Mode: "files", Pattern: "*.png", Dir: d, Max: 3000, Keep: 2}
	for i := 0; i < 100; i++ {
		gcWrite(t, filepath.Join(d, "s"+string(rune('A'+i/26))+string(rune('a'+i%26))+".png"), 100, time.Duration(100-i)*time.Minute)
		gcRun(t, root, r, false, nil)
		es, _ := os.ReadDir(d)
		var tot int64
		for _, e := range es {
			fi, _ := e.Info()
			tot += fi.Size()
		}
		if tot > 3000 {
			t.Fatalf("after shot %d the folder is %d bytes", i, tot)
		}
	}
}

func TestGlobAnyMatchesAlternatives(t *testing.T) {
	t.Parallel()
	if !globAny("*.png|*.bmp", "a.bmp") || !globAny("*.png|*.bmp", "a.png") || globAny("*.png|*.bmp", "a.txt") {
		t.Fatal("globAny")
	}
}

// keepEnv is a project folder with the default output folders.
func keepEnv(t *testing.T) (root, shots string) {
	t.Helper()
	root = t.TempDir()
	os.MkdirAll(filepath.Join(root, "agent"), 0o755)
	t.Setenv("XBX_ROOT", root)
	t.Setenv("XBX_AGENT", filepath.Join(root, "agent"))
	shots = filepath.Join(root, "HaloCeHD", "screenshots")
	os.MkdirAll(shots, 0o755)
	return
}

func runKeep(path string) (int, string) {
	var out, errb strings.Builder
	code := realMain([]string{"keep", path, "--note", "n"}, &out, &errb)
	return code, errb.String()
}

func TestKeepRefusesWhatIsNotAnOutput(t *testing.T) {
	root, shots := keepEnv(t)
	src := filepath.Join(root, "HaloCeHD", "src", "main.c")
	gcWrite(t, src, 5, 0)
	gcWrite(t, filepath.Join(root, "HaloCeHD", ".git", "HEAD"), 5, 0)
	gcWrite(t, filepath.Join(shots, ".git", "x.png"), 5, 0)
	for _, p := range []string{root, filepath.Join(root, "HaloCeHD"), shots, src, filepath.Join(root, "HaloCeHD", ".git", "HEAD"), filepath.Join(shots, ".git", "x.png"), filepath.Join(root, "agent")} {
		if code, msg := runKeep(p); code != ExitRefused || !strings.Contains(msg, "refused") {
			t.Errorf("keep %s: code %d %q", p, code, msg)
		}
		if !exists(p) {
			t.Errorf("%s was moved", p)
		}
	}
}

func TestKeepRefusesATrackedFile(t *testing.T) {
	if _, err := exec.LookPath("git"); err != nil {
		t.Skip("no git")
	}
	root, shots := keepEnv(t)
	p := filepath.Join(shots, "tracked.png")
	gcWrite(t, p, 5, 0)
	for _, args := range [][]string{{"init", "-q"}, {"add", "-f", "tracked.png"}} {
		cmd := exec.Command("git", append([]string{"-C", shots}, args...)...)
		if out, err := cmd.CombinedOutput(); err != nil {
			t.Skipf("git %v: %v %s", args, err, out)
		}
	}
	if code, msg := runKeep(p); code != ExitRefused || !strings.Contains(msg, "tracked") || !exists(p) {
		t.Fatalf("tracked: %d %q", code, msg)
	}
	_ = root
}

func TestKeepNeverOverwritesAndNeedsTheTsv(t *testing.T) {
	root, shots := keepEnv(t)
	for i := 0; i < 3; i++ { // the same name three times: three kept files
		p := filepath.Join(shots, "same.png")
		gcWrite(t, p, i+1, 0)
		if code, msg := runKeep(p); code != ExitOK {
			t.Fatalf("keep %d: %d %q", i, code, msg)
		}
	}
	kept, _ := filepath.Glob(filepath.Join(root, "agent", "keep", "*same.png*"))
	if len(kept) != 3 {
		t.Fatalf("kept %v", kept)
	}
	// a tsv that cannot be opened: refuse to move
	os.Remove(filepath.Join(root, "agent", "keep", "keep.tsv"))
	os.Mkdir(filepath.Join(root, "agent", "keep", "keep.tsv"), 0o755)
	p := filepath.Join(shots, "stay.png")
	gcWrite(t, p, 5, 0)
	if code, _ := runKeep(p); code != ExitFailed || !exists(p) {
		t.Fatalf("a failed tsv must leave the file: %d", code)
	}
}

func TestGCRotateRenameFailureChangesNothing(t *testing.T) {
	root := t.TempDir()
	d := filepath.Join(root, "agent")
	gcWrite(t, filepath.Join(d, "xbx.log.tsv"), 300, 0)
	gcWrite(t, filepath.Join(d, "xbx.log.tsv.1"), 11, 0)
	gcWrite(t, filepath.Join(d, "xbx.log.tsv.2"), 22, 0)
	gcRename = func(a, b string) error {
		if strings.HasSuffix(a, "xbx.log.tsv") {
			return errors.New("in use")
		}
		return os.Rename(a, b)
	}
	defer func() { gcRename = os.Rename }()
	r := gcRule{Kind: "log", Mode: "rotate", Pattern: "xbx.log.tsv", Dir: d, Max: 200, Keep: 2}
	res := gcRun(t, root, r, false, nil)
	if res.Failed != 1 || fsize(filepath.Join(d, "xbx.log.tsv")) != 300 || fsize(filepath.Join(d, "xbx.log.tsv.1")) != 11 || fsize(filepath.Join(d, "xbx.log.tsv.2")) != 22 {
		t.Fatalf("a failed first rename must change nothing: %+v %q", res, names(d))
	}
}

func TestGCConsoleTagsAndSymsGuardTheBuilds(t *testing.T) {
	root := t.TempDir()
	t.Setenv("XBX_ROOT", root)
	t.Setenv("XBX_AGENT", filepath.Join(root, "agent"))
	os.MkdirAll(filepath.Join(root, "agent"), 0o755)
	noteConsoleTag("good", "metaone", "t1pta1")
	noteConsoleTag("test", "t1pta9", "t1pta9")
	p := gcProtectedTags()
	if !p["metaone"] || !p["t1pta1"] || !p["t1pta9"] {
		t.Fatalf("protected: %v", p)
	}
	d := filepath.Join(root, "builds")
	for _, tag := range []string{"t1pta1", "t1pta2", "t1pta3", "t1pta4"} {
		for _, ext := range []string{".xbe", ".nm"} {
			gcWrite(t, filepath.Join(d, tag+ext), 5, time.Duration(10-int(tag[len(tag)-1]-'0'))*time.Hour)
		}
	}
	syms := filepath.Join(root, "agent", "syms")
	r := gcRule{Kind: "builds", Mode: "tags", Pattern: "*", Dir: d, Keep: 1, SymsDir: syms, Deployed: map[string]bool{"t1pta2": true}}
	// keep 1 per flavour: pta4 (newest) stays, pta1 is on the console; pta2 (was deployed) and pta3 (never) go
	if res := gcRunRule(r, gcRoots(), gcNow, p, true); res.UnitsFreed != 2 || exists(filepath.Join(syms, "t1pta2")) || !exists(filepath.Join(d, "t1pta2.xbe")) {
		t.Fatalf("dry run copied or deleted: %+v", res)
	}
	res := gcRunRule(r, gcRoots(), gcNow, p, false)
	if exists(filepath.Join(d, "t1pta2.xbe")) || exists(filepath.Join(d, "t1pta3.xbe")) || !exists(filepath.Join(d, "t1pta1.xbe")) || !exists(filepath.Join(d, "t1pta4.xbe")) || res.UnitsFreed != 2 {
		t.Fatalf("builds: %+v %q", res, names(d))
	}
	// the deployed build's symbols were copied first, with the build's age; the never-deployed one has none
	if !exists(filepath.Join(syms, "t1pta2", "t1pta2.nm")) || exists(filepath.Join(syms, "t1pta3")) {
		t.Fatalf("syms: %q", names(syms))
	}
	if fi, _ := os.Stat(filepath.Join(syms, "t1pta2", "t1pta2.nm")); fi == nil || !fi.ModTime().Before(gcNow) {
		t.Fatal("the copy lost the build's age")
	}
}

func TestGCSkipsFoldersHoldingKeepAndMatchesCaseless(t *testing.T) {
	t.Parallel()
	root := t.TempDir()
	if gcSafe([]string{root}, root, filepath.Join(root, "Keep", "a.png")) || gcSafe([]string{root}, root, filepath.Join(root, ".GIT", "a")) {
		t.Fatal("case-folded parts")
	}
	d := filepath.Join(root, "telem")
	gcWrite(t, filepath.Join(d, "a_1", "x.bin"), 5, 90*day)
	gcWrite(t, filepath.Join(d, "a_1", "KEEP", "y.bin"), 5, 90*day)
	gcWrite(t, filepath.Join(d, "b_1", "x.bin"), 5, 90*day)
	r := gcRule{Kind: "telem", Mode: "dirs", Pattern: "*", Dir: d, Age: day}
	gcRun(t, root, r, false, nil)
	if names(d) != "a_1" {
		t.Fatalf("left %q", names(d))
	}
}

// The automatic path end to end: gcAfterWrite and gcAfterCommand through gc.tsv, the throttle,
// gc_state.json and XBX_GC=off.
func TestAutoCleanEndToEnd(t *testing.T) {
	root, shots := keepEnv(t)
	t.Setenv("XBX_GC", "")
	data := t.TempDir()
	os.WriteFile(filepath.Join(data, "gc.tsv"), []byte("kind\tfolder\tmode\tpattern\tmax_mb\tmax_age_days\tkeep_newest\tafter\tnote\n"+
		"shots\tshots:\tfiles\t*.png\t-\t1\t0\t-\tx\n"+
		"telem\tagent:telem\tdirs\t*\t-\t1\t0\ttelem pull\tx\n"), 0o644)
	t.Setenv("XBX_DATA", data)
	state := filepath.Join(root, "agent", "gc_state.json")

	gcWrite(t, filepath.Join(shots, "old1.png"), 5, 5*day)
	gcWrite(t, filepath.Join(shots, "new.png"), 5, 0)
	os.Chtimes(filepath.Join(shots, "old1.png"), time.Now().Add(-5*day), time.Now().Add(-5*day))
	os.Chtimes(filepath.Join(shots, "new.png"), time.Now(), time.Now())
	gcAfterWrite("shots")
	if exists(filepath.Join(shots, "old1.png")) || !exists(filepath.Join(shots, "new.png")) || !exists(state) {
		t.Fatalf("first write: %q state %v", names(shots), exists(state))
	}
	// throttled: a second old file survives a second call inside the minute
	gcWrite(t, filepath.Join(shots, "old2.png"), 5, 5*day)
	os.Chtimes(filepath.Join(shots, "old2.png"), time.Now().Add(-5*day), time.Now().Add(-5*day))
	gcAfterWrite("shots")
	if !exists(filepath.Join(shots, "old2.png")) {
		t.Fatal("the throttle did not hold")
	}
	// a stale state entry lets it run again
	os.WriteFile(state, []byte(`{"shots":1}`), 0o644)
	gcAfterWrite("shots")
	if exists(filepath.Join(shots, "old2.png")) {
		t.Fatal("an old state entry did not allow a scan")
	}
	// off switch
	t.Setenv("XBX_GC", "off")
	os.Remove(state)
	gcWrite(t, filepath.Join(shots, "old3.png"), 5, 5*day)
	os.Chtimes(filepath.Join(shots, "old3.png"), time.Now().Add(-5*day), time.Now().Add(-5*day))
	gcAfterWrite("shots")
	if !exists(filepath.Join(shots, "old3.png")) || exists(state) {
		t.Fatal("XBX_GC=off still cleaned")
	}
	// after-command: only the kinds that name the command
	t.Setenv("XBX_GC", "")
	tel := filepath.Join(root, "agent", "telem", "t_1")
	gcWrite(t, filepath.Join(tel, "a.csv"), 5, 0)
	os.Chtimes(filepath.Join(tel, "a.csv"), time.Now().Add(-5*day), time.Now().Add(-5*day))
	var w strings.Builder
	gcAfterCommand(&w, "shot")
	if !exists(tel) {
		t.Fatal("a command that does not name telem cleaned it")
	}
	gcAfterCommand(&w, "telem pull")
	if exists(tel) || !strings.Contains(w.String(), "gc telem: freed") {
		t.Fatalf("telem pull: %q", w.String())
	}
}

func TestGCShowsKindsWhoseFolderIsNotMadeYet(t *testing.T) {
	root, _ := keepEnv(t)
	data := t.TempDir()
	os.WriteFile(filepath.Join(data, "gc.tsv"), []byte("kind\tfolder\tmode\tpattern\tmax_mb\tmax_age_days\tkeep_newest\tafter\tnote\nram\tagent:ram\tfiles\tram_*.bin\t1024\t3\t2\tram\tx\n"), 0o644)
	t.Setenv("XBX_DATA", data)
	var out, errb strings.Builder
	if code := realMain([]string{"gc", "--dry-run"}, &out, &errb); code != ExitOK || !strings.Contains(out.String(), "ram") {
		t.Fatalf("%d %q %q", code, out.String(), errb.String())
	}
	_ = root
}

func TestKeepOnlyTheEvidenceFolders(t *testing.T) {
	root, _ := keepEnv(t)
	a := filepath.Join(root, "agent")
	for _, f := range []string{"xbx_images.json", "xbx_console_tags.json", "bridge_token.txt", filepath.Join("jobs", "j1.json"), filepath.Join("syms", "t1pta1", "t1pta1.nm"), "xbx.log.tsv"} {
		gcWrite(t, filepath.Join(a, f), 5, 0)
		if code, msg := runKeep(filepath.Join(a, f)); code != ExitRefused || !exists(filepath.Join(a, f)) {
			t.Errorf("keep agent/%s: %d %q", f, code, msg)
		}
	}
	// a pull in agent/telem is evidence
	tl := filepath.Join(a, "telem", "t_1", "x.csv")
	gcWrite(t, tl, 5, 0)
	if code, msg := runKeep(tl); code != ExitOK {
		t.Fatalf("telem: %d %q", code, msg)
	}
}

// The builds rule copies a deployed build's symbols (they keep the build's old age), then the syms
// rule runs in the same pass and must not delete that copy.
func TestSymsRuleKeepsWhatTheBuildsRuleJustCopied(t *testing.T) {
	t.Parallel()
	root := t.TempDir()
	builds := filepath.Join(root, "builds")
	syms := filepath.Join(root, "agent", "syms")
	for _, ext := range []string{".xbe", ".nm", ".map"} {
		gcWrite(t, filepath.Join(builds, "t1pta1"+ext), 5, 200*day)
		gcWrite(t, filepath.Join(builds, "t1pta2"+ext), 5, time.Hour)
	}
	fresh := map[string]bool{}
	dep := map[string]bool{"t1pta1": true}
	br := gcRule{Kind: "builds", Mode: "tags", Pattern: "*", Dir: builds, Keep: 1, SymsDir: syms, Deployed: dep, Fresh: fresh}
	sr := gcRule{Kind: "syms", Mode: "tagdirs", Pattern: "*", Dir: syms, Age: 90 * day, Max: 1, BuildsDir: builds, Deployed: dep, Fresh: fresh}
	roots := []string{root}
	if res := gcRunRule(br, roots, gcNow, nil, false); res.UnitsFreed != 1 || exists(filepath.Join(builds, "t1pta1.xbe")) {
		t.Fatalf("builds: %+v", res)
	}
	gcRunRule(sr, roots, gcNow, nil, false)
	if !exists(filepath.Join(syms, "t1pta1", "t1pta1.nm")) || !exists(filepath.Join(syms, "t1pta1", "t1pta1.map")) {
		t.Fatal("the syms rule deleted the copy made in the same run")
	}
	// a later run (nothing fresh): the build is gone and the tag was deployed, so it is the only copy and stays
	sr.Fresh = map[string]bool{}
	gcRunRule(sr, roots, gcNow, nil, false)
	if !exists(filepath.Join(syms, "t1pta1", "t1pta1.nm")) {
		t.Fatal("a deployed tag's only symbols were deleted")
	}
}
