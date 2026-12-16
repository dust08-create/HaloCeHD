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
	if !e.is("default.xbe", e.nw) || !e.is(instBak, e.old) {
		t.Fatal("default.xbe must be the new build and default.bak the old one")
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
	if !e.is(instBak, e.old) {
		t.Fatal("an install that has nothing to do must not touch the backup")
	}
	// show
	if code, out, _ := e.runT("install", "--show"); code != 0 || !strings.Contains(out, "build tnew") {
		t.Fatalf("show: %d %q", code, out)
	}
	// restore: the old build is back, the backup stays
	code, out, errs = e.runT("install", "--restore")
	if code != 0 || !e.is("default.xbe", e.old) || !e.is(instBak, e.old) {
		t.Fatalf("restore: %d %q %q", code, out, errs)
	}
	if code, out, _ := e.runT("install", "--restore"); code != 0 || !strings.Contains(out, "already") {
		t.Fatalf("second restore: %d %q", code, out)
	}
	e.untouched(t)
}

func TestInstallKeepsAModBackupWhenCurrentIsStock(t *testing.T) {
	e := newInstEnv(t)
	mod := instImg(9, 1150000)
	e.f.files["default.xbe"] = append([]byte(nil), e.stock...)
	e.f.files[instBak] = mod
	code, out, errs := e.runT("install", "tnew")
	if code != 0 || !e.is("default.xbe", e.nw) {
		t.Fatalf("install: %d %q %q", code, out, errs)
	}
	if !e.is(instBak, mod) || !strings.Contains(out, "KEPT") {
		t.Fatalf("the mod backup must stay, and the report must say so: %q", out)
	}
	// a stock default.xbe and NO backup: the stock file becomes the backup
	e2 := newInstEnv(t)
	e2.f.files["default.xbe"] = append([]byte(nil), e2.stock...)
	if code, out, _ := e2.runT("install", "tnew"); code != 0 || !e2.is(instBak, e2.stock) {
		t.Fatalf("stock as the first backup: %d %q", code, out)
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
	if code, _, _ := e.runT("install", "--restore"); code != 2 {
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
	if code, _, errs := e.runT("install", "tnew"); code != 0 || !e.is("default.xbe", e.nw) || !e.is(instBak, e.old) {
		t.Fatalf("after the refusal the same command finishes: %d %q", code, errs)
	}
}

// Every interrupted state: set the disk as the cut left it, run the command again, and it must end in the installed state.
func TestInstallRepairsEveryCutState(t *testing.T) {
	type st struct {
		name  string
		setup func(e *instEnv)
		bak   func(e *instEnv) []byte // what the backup holds at the end
	}
	oldBak := func(e *instEnv) []byte { return e.old }
	for _, c := range []st{
		{"cut during the upload: a partial staging file", func(e *instEnv) { e.f.files[instNew] = e.nw[:5000] }, oldBak},
		{"cut during the upload: only the .tmp is left", func(e *instEnv) { e.f.files[instNew+".tmp"] = e.nw[:5000] }, oldBak},
		{"after the upload, before the backup", func(e *instEnv) { e.f.files[instNew] = e.nw }, oldBak},
		{"during the backup copy: a .tmp and an older backup", func(e *instEnv) {
			e.f.files[instNew] = e.nw
			e.f.files[instBak] = instImg(9, 1000000)
			e.f.files[instBak+".tmp"] = e.old[:100]
		}, oldBak},
		{"after the backup, before the rename", func(e *instEnv) { e.f.files[instNew] = e.nw; e.f.files[instBak] = e.old }, oldBak},
		{"inside the rename: default.xbe missing, the old one at default.xbe.old", func(e *instEnv) {
			e.f.files[instNew] = e.nw
			e.f.files[instBak] = e.old
			e.f.files[instOld] = e.old
			delete(e.f.files, "default.xbe")
		}, oldBak},
		{"inside the rename, and the staging file is gone too", func(e *instEnv) {
			e.f.files[instBak] = e.old
			delete(e.f.files, "default.xbe")
		}, oldBak},
		{"after the rename, the old file not yet deleted", func(e *instEnv) {
			e.f.files["default.xbe"] = e.nw
			e.f.files[instBak] = e.old
			e.f.files[instOld] = e.old
		}, oldBak},
	} {
		t.Run(c.name, func(t *testing.T) {
			e := newInstEnv(t)
			c.setup(e)
			code, out, errs := e.runT("install", "tnew")
			if code != 0 || !e.is("default.xbe", e.nw) {
				t.Fatalf("%d %q %q", code, out, errs)
			}
			if !e.is(instBak, c.bak(e)) {
				t.Fatal("the backup is not what it should be")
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
	if _, there := e.f.files["default.xbe"]; there || !e.is(instOld, e.old) || !e.is(instNew, e.nw) || !e.is(instBak, e.old) {
		t.Fatal("the disk must be: no default.xbe, the old file at default.xbe.old, the new staged, the backup there")
	}
	e.f.renameFail = nil
	if code, out, errs := e.runT("install", "tnew"); code != 0 || !e.is("default.xbe", e.nw) {
		t.Fatalf("repair: %d %q %q", code, out, errs)
	}
	// and a restore from the same state, when there is no new build to hand
	e2 := newInstEnv(t)
	e2.f.files[instBak] = e2.old
	delete(e2.f.files, "default.xbe")
	if code, out, errs := e2.runT("install", "--restore"); code != 0 || !e2.is("default.xbe", e2.old) {
		t.Fatalf("restore with no default.xbe: %d %q %q", code, out, errs)
	}
	// no backup and no default.xbe: refuse, and --stock is the way out
	e3 := newInstEnv(t)
	delete(e3.f.files, "default.xbe")
	if code, _, errs := e3.runT("install", "--restore"); code != 2 || !strings.Contains(errs, "--stock") {
		t.Fatalf("no backup: %d %q", code, errs)
	}
	if code, out, errs := e3.runT("install", "--restore", "--stock"); code != 0 || !e3.is("default.xbe", e3.stock) {
		t.Fatalf("stock: %d %q %q", code, out, errs)
	}
	e3.untouched(t)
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
			if !e.is(instBak, e.old) {
				t.Fatal("the backup must be the old build")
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
	if err := s.Rename("default.xbe", instBak, s.Soon()); err == nil {
		t.Fatal("a rename FROM default.xbe must stay refused")
	}
	if err := s.Rename(instBak, "default.xbe_orig", s.Soon()); err == nil {
		t.Fatal("a rename onto another default* name must stay refused")
	}
	if !e.is("default.xbe", e.old) || !e.is("default.xbe_orig", e.stock) {
		t.Fatal("the refusals changed a file")
	}
}

func TestInstallKeptFilesAreNeverRotated(t *testing.T) {
	t.Parallel()
	for _, n := range []string{instNew, instBak, instBak2, instRst, "H720DEV/boot/Default.BAK"} {
		if !instKept(n) {
			t.Errorf("%s must be kept", n)
		}
	}
	if instKept(devRoot+"/boot/halo_hd.ini.old") || instKept(devRoot+"/xbx/default.bak") {
		t.Error("only the three install files under boot are kept")
	}
	boot, _ := devFolder("boot")
	if !sceneProtected(nil, boot, LsEntry{Path: instBak}) || sceneProtected(nil, boot, LsEntry{Path: devRoot + "/boot/halo_hd.ini.old"}) {
		t.Error("the sweep's rotation must skip default.bak and only it")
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
	// and restore needs no proof
	if code, _, errs := e.runT("install", "--restore"); code != 0 || !e.is("default.xbe", e.old) {
		t.Fatalf("restore: %d %q", code, errs)
	}
}

// Two installs in a row, then both restores: default.bak2 keeps the build before the last backup.
func TestInstallTwoBackupsAndBothRestores(t *testing.T) {
	e := newInstEnv(t)
	n2 := instImg(12, 1250000)
	e.build("tnew2", n2, "dev", false)
	if code, _, errs := e.runT("install", "tnew"); code != 0 {
		t.Fatalf("first: %d %q", code, errs)
	}
	if _, has := e.f.files[instBak2]; has {
		t.Fatal("no second backup after the first install")
	}
	e.f.tag = "tnew2"
	code, out, errs := e.runT("install", "tnew2")
	if code != 0 || !e.is("default.xbe", n2) || !e.is(instBak, e.nw) || !e.is(instBak2, e.old) {
		t.Fatalf("second: %d %q %q", code, out, errs)
	}
	if code, out, _ := e.runT("install", "--show"); code != 0 || !strings.Contains(out, "default.bak2") || !strings.Contains(out, "build tnew2") {
		t.Fatalf("show: %q", out)
	}
	if code, _, errs := e.runT("install", "--restore"); code != 0 || !e.is("default.xbe", e.nw) || !e.is(instBak, e.nw) || !e.is(instBak2, e.old) {
		t.Fatalf("restore: %d %q", code, errs)
	}
	if code, _, errs := e.runT("install", "--restore", "--prev"); code != 0 || !e.is("default.xbe", e.old) || !e.is(instBak, e.nw) || !e.is(instBak2, e.old) {
		t.Fatalf("restore --prev: %d %q", code, errs)
	}
	if code, _, errs := e.runT("install", "--restore", "--prev", "--stock"); code != 2 {
		t.Fatalf("--prev with --stock is a usage error: %d %q", code, errs)
	}
	if code, _, _ := e.runT("install", "--prev", "tnew"); code != 2 {
		t.Fatalf("--prev needs --restore: %d", code)
	}
	e.untouched(t)
	// no second backup yet: --prev refuses and says what is missing
	e2 := newInstEnv(t)
	if code, _, errs := e2.runT("install", "--restore", "--prev"); code != 2 || !strings.Contains(errs, "default.bak2") {
		t.Fatalf("no bak2: %d %q", code, errs)
	}
	// a cut after default.bak moved to default.bak2 and before the new default.bak exists: the next call does not shift again
	e3 := newInstEnv(t)
	prev := instImg(13, 1000000)
	e3.f.files[instBak2] = prev
	e3.f.files[instNew] = e3.nw
	if code, _, errs := e3.runT("install", "tnew"); code != 0 || !e3.is(instBak, e3.old) || !e3.is(instBak2, prev) || !e3.is("default.xbe", e3.nw) {
		t.Fatalf("cut after the shift: %d %q", code, errs)
	}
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
	if _, there := e.f.files["default.xbe"]; there || !e.is(instOld, e.old) || !e.is(instNew, e.nw) || !e.is(instBak, e.old) {
		t.Fatal("cut state wrong: no default.xbe, old at default.xbe.old, new staged, backup made")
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
