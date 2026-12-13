package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"testing"
	"time"
)

// #700: the owning folders, the put guard, the console sweep. Nothing here is stubbed: the real
// commands run the real client against the fake console's in-memory disk.

func TestClassifyRoot(t *testing.T) {
	m := map[string]bool{"maps": true, "default.xbe": true}
	for _, c := range []struct {
		name  string
		dir   bool
		class string
		to    string
	}{
		{"maps", true, clsStock, ""},
		{"Maps", true, clsStock, ""},
		{"dev.xbe", false, clsBoot, ""},
		{"H720BOOT.FLG", false, clsStray, ""}, // no build writes it any more (#803): a stray for the owner to delete
		{"defaultv1.xbe", false, clsBoot, ""},
		{"defaultNewCavev2.xbe", false, clsBoot, ""},
		{"replay.dwb", false, clsBoot, ""},
		{"h720dev", true, clsOwned, ""},
		{"screenshots", true, clsOwned, ""},
		{"scene_b30_warthog.bin", false, clsLegacy, "h720dev/scenes/b30_warthog.bin"},
		{"telem0007.bin", false, clsLegacy, "h720dev/telem/telem0007.bin"},
		{"rec0003.inp", false, clsLegacy, "h720dev/rec/rec0003.inp"},
		{"burst", true, clsLegacy, "h720dev/burst"},
		{"halo_hd.ini.old", false, clsLegacy, "h720dev/boot/halo_hd.ini.old"},
		{"scene_x.tmp", false, clsStray, ""},
		{"big.bin", false, clsStray, ""},
		{"xlt", true, clsStray, ""},
		{"h720dev", false, clsStray, ""}, // a FILE named like the dev folder is not the folder
		{"dev.xbe.old", false, clsStray, ""},
		{"psub264.inp", false, clsStray, ""},
	} {
		cl, to := classifyRoot(c.name, c.dir, m)
		if cl != c.class || to != c.to {
			t.Errorf("%s (dir %v): %s -> %q, want %s -> %q", c.name, c.dir, cl, to, c.class, c.to)
		}
	}
}

func TestCheckPutName(t *testing.T) {
	ok := []string{"dev.xbe", "GOOD.xbe", "halo_hd.ini", "replay.dwb", "h720dev/xbx/a.bin", "h720dev/xbx/sub/a.bin", "D:\\h720dev\\scenes\\a30_x.bin", "h720dev/rec/rec0001.inp"}
	bad := []string{"big.bin", "scene_a.bin", "xlt/up.bin", "maps/x.map", "h720dev", "h720dev/xbx", "h720dev/telem/telem0001.bin", "h720dev/burst/0001/h00.raw", "h720dev/nosuch/a", "other/h720dev/xbx/a"}
	for _, n := range ok {
		if err := checkPutName(n); err != nil {
			t.Errorf("%q refused: %v", n, err)
		}
	}
	for _, n := range bad {
		if err := checkPutName(n); err == nil {
			t.Errorf("%q must be refused", n)
		}
	}
}

// the console's caps (src/dev/devdir.c) and xbx's (devroot.go) are one set of numbers
func TestDevCapsMatchConsole(t *testing.T) {
	p, err := repoFile(filepath.Join("src", "dev", "devdir.c"))
	if err != nil {
		t.Skip("src/dev/devdir.c is not above the working directory: " + err.Error())
	}
	b, err := os.ReadFile(p)
	if err != nil {
		t.Fatal(err)
	}
	re := regexp.MustCompile(`(?m)^#define\s+(DD_[A-Z_]+)\s+(0x[0-9A-Fa-f]+|\d+)u?\b`)
	c := map[string]int64{}
	for _, m := range re.FindAllStringSubmatch(string(b), -1) {
		v, err := strconv.ParseInt(m[2], 0, 64)
		if err != nil {
			t.Fatal(err)
		}
		c[m[1]] = v
	}
	want := map[string]int64{
		"DD_CAP_SCENES": int64(devFolders[0].Entries), "DD_CAP_TELEM": 0, "DD_CAP_REC": 0, "DD_CAP_BURST": 0, "DD_CAP_BOOT": 0, "DD_CAP_XBX": 0,
		"DD_FLOOR": devFloor, "DD_MIB_XBX": 0,
	}
	for _, f := range devFolders {
		want["DD_CAP_"+strings.ToUpper(f.Name)] = int64(f.Entries)
		if f.Bytes > 0 {
			want["DD_MIB_"+strings.ToUpper(f.Name)] = f.Bytes >> 20
		}
	}
	for k, w := range want {
		if c[k] != w {
			t.Errorf("%s: console %d, xbx %d", k, c[k], w)
		}
	}
	if devFolders[0].Name != "scenes" {
		t.Error("scene save names devFolders[0] as the scenes folder")
	}
	// every path string the console builds sits under the one root
	for _, s := range []string{`\\??\\D:\\h720dev\\scenes\\`, `h720dev\\rec\\rec0000.inp`, `h720dev\\burst\\`} {
		var src []byte
		for _, f := range []string{"telem.c", "burst.c"} {
			q, _ := repoFile(filepath.Join("src", "dev", f))
			x, _ := os.ReadFile(q)
			src = append(src, x...)
		}
		if !bytes.Contains(src, []byte(s)) {
			t.Errorf("the console source no longer names %s", s)
		}
	}
	asm, _ := repoFile(filepath.Join("src", "dev", "62_telem.asm"))
	if x, _ := os.ReadFile(asm); !bytes.Contains(x, []byte(`'\??\D:\h720dev\telem\telem'`)) {
		t.Error("62_telem.asm no longer writes D:\\h720dev\\telem\\telemNNNN.bin")
	}
}

func fileSet(f *fakeXL, prefix string) []string {
	var l []string
	for k := range f.files {
		if strings.HasPrefix(k, prefix) {
			l = append(l, k)
		}
	}
	return l
}

// a console as the owner found it on 12-10: scenes and captures in the root, strays, a burst folder
func messyConsole(f *fakeXL) {
	for _, n := range []string{"maps/b30.map", "bink/a.bik", "default.xbe", "icon.png", "dev.xbe", "good.xbe", "test.xbe", "halo_hd.ini", "h720boot.flg", "debug.log", "defaultv1.xbe",
		"scene_b30_warthog.bin", "scene_old_one.bin", "scene_gpu2.bin", "telem0001.bin", "telem0002.bin", "rec0001.inp", "halo_hd.ini.old",
		"burst/0000/h00.raw", "burst/0000/burst.json", "burst/0001/h00.raw", "screenshots/shot0001.bmp", "bugs/0001/state.txt", "crashes/x/report.txt", "core/core.bin", "core/core.tmp",
		"big.bin", "psub1.inp", "xlt/up.bin"} {
		f.files[n] = []byte("x")
	}
}

func TestSweepMovesRotatesAndFlagsStrays(t *testing.T) {
	e := newCmdEnv(t)
	e.nm("tfake", map[string]uint32{"dd_room": fakeBase + 0x100}) // a build with #700
	messyConsole(e.f)
	for i := 0; i < 40; i++ { // 40 scenes in the new folder: over the cap of 32
		e.f.files[fmt.Sprintf("h720dev/scenes/s%02d.bin", i)] = []byte("x")
	}
	for i := 0; i < 30; i++ { // 30 telemetry captures: over 20
		e.f.files[fmt.Sprintf("h720dev/telem/telem%04d.bin", 100+i)] = []byte("x")
	}
	e.f.files["h720dev/telem/telem0200.tmp"] = []byte("x") // an orphan temp file
	e.f.files["h720dev/xbx/scratch.bin"] = []byte("x")
	if err := os.WriteFile(filepath.Join(e.agent, "scenes.local.tsv"), []byte("name\tlevel\tmap\tdiff\tnote\nb30_warthog\tb30\tb30\t1\tcurrent\ns00\ta30\ta30\t1\tmine\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	t.Setenv("XBX_ROOT", t.TempDir()) // no mirror folder: the built-in stock list
	code, out, errs := e.run("gc", "--console")
	if code != 1 {
		t.Fatalf("a stray in the root must fail the run: %d\n%s\n%s", code, out, errs)
	}
	for _, s := range []string{"big.bin", "psub1.inp", "xlt"} {
		if !strings.Contains(out, "stray   "+s) {
			t.Errorf("stray %s not listed:\n%s", s, out)
		}
	}
	for _, s := range []string{"maps", "dev.xbe", "scene_b30_warthog", "burst/", "screenshots", "core"} {
		if strings.Contains(out, "stray   "+s) {
			t.Errorf("%s is no stray:\n%s", s, out)
		}
	}
	// nothing at all is deleted from the root: strays stay, they are listed
	for _, n := range []string{"big.bin", "psub1.inp", "xlt/up.bin"} {
		if _, ok := e.f.files[n]; !ok {
			t.Errorf("%s was deleted", n)
		}
	}
	// the migration: root files moved, scenes without the prefix
	for from, to := range map[string]string{
		"scene_b30_warthog.bin": "h720dev/scenes/b30_warthog.bin",
		"rec0001.inp":           "h720dev/rec/rec0001.inp", "halo_hd.ini.old": "h720dev/boot/halo_hd.ini.old",
		"burst/0000/h00.raw": "h720dev/burst/0000/h00.raw", "burst/0001/h00.raw": "h720dev/burst/0001/h00.raw",
	} {
		if _, ok := e.f.files[from]; ok {
			t.Errorf("%s is still in the root", from)
		}
		if _, ok := e.f.files[to]; !ok {
			t.Errorf("%s did not arrive", to)
		}
	}
	for _, m := range []string{"moved   scene_old_one.bin -> h720dev/scenes/old_one.bin", "moved   telem0001.bin -> h720dev/telem/telem0001.bin"} {
		if !strings.Contains(out, m) {
			t.Errorf("missing %q", m)
		}
	}
	// the caps: telem 20 entries (oldest by name here: the fake has no times), the orphan .tmp gone
	if n := len(fileSet(e.f, "h720dev/telem/")); n != 20 {
		t.Errorf("telem holds %d files, want 20: %v", n, fileSet(e.f, "h720dev/telem/"))
	}
	if _, ok := e.f.files["h720dev/telem/telem0200.tmp"]; ok {
		t.Error("the orphan .tmp stayed")
	}
	if _, ok := e.f.files["core/core.tmp"]; ok {
		t.Error("the orphan core.tmp stayed")
	}
	// scenes: 40 + 3 moved = 43, down to 32; a listed scene is never rotated away (b30_warthog and s00 are in the table)
	if n := len(fileSet(e.f, "h720dev/scenes/")); n != 32 {
		t.Errorf("scenes holds %d files, want 32", n)
	}
	for _, keep := range []string{"h720dev/scenes/b30_warthog.bin", "h720dev/scenes/s00.bin"} {
		if _, ok := e.f.files[keep]; !ok {
			t.Errorf("%s is a listed scene and was rotated away", keep)
		}
	}
	// the scratch folder is not wiped by a plain gc
	if _, ok := e.f.files["h720dev/xbx/scratch.bin"]; !ok {
		t.Error("gc --console wiped the scratch folder")
	}
	// a second run has nothing to move and still fails on the same strays
	if code, out, _ := e.run("gc", "--console"); code != 1 || strings.Contains(out, "  moved ") {
		t.Fatalf("second run: %d\n%s", code, out)
	}
	// strays gone (by their owner): clean, exit 0
	delete(e.f.files, "big.bin")
	delete(e.f.files, "psub1.inp")
	delete(e.f.files, "xlt/up.bin")
	delete(e.f.files, "h720boot.flg")
	delete(e.f.files, "debug.log")
	if code, out, errs := e.run("gc", "--console"); code != 0 || !strings.Contains(out, "game root: clean") {
		t.Fatalf("clean root: %d\n%s\n%s", code, out, errs)
	}
}

func TestSweepDryRunChangesNothing(t *testing.T) {
	e := newCmdEnv(t)
	e.nm("tfake", map[string]uint32{"dd_room": fakeBase + 0x100}) // a build with #700
	messyConsole(e.f)
	t.Setenv("XBX_ROOT", t.TempDir())
	before := len(e.f.files)
	code, out, _ := e.run("gc", "--console", "--dry-run")
	if code != 1 || !strings.Contains(out, "moved   scene_old_one.bin -> h720dev/scenes/old_one.bin") {
		t.Fatalf("dry run: %d\n%s", code, out)
	}
	if len(e.f.files) != before {
		t.Fatal("a dry run changed the console disk")
	}
	if _, ok := e.f.files["scene_old_one.bin"]; !ok {
		t.Fatal("a dry run moved a file")
	}
}

func TestGcWithoutSeatDoesThePCPartAndSaysSo(t *testing.T) {
	e := newCmdEnv(t)
	e.seat(false)
	if code, _, errs := e.run("gc", "--dry-run"); code != 0 || !strings.Contains(errs, "console sweep skipped") {
		t.Fatalf("gc without a seat: %d %q", code, errs)
	}
	if code, _, _ := e.run("gc", "--console"); code != 2 {
		t.Fatalf("gc --console needs the seat: %d", code)
	}
}

func TestPutGuardEndToEnd(t *testing.T) {
	e := newCmdEnv(t)
	loc := filepath.Join(t.TempDir(), "x.bin")
	os.WriteFile(loc, []byte("payload"), 0o644)
	for _, n := range []string{"x.bin", "scene_x.bin", "xlt/x.bin", "h720dev/telem/x.bin", "h720dev"} {
		if code, _, errs := e.run("put", loc, n); code != 2 || !strings.Contains(errs, "outside-owning-folder") {
			t.Errorf("put to %s: %d %q", n, code, errs)
		}
		if code, _, _ := e.run("put", "--dry-run", loc, n); code != 2 {
			t.Errorf("dry-run put to %s: %d", n, code)
		}
	}
	if e.f.putBlks.Load() != 0 || len(e.f.files) != 0 {
		t.Fatal("a refused put sent something")
	}
	if code, _, errs := e.run("put", loc, "h720dev/xbx/x.bin"); code != 0 {
		t.Fatalf("put into the scratch folder: %d %q", code, errs)
	}
	if string(e.f.files["h720dev/xbx/x.bin"]) != "payload" {
		t.Fatal("the file did not arrive")
	}
}

// a put into the scratch folder rotates the oldest entries out (64 entries, 256 MiB)
func TestPutRotatesTheScratchFolder(t *testing.T) {
	e := newCmdEnv(t)
	for i := 0; i < 64; i++ {
		e.f.files[fmt.Sprintf("h720dev/xbx/old%02d.bin", i)] = []byte("x")
	}
	loc := filepath.Join(t.TempDir(), "new.bin")
	os.WriteFile(loc, []byte("new"), 0o644)
	code, out, errs := e.run("put", loc, "h720dev/xbx/new.bin")
	if code != 0 || !strings.Contains(out, "removed h720dev/xbx/old00.bin") {
		t.Fatalf("put: %d %q %q", code, out, errs)
	}
	if n := len(fileSet(e.f, "h720dev/xbx/")); n != 64 {
		t.Fatalf("the folder holds %d entries after the put, want 64", n)
	}
	if _, ok := e.f.files["h720dev/xbx/new.bin"]; !ok {
		t.Fatal("the new file is not there")
	}
}

func TestSceneSaveRotatesButKeepsListedScenes(t *testing.T) {
	e := newCmdEnv(t)
	t.Setenv("XBX_ROOT", t.TempDir())
	sc := map[string]bool{"keep_a": true}
	var rows strings.Builder
	rows.WriteString("name\tlevel\tmap\tdiff\tnote\n")
	for n := range sc {
		fmt.Fprintf(&rows, "%s\ta30\ta30\t1\tx\n", n)
	}
	os.WriteFile(filepath.Join(e.agent, "scenes.local.tsv"), []byte(rows.String()), 0o644)
	e.f.files["h720dev/scenes/keep_a.bin"] = []byte("x") // the oldest by name, but listed
	for i := 0; i < 31; i++ {
		e.f.files[fmt.Sprintf("h720dev/scenes/s%02d.bin", i)] = []byte("x")
	}
	// the save itself needs a queue-capable console; the part under test is the folder step, called as scene save calls it
	s, rc := (&Ctx{Ticket: "630", Out: &bytes.Buffer{}, Err: &bytes.Buffer{}}).Open("")
	if s == nil {
		t.Fatalf("open: %d", rc)
	}
	defer s.Close()
	rr, err := s.MakeRoom("scenes", 1, 0, protectedScenes("new_b"))
	if err != nil || len(rr.Removed) != 1 || rr.Removed[0] != "h720dev/scenes/s00.bin" {
		t.Fatalf("rotation: %v %+v", err, rr)
	}
	if _, ok := e.f.files["h720dev/scenes/keep_a.bin"]; !ok {
		t.Fatal("a listed scene was rotated away")
	}
	e.f.files["h720dev/scenes/extra.bin"] = []byte("x")
	// every scene listed: nothing goes, and it is said
	for n := range e.f.files {
		sc[strings.TrimSuffix(strings.TrimPrefix(n, "h720dev/scenes/"), ".bin")] = true
	}
	var all []string
	for n := range sc {
		all = append(all, n)
	}
	rr, err = s.MakeRoom("scenes", 1, 0, sc)
	if err != nil || len(rr.Removed) != 0 || len(rr.Notes) != 1 {
		t.Fatalf("all listed: %v %+v", err, rr)
	}
}

func TestSeatReleaseWipesScratchAndChecksRoot(t *testing.T) {
	e := newCmdEnv(t)
	e.nm("tfake", map[string]uint32{"dd_room": fakeBase + 0x100}) // a build with #700
	e.f.files["h720dev/xbx/a.bin"] = []byte("x")
	e.f.files["h720dev/xbx/sub/b.bin"] = []byte("x")
	e.f.files["h720dev/scenes/keep.bin"] = []byte("x")
	e.f.files["dev.xbe"] = []byte("x")
	e.f.files["leftover.bin"] = []byte("x")
	t.Setenv("XBX_ROOT", t.TempDir())
	code, out, errs := e.run("seat", "release", "--holder", "test")
	if code != 1 || !strings.Contains(out, "stray   leftover.bin") || !strings.Contains(out, "seat released") {
		t.Fatalf("release with a stray: %d\n%s\n%s", code, out, errs)
	}
	if len(fileSet(e.f, "h720dev/xbx/")) != 0 {
		t.Fatalf("the scratch folder was not wiped: %v", fileSet(e.f, "h720dev/xbx/"))
	}
	if _, ok := e.f.files["h720dev/scenes/keep.bin"]; !ok {
		t.Fatal("release removed a scene")
	}
	if _, err := os.Stat(filepath.Join(e.agent, seatFile)); err == nil {
		t.Fatal("the seat was not released")
	}
	// a clean console: exit 0, seat released
	e.seat(true)
	delete(e.f.files, "leftover.bin")
	e.f.files["h720dev/xbx/c.bin"] = []byte("x")
	if code, out, errs := e.run("seat", "release", "--holder", "test"); code != 0 || len(fileSet(e.f, "h720dev/xbx/")) != 0 {
		t.Fatalf("clean release: %d\n%s\n%s", code, out, errs)
	}
	// --no-console leaves the scratch alone
	e.seat(true)
	e.f.files["h720dev/xbx/d.bin"] = []byte("x")
	if code, _, _ := e.run("seat", "release", "--holder", "test", "--no-console"); code != 0 || len(fileSet(e.f, "h720dev/xbx/")) != 1 {
		t.Fatalf("--no-console: %d", code)
	}
}

func TestSweepJSONShape(t *testing.T) {
	e := newCmdEnv(t)
	e.nm("tfake", map[string]uint32{"dd_room": fakeBase + 0x100}) // a build with #700
	e.f.files["big.bin"] = []byte("x")
	t.Setenv("XBX_ROOT", t.TempDir())
	var o, er bytes.Buffer
	code := realMain([]string{"--ticket", "630", "--timeout", "4s", "--json", "gc", "--console", "--kind", "log"}, &o, &er)
	if code != 1 {
		t.Fatalf("%d %s %s", code, o.String(), er.String())
	}
	var m map[string]any
	dec := json.NewDecoder(&o)
	var found bool
	for dec.More() {
		if err := dec.Decode(&m); err != nil {
			t.Fatal(err)
		}
		if c, ok := m["console"].(map[string]any); ok {
			found = true
			if s, _ := c["strays"].([]any); len(s) != 1 {
				t.Fatalf("strays: %v", c["strays"])
			}
		}
	}
	if !found {
		t.Fatal("no console object in the JSON")
	}
}

// the rollout is the build's: a console whose build predates #700 keeps its files in the root and nothing is moved
func TestOldBuildKeepsItsRootFiles(t *testing.T) {
	e := newCmdEnv(t)
	e.nm("tfake", map[string]uint32{"cm_req": fakeBase + 0x100}) // no dd_room
	t.Setenv("XBX_ROOT", t.TempDir())
	e.f.files["dev.xbe"] = []byte("x")
	e.f.files["scene_a30_x.bin"] = []byte("x")
	e.f.files["telem0001.bin"] = []byte("x")
	e.f.files["burst/0000/h00.raw"] = []byte("x")
	code, out, errs := e.run("gc", "--console")
	if code != 0 || !strings.Contains(out, "predates the h720dev folders") {
		t.Fatalf("old build: %d\n%s\n%s", code, out, errs)
	}
	for _, n := range []string{"scene_a30_x.bin", "telem0001.bin", "burst/0000/h00.raw"} {
		if _, ok := e.f.files[n]; !ok {
			t.Errorf("%s was moved off an old build", n)
		}
	}
	s, _ := (&Ctx{Ticket: "630", Out: &bytes.Buffer{}, Err: &bytes.Buffer{}}).Open("")
	defer s.Close()
	if s.sceneFile("x") != "scene_x.bin" {
		t.Errorf("old build scene path %q", s.sceneFile("x"))
	}
}

// the scratch byte cap counts what is inside subfolders
func TestScratchByteCapCountsSubfolders(t *testing.T) {
	e := newCmdEnv(t)
	big := make([]byte, 100<<20)
	e.f.files["h720dev/xbx/a/one.bin"] = big
	e.f.files["h720dev/xbx/b/two.bin"] = big
	e.f.files["h720dev/xbx/c/three.bin"] = big
	s, _ := (&Ctx{Ticket: "630", Out: &bytes.Buffer{}, Err: &bytes.Buffer{}}).Open("")
	defer s.Close()
	rr, err := s.MakeRoom("xbx", 1, 10<<20, nil)
	if err != nil || len(rr.Removed) != 1 || rr.Removed[0] != "h720dev/xbx/a" {
		t.Fatalf("%v %+v", err, rr)
	}
	if _, ok := e.f.files["h720dev/xbx/a/one.bin"]; ok {
		t.Fatal("the folder's file stayed")
	}
}

// #778: the saves folder is never deleted by xbx on its own: not by rm, not by the cleanups, not by a rename over it.
// Real commands against the fake console's in-memory disk.
func TestSavesFolderIsProtectedFromDeletes(t *testing.T) {
	e := newCmdEnv(t)
	e.nm("tfake", map[string]uint32{"dd_room": fakeBase + 0x100})
	keep := []string{"saves/UDATA/ABCDEF012345/blam.sav", "saves/UDATA/NICKNAME.XBN", "saves/TDATA/x.bin", "Saves/UDATA/ABCDEF012345/savegame.bin"}
	for _, k := range keep {
		e.f.files[k] = []byte("save")
	}
	for _, p := range []string{"saves", "SAVES/UDATA", "./saves/TDATA/x.bin", "D:/saves/UDATA/NICKNAME.XBN", "saves\\UDATA"} {
		for _, args := range [][]string{{"rm", p}, {"rm", "-r", p}, {"rm", "-d", p}} {
			if code, out, _ := e.run(args...); code != 2 {
				t.Fatalf("%v: code %d (want 2, refused)\n%s", args, code, out)
			}
		}
	}
	for _, k := range keep {
		if _, ok := e.f.files[k]; !ok {
			t.Fatalf("a refused delete removed %s", k)
		}
	}
	// the folder is an owned root entry, never a stray, so the seat release's root check does not list it
	e.f.files["dev.xbe"] = []byte("x")
	e.f.files["h720dev/xbx/a.bin"] = []byte("x")
	t.Setenv("XBX_ROOT", t.TempDir())
	code, out, errs := e.run("seat", "release", "--holder", "test")
	if code != 0 || strings.Contains(out, "stray") {
		t.Fatalf("release with a saves folder: %d\n%s\n%s", code, out, errs)
	}
	for _, k := range keep {
		if _, ok := e.f.files[k]; !ok {
			t.Fatalf("the seat release removed %s", k)
		}
	}
	// the session itself refuses too: sweeps and put caps call Rm and RenameDir, not the command
	s := &Session{}
	for _, p := range []string{"saves", "saves/UDATA/NICKNAME.XBN", "Saves"} {
		if err := s.Rm(p, false, time.Time{}); err == nil || !strings.Contains(err.Error(), "saves folder") {
			t.Fatalf("Session.Rm(%q): %v", p, err)
		}
	}
	if err := s.RenameDir("h720dev/xbx/a", "saves/old", time.Time{}); err == nil {
		t.Fatal("a rename into the saves folder was allowed")
	}
	if err := s.Rename("saves/UDATA/NICKNAME.XBN", "h720dev/xbx/n", time.Time{}); err == nil {
		t.Fatal("a rename out of the saves folder was allowed")
	}
	e.seat(true)
	// with the flag, and only then, the delete goes through
	if code, out, errs := e.run("rm", "--delete-saves", "saves/TDATA/x.bin"); code != 0 {
		t.Fatalf("rm --delete-saves: %d\n%s\n%s", code, out, errs)
	}
	if _, ok := e.f.files["saves/TDATA/x.bin"]; ok {
		t.Fatal("rm --delete-saves left the file")
	}
	if _, ok := e.f.files["saves/UDATA/NICKNAME.XBN"]; !ok {
		t.Fatal("rm --delete-saves of one file removed another")
	}
	// a name that only starts with the same letters is not the saves folder
	if isSavesPath("savesX/a") || !isSavesPath("h720dev/saves") || !isSavesPath("saves") || !isSavesPath("SAVES/a/b") {
		t.Fatal("isSavesPath")
	}
}

// #778 review L4: a folder named saves anywhere under the game root is protected, h720dev included (a dev xbe run from h720dev/xbx makes its own saves there).
func TestSavesFolderNestedInTheDevRootIsProtected(t *testing.T) {
	e := newCmdEnv(t)
	e.nm("tfake", map[string]uint32{"dd_room": fakeBase + 0x100})
	e.f.files["h720dev/xbx/saves/UDATA/AB/blam.sav"] = []byte("save")
	e.f.files["h720dev/xbx/saves/TDATA/x"] = []byte("t")
	e.f.files["h720dev/xbx/scratch.bin"] = []byte("s")
	e.f.files["h720dev/xbx/other/a.bin"] = []byte("o")
	for _, p := range []string{"h720dev/xbx/saves", "h720dev/xbx/saves/UDATA/AB/blam.sav", "h720dev/../saves", "h720dev/xbx/SAVES/TDATA"} {
		if !isSavesPath(p) {
			t.Fatalf("isSavesPath(%q) = false", p)
		}
		if code, out, _ := e.run("rm", "-r", p); code == 0 {
			t.Fatalf("rm -r %s was done:\n%s", p, out)
		}
	}
	// a tree that holds a saves folder is left whole, files around it included
	if code, out, _ := e.run("rm", "-r", "h720dev/xbx"); code != ExitFailed || !strings.Contains(out, "left alone") {
		t.Fatalf("rm -r h720dev/xbx: %d\n%s", code, out)
	}
	for _, k := range []string{"h720dev/xbx/saves/UDATA/AB/blam.sav", "h720dev/xbx/scratch.bin", "h720dev/xbx/other/a.bin"} {
		if _, ok := e.f.files[k]; !ok {
			t.Fatalf("%s was deleted by a refused rm -r", k)
		}
	}
	// the sweep (seat release) wipes what it may and says what it left
	t.Setenv("XBX_ROOT", t.TempDir())
	code, out, errs := e.run("seat", "release", "--holder", "test")
	_ = code
	if _, ok := e.f.files["h720dev/xbx/saves/UDATA/AB/blam.sav"]; !ok {
		t.Fatalf("the seat release wiped a saves folder:\n%s\n%s", out, errs)
	}
	if !strings.Contains(out+errs, "xbx/saves") {
		t.Fatalf("the release does not say what it left behind:\n%s\n%s", out, errs)
	}
	if _, ok := e.f.files["h720dev/xbx/other/a.bin"]; ok {
		t.Fatal("the release did not wipe the ordinary scratch")
	}
}
