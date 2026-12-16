package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"hash/crc32"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// xbx install against the fake console: the real client and the real install code over loopback (nothing under test is stubbed).
// The fake mirrors xw.c's guard (xw_prot: any root name starting with "default" is protected, except a rename onto default.xbe).

func instImg(seed byte, n int) []byte {
	b := make([]byte, n)
	copy(b, "XBEH")
	x := uint32(seed)*2654435761 + 1
	for i := 4; i < n; i++ {
		x = x*1664525 + 1013904223
		b[i] = byte(x >> 24)
	}
	return b
}

type instEnv struct {
	*cmdEnv
	old, nw, stock []byte
}

// newInstEnv: the console holds the old build as default.xbe and the stock file as default.xbe_orig; builds/ holds tag tnew (dev).
func newInstEnv(t *testing.T) *instEnv {
	e := &instEnv{cmdEnv: newCmdEnv(t), old: instImg(1, 1100000), nw: instImg(2, 1300000), stock: instImg(3, 1200000)}
	e.f.files["default.xbe"] = e.old
	e.f.files["default.xbe_orig"] = e.stock
	e.f.files["saves/UDATA/a"] = []byte("save")
	e.f.files["halo_hd.ini"] = []byte("ini")
	e.build("tnew", e.nw, "dev", false)
	e.f.tag = "tnew" // the console runs the build to be installed (the rule of the review: install only what is running)
	return e
}

func (e *instEnv) build(tag string, img []byte, flavour string, dirty bool) {
	e.t.Helper()
	if err := os.WriteFile(filepath.Join(e.builds, tag+".xbe"), img, 0o644); err != nil {
		e.t.Fatal(err)
	}
	h := sha256.Sum256(img)
	js := fmt.Sprintf(`{"tag":%q,"dirty":%v,"flags":{"flavour":%q,"dev":%v},"xbe_sha256":%q}`, tag, dirty, flavour, flavour == "dev", hex.EncodeToString(h[:]))
	if err := os.WriteFile(filepath.Join(e.builds, tag+".json"), []byte(js), 0o644); err != nil {
		e.t.Fatal(err)
	}
}

func (e *instEnv) runT(args ...string) (int, string, string) {
	var o, er bytes.Buffer
	code := realMain(append([]string{"--ticket", "630", "--timeout", "120ms"}, args...), &o, &er)
	return code, o.String(), er.String()
}

func (e *instEnv) is(name string, want []byte) bool { return bytes.Equal(e.f.files[name], want) }

func (e *instEnv) untouched(t *testing.T) {
	t.Helper()
	if !e.is("default.xbe_orig", e.stock) || string(e.f.files["saves/UDATA/a"]) != "save" || string(e.f.files["halo_hd.ini"]) != "ini" {
		t.Fatal("default.xbe_orig, the saves or halo_hd.ini changed")
	}
	for n := range e.f.files {
		if strings.HasPrefix(n, "default") && n != "default.xbe" && n != "default.xbe_orig" && n != "default.xbe.old" {
			t.Fatalf("a stray default* file in the root: %s", n)
		}
	}
}

func TestInstallHappyPathRestoreAndAlready(t *testing.T) {
	e := newInstEnv(t)
	code, out, errs := e.runT("install", "tnew")
	if code != 0 {
		t.Fatalf("install: %d %q %q", code, out, errs)
	}
	if !e.is("default.xbe", e.nw) {
		t.Fatal("default.xbe must be the new build")
	}
	if _, has := e.f.files[devRoot+"/boot/default.bak"]; has {
		t.Fatal("install must not create default.bak on the console")
	}
	if _, has := e.f.files[devRoot+"/boot/default.bak2"]; has {
		t.Fatal("install must not create default.bak2 on the console")
	}
	if _, left := e.f.files[instNew]; left {
		t.Fatal("the staging file is renamed into place, not copied")
	}
	if !strings.Contains(out, "installed tnew") || !strings.Contains(out, fmt.Sprintf("%08x", crc32.ChecksumIEEE(e.nw))) {
		t.Fatalf("report: %q", out)
	}
	e.untouched(t)
	// the same again: nothing to do, nothing sent
	if code, out, _ := e.runT("install", "tnew"); code != 0 || !strings.Contains(out, "already") {
		t.Fatalf("second install: %d %q", code, out)
	}
	// show
	if code, out, _ := e.runT("install", "--show"); code != 0 || !strings.Contains(out, "build tnew") {
		t.Fatalf("show: %d %q", code, out)
	}
	// restore without --stock is refused (backups live on the laptop in builds/)
	if code, _, errs := e.runT("install", "--restore"); code != 2 || !strings.Contains(errs, "builds/") || !strings.Contains(errs, "--stock") {
		t.Fatalf("restore without --stock: %d %q", code, errs)
	}
	// restore --stock puts default.xbe_orig back
	code, out, errs = e.runT("install", "--restore", "--stock")
	if code != 0 || !e.is("default.xbe", e.stock) {
		t.Fatalf("restore --stock: %d %q %q", code, out, errs)
	}
	if code, out, _ := e.runT("install", "--restore", "--stock"); code != 0 || !strings.Contains(out, "already") {
		t.Fatalf("second restore --stock: %d %q", code, out)
	}
	e.untouched(t)
}

func TestInstallLeavesLegacyBackupUntouched(t *testing.T) {
	e := newInstEnv(t)
	legacy := instImg(9, 1150000)
	bakPath := devRoot + "/boot/default.bak"
	e.f.files[bakPath] = legacy
	code, out, errs := e.runT("install", "tnew")
	if code != 0 || !e.is("default.xbe", e.nw) {
		t.Fatalf("install: %d %q %q", code, out, errs)
	}
	if !e.is(bakPath, legacy) {
		t.Fatal("pre-existing legacy default.bak must not be overwritten or deleted by install")
	}
	if _, has := e.f.files[devRoot+"/boot/default.bak2"]; has {
		t.Fatal("install must not rotate legacy default.bak into default.bak2")
	}
}

func TestInstallRefusals(t *testing.T) {
	e := newInstEnv(t)
	e.build("trel", instImg(4, 1200000), "release", false)
	e.build("tdirty", instImg(5, 1200000), "dev", true)
	e.build("tpt", instImg(6, 1200000), "playtest", false)
	e.build("tbad", instImg(7, 1200000), "ptagent", false)
	os.WriteFile(filepath.Join(e.builds, "tnojson.xbe"), instImg(8, 1200000), 0o644)
	if err := os.WriteFile(filepath.Join(e.builds, "tmis.xbe"), instImg(2, 1300000), 0o644); err != nil {
		t.Fatal(err)
	}
	os.WriteFile(filepath.Join(e.builds, "tmis.json"), []byte(`{"tag":"tmis","flags":{"flavour":"dev"},"xbe_sha256":"00"}`), 0o644)
	for _, tc := range []struct{ arg, want string }{
		{"trel", "release"}, {"tdirty", "dirty"}, {"tbad", "flavour"}, {"tnojson", "tnojson.json"}, {"tmis", "sha256"}, {"nosuch", "no builds/nosuch.xbe"},
	} {
		code, _, errs := e.runT("install", tc.arg)
		if code != 2 || !strings.Contains(errs, tc.want) {
			t.Errorf("%s: want exit 2 naming %q: %d %q", tc.arg, tc.want, code, errs)
		}
	}
	if !e.is("default.xbe", e.old) {
		t.Fatal("a refusal must send nothing")
	}
	if code, _, errs := e.runT("install", "--unproven", "--release", "trel"); code != 0 {
		t.Errorf("--release: %d %q", code, errs)
	}
	if code, _, errs := e.runT("install", "--unproven", "--allow-dirty", "tdirty"); code != 0 {
		t.Errorf("--allow-dirty: %d %q", code, errs)
	}
	if code, _, errs := e.runT("install", "--unproven", "tpt"); code != 0 {
		t.Errorf("playtest: %d %q", code, errs)
	}
	// a path works too
	if code, _, errs := e.runT("install", filepath.Join(e.builds, "tnew.xbe")); code != 0 {
		t.Errorf("path: %d %q", code, errs)
	}
	e.untouched(t)
}

func TestInstallRefusesOurKernelButNotTheOthers(t *testing.T) {
	e := newInstEnv(t)
	e.f.kernel = []byte{0x4d, 0x5a, 0x78, 0x00}
	code, _, errs := e.runT("install", "tnew")
	if code != 2 || !strings.Contains(errs, "own kernel") || !e.is("default.xbe", e.old) || len(e.f.files) != 4 {
		t.Fatalf("own kernel: %d %q (nothing may be sent)", code, errs)
	}
	if code, _, _ := e.runT("install", "--restore", "--stock"); code != 2 {
		t.Fatalf("restore on our kernel: %d", code)
	}
	e.f.kernel = []byte{0x4d, 0x5a, 0x90, 0x00}
	if code, _, errs := e.runT("install", "tnew"); code != 0 {
		t.Fatalf("other kernel: %d %q", code, errs)
	}
}

func TestInstallOldGuardAndInUseSayOneLine(t *testing.T) {
	e := newInstEnv(t)
	e.f.oldGuard = true
	code, _, errs := e.runT("install", "tnew")
	if code != 1 || !strings.Contains(errs, "predates the install guard") || !strings.Contains(errs, "xbx relaunch") || !e.is("default.xbe", e.old) {
		t.Fatalf("old guard: %d %q", code, errs)
	}
	e.f.oldGuard = false
	e.f.renameFail = map[string]uint32{"default.xbe": 0xC0000035}
	code, _, errs = e.runT("install", "tnew")
	if code != 1 || !strings.Contains(errs, "held open") || !strings.Contains(errs, "as it was") || !e.is("default.xbe", e.old) {
		t.Fatalf("in use: %d %q", code, errs)
	}
	e.f.renameFail = nil
	if code, _, errs := e.runT("install", "tnew"); code != 0 || !e.is("default.xbe", e.nw) {
		t.Fatalf("after the refusal the same command finishes: %d %q", code, errs)
	}
}

// Every interrupted state: set the disk as the cut left it, run the command again, and it must end in the installed state.
func TestInstallRepairsEveryCutState(t *testing.T) {
	type st struct {
		name  string
		setup func(e *instEnv)
	}
	for _, c := range []st{
		{"cut during the upload: a partial staging file", func(e *instEnv) { e.f.files[instNew] = e.nw[:5000] }},
		{"cut during the upload: only the .tmp is left", func(e *instEnv) { e.f.files[instNew+".tmp"] = e.nw[:5000] }},
		{"after the upload, before the rename", func(e *instEnv) { e.f.files[instNew] = e.nw }},
		{"inside the rename: default.xbe missing, the old one at default.xbe.old", func(e *instEnv) {
			e.f.files[instNew] = e.nw
			e.f.files[instOld] = e.old
			delete(e.f.files, "default.xbe")
		}},
		{"inside the rename, and the staging file is gone too", func(e *instEnv) {
			delete(e.f.files, "default.xbe")
		}},
		{"after the rename, the old file not yet deleted", func(e *instEnv) {
			e.f.files["default.xbe"] = e.nw
			e.f.files[instOld] = e.old
		}},
	} {
		t.Run(c.name, func(t *testing.T) {
			e := newInstEnv(t)
			c.setup(e)
			code, out, errs := e.runT("install", "tnew")
			if code != 0 || !e.is("default.xbe", e.nw) {
				t.Fatalf("%d %q %q", code, out, errs)
			}
			if _, has := e.f.files[devRoot+"/boot/default.bak"]; has {
				t.Fatal("install must not create default.bak")
			}
			if _, left := e.f.files[instNew]; left && !strings.Contains(c.name, "after the rename") {
				t.Fatal("the staging file is still there")
			}
			e.untouched(t)
		})
	}
}

// A cut inside the console's own rename reaches the PC as status 0xC0F0004C: the line says it, and the same command repairs.
func TestInstallCutInsideRenameStatusThenRepair(t *testing.T) {
	e := newInstEnv(t)
	e.f.renameFail = map[string]uint32{"default.xbe": 0xC0F0004C}
	code, _, errs := e.runT("install", "tnew")
	if code != 1 || !strings.Contains(errs, "MISSING") || !strings.Contains(errs, "again") {
		t.Fatalf("%d %q", code, errs)
	}
	if _, there := e.f.files["default.xbe"]; there || !e.is(instOld, e.old) || !e.is(instNew, e.nw) {
		t.Fatal("the disk must be: no default.xbe, the old file at default.xbe.old, the new staged")
	}
	e.f.renameFail = nil
	if code, out, errs := e.runT("install", "tnew"); code != 0 || !e.is("default.xbe", e.nw) {
		t.Fatalf("repair: %d %q %q", code, out, errs)
	}
	// no default.xbe: plain --restore refuses, and --stock is the way out
	e2 := newInstEnv(t)
	delete(e2.f.files, "default.xbe")
	if code, _, errs := e2.runT("install", "--restore"); code != 2 || !strings.Contains(errs, "--stock") {
		t.Fatalf("restore without --stock: %d %q", code, errs)
	}
	if code, out, errs := e2.runT("install", "--restore", "--stock"); code != 0 || !e2.is("default.xbe", e2.stock) {
		t.Fatalf("stock: %d %q %q", code, out, errs)
	}
	e2.untouched(t)
	// no default.xbe_orig on console: --stock refuses cleanly
	e3 := newInstEnv(t)
	delete(e3.f.files, "default.xbe_orig")
	if code, _, errs := e3.runT("install", "--restore", "--stock"); code != 2 || !strings.Contains(errs, "default.xbe_orig") {
		t.Fatalf("missing stock: %d %q", code, errs)
	}
}

// The link goes down after the k-th console job: the command ends with exit 3 (or done), and running it again ends installed.
func TestInstallLinkLostAfterEveryJob(t *testing.T) {
	for k := 1; k <= 10; k++ {
		k := k
		if testing.Short() && k != 1 && k != 5 && k != 10 {
			continue // -short: the first, a middle and the last job; run without -short for every one
		}
		t.Run(fmt.Sprintf("after job %d", k), func(t *testing.T) {
			e := newInstEnv(t)
			n := 0
			e.f.afterJob = func(cmd uint32, names []string) {
				if n++; n == k {
					e.f.down.Store(true)
				}
			}
			code, _, _ := e.runT("install", "tnew")
			if code != 0 && code != 3 {
				t.Fatalf("a lost link is exit 3, got %d", code)
			}
			e.f.down.Store(false)
			e.f.afterJob = nil
			if code, out, errs := e.runT("install", "tnew"); code != 0 || !e.is("default.xbe", e.nw) {
				t.Fatalf("second run: %d %q %q", code, out, errs)
			}
			if _, has := e.f.files[devRoot+"/boot/default.bak"]; has {
				t.Fatal("install must not create default.bak")
			}
			e.untouched(t)
		})
	}
}

func TestPutToDefaultXbeStaysRefused(t *testing.T) {
	e := newInstEnv(t)
	code, _, errs := e.runT("put", filepath.Join(e.builds, "tnew.xbe"), "default.xbe")
	if code != 2 || !e.is("default.xbe", e.old) {
		t.Fatalf("a plain put to default.xbe: %d %q", code, errs)
	}
	// and the console's guard (the fake mirrors xw_prot): copy to, and a rename from, default.xbe are refused
	for _, args := range [][]string{{"rm", "default.xbe"}} {
		if code, _, _ := e.runT(args...); code == 0 || !e.is("default.xbe", e.old) {
			t.Fatalf("%v must be refused", args)
		}
	}
	s := openSessionForTest(t, e.cmdEnv)
	defer s.Close()
	if _, _, err := s.Copy("default.xbe_orig", "default.xbe", s.Soon()); err == nil {
		t.Fatal("a copy onto default.xbe must stay refused")
	}
	if err := s.Rename("default.xbe", instNew, s.Soon()); err == nil {
		t.Fatal("a rename FROM default.xbe must stay refused")
	}
	if err := s.Rename(instNew, "default.xbe_orig", s.Soon()); err == nil {
		t.Fatal("a rename onto another default* name must stay refused")
	}
	if !e.is("default.xbe", e.old) || !e.is("default.xbe_orig", e.stock) {
		t.Fatal("the refusals changed a file")
	}
}

func TestInstallKeptFilesAreNeverRotated(t *testing.T) {
	t.Parallel()
	for _, n := range []string{instNew, instRst, "H720DEV/boot/Default.NEW"} {
		if !instKept(n) {
			t.Errorf("%s must be kept", n)
		}
	}
	for _, n := range []string{devRoot + "/boot/default.bak", devRoot + "/boot/default.bak2", devRoot + "/boot/halo_hd.ini.old", devRoot + "/xbx/default.new"} {
		if instKept(n) {
			t.Errorf("%s must not be kept", n)
		}
	}
	boot, _ := devFolder("boot")
	if !sceneProtected(nil, boot, LsEntry{Path: instNew}) || sceneProtected(nil, boot, LsEntry{Path: devRoot + "/boot/default.bak"}) || sceneProtected(nil, boot, LsEntry{Path: devRoot + "/boot/halo_hd.ini.old"}) {
		t.Error("the sweep's rotation must skip default.new/default.rst and allow legacy default.bak cleanup")
	}
}

func openSessionForTest(t *testing.T, e *cmdEnv) *Session {
	t.Helper()
	s, rc := (&Ctx{Ticket: "630", Timeout: 4 * time.Second, Out: &bytes.Buffer{}, Err: &bytes.Buffer{}}).Open()
	if s == nil {
		t.Fatalf("open: %d", rc)
	}
	return s
}

func TestInstallOnlyTheRunningBuild(t *testing.T) {
	e := newInstEnv(t)
	e.build("tother", instImg(11, 1200000), "dev", false)
	code, _, errs := e.runT("install", "tother")
	if code != 2 || !strings.Contains(errs, "not-running") || !strings.Contains(errs, "xbx put") || !strings.Contains(errs, "xbx relaunch") || !strings.Contains(errs, "--unproven") {
		t.Fatalf("a build that is not running: %d %q", code, errs)
	}
	if len(e.f.files) != 4 || !e.is("default.xbe", e.old) {
		t.Fatal("the refusal must send nothing")
	}
	// the tag is right but the console draws no frames: not proven either
	e.f.freeze.Store(true)
	if code, _, errs := e.runT("install", "tnew"); code != 2 || !strings.Contains(errs, "not advancing") || len(e.f.files) != 4 {
		t.Fatalf("frozen: %d %q", code, errs)
	}
	e.f.freeze.Store(false)
	// --unproven goes on
	code, out, errs := e.runT("install", "--unproven", "tother")
	if code != 0 || !e.is("default.xbe", e.f.files["default.xbe"]) || !strings.Contains(out, "--unproven") {
		t.Fatalf("unproven: %d %q %q", code, out, errs)
	}
	// and restore --stock needs no proof
	if code, _, errs := e.runT("install", "--restore", "--stock"); code != 0 || !e.is("default.xbe", e.stock) {
		t.Fatalf("restore --stock: %d %q", code, errs)
	}
}

// Two installs in a row create no console backups, and --prev returns a clear refusal explaining backups live in builds/.
func TestInstallNoBackupsAndPrevRetired(t *testing.T) {
	e := newInstEnv(t)
	n2 := instImg(12, 1250000)
	e.build("tnew2", n2, "dev", false)
	if code, _, errs := e.runT("install", "tnew"); code != 0 {
		t.Fatalf("first: %d %q", code, errs)
	}
	e.f.tag = "tnew2"
	code, out, errs := e.runT("install", "tnew2")
	if code != 0 || !e.is("default.xbe", n2) {
		t.Fatalf("second: %d %q %q", code, out, errs)
	}
	if _, has := e.f.files[devRoot+"/boot/default.bak"]; has {
		t.Fatal("no default.bak after installs")
	}
	if _, has := e.f.files[devRoot+"/boot/default.bak2"]; has {
		t.Fatal("no default.bak2 after installs")
	}
	if code, out, _ := e.runT("install", "--show"); code != 0 || strings.Contains(out, "default.bak") || !strings.Contains(out, "build tnew2") {
		t.Fatalf("show: %q", out)
	}
	if code, _, errs := e.runT("install", "--restore", "--prev"); code != 2 || !strings.Contains(errs, "builds/") {
		t.Fatalf("--prev must refuse explaining builds/: %d %q", code, errs)
	}
	if code, _, errs := e.runT("install", "--restore", "--prev", "--stock"); code != 2 {
		t.Fatalf("--prev with --stock is a usage error: %d %q", code, errs)
	}
	if code, _, _ := e.runT("install", "--prev", "tnew"); code != 2 {
		t.Fatalf("--prev needs --restore: %d", code)
	}
	e.untouched(t)
}

// The collision path of the real rename: a cut between its two renames leaves no default.xbe, the old file at default.xbe.old, the new one staged.
func TestInstallCutBetweenTheTwoRenames(t *testing.T) {
	e := newInstEnv(t)
	e.f.midRename = func(target string) bool {
		if target == "default.xbe" {
			e.f.down.Store(true)
			return true
		}
		return false
	}
	if code, _, _ := e.runT("install", "tnew"); code != 3 {
		t.Fatalf("a cut is exit 3, got %d", code)
	}
	if _, there := e.f.files["default.xbe"]; there || !e.is(instOld, e.old) || !e.is(instNew, e.nw) {
		t.Fatal("cut state wrong: no default.xbe, old at default.xbe.old, new staged")
	}
	e.f.down.Store(false)
	e.f.midRename = nil
	if code, out, errs := e.runT("install", "tnew"); code != 0 || !e.is("default.xbe", e.nw) {
		t.Fatalf("repair: %d %q %q", code, out, errs)
	}
	// the normal rename leaves no default.xbe.old behind
	e2 := newInstEnv(t)
	if code, _, _ := e2.runT("install", "tnew"); code != 0 {
		t.Fatal("install")
	}
	if _, left := e2.f.files[instOld]; left {
		t.Fatal("a finished rename deletes default.xbe.old")
	}
}

// A FOLDER renamed onto default.xbe is refused (review item 2: xw_rename gives mode 1 for a folder source).
func TestFolderCannotBeRenamedOntoDefaultXbe(t *testing.T) {
	e := newInstEnv(t)
	e.f.files["h720dev/boot/d/x"] = []byte("x")
	s := openSessionForTest(t, e.cmdEnv)
	defer s.Close()
	if _, err := s.X.RunJob(jobRename, 1, 0, []string{"h720dev/boot/d", "default.xbe"}, s.Bulk, s.Soon()); err == nil {
		t.Fatal("a folder renamed onto default.xbe must be refused")
	}
	if !e.is("default.xbe", e.old) || string(e.f.files["h720dev/boot/d/x"]) != "x" {
		t.Fatal("the refusal changed the disk")
	}
}
