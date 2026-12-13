package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// #823: put and relaunch keep the symbols of the build they deploy under agent/syms/<tag>/, and a relaunch
// into a build without the xbx link is refused unless --no-link says a person takes over.

func TestPutKeepsSymbols(t *testing.T) {
	e := newCmdEnv(t)
	dir := t.TempDir()
	for ext, body := range map[string]string{".xbe": "xbe bytes", ".nm": "00001000 t xl_tick\n", ".map": "-- Symbols\n"} {
		if err := os.WriteFile(filepath.Join(dir, "t823"+ext), []byte(body), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	code, out, errs := e.run("put", filepath.Join(dir, "t823.xbe"), "h720dev/xbx/t823.xbe")
	if code != 0 || !strings.Contains(out, "kept the symbols of t823") {
		t.Fatalf("put: %d %q %q", code, out, errs)
	}
	for _, ext := range []string{".nm", ".map"} {
		if !exists(filepath.Join(e.agent, "syms", "t823", "t823"+ext)) {
			t.Fatalf("agent/syms/t823/t823%s was not kept", ext)
		}
	}
	if ct := loadConsoleTags()["put:h720dev/xbx/t823.xbe"]; ct.Tag != "t823" {
		t.Fatalf("the put build must be recorded as on the console (gc keeps its syms): %+v", ct)
	}
	// a file that is not a build (no symbol files anywhere) puts without a copy and without an error
	other := filepath.Join(dir, "plain.xbe")
	os.WriteFile(other, []byte("x"), 0o644)
	if code, out, errs := e.run("put", other, "h720dev/xbx/plain.xbe"); code != 0 || strings.Contains(out, "kept the symbols") {
		t.Fatalf("a non-build xbe: %d %q %q", code, out, errs)
	}
}

func TestRelaunchKeepsSymbolsAndReadsThem(t *testing.T) {
	e := newCmdEnv(t)
	cell := func(n uint32) uint32 { return fakeBase + 0x200 + n*0x40 }
	e.nm("tfake", map[string]uint32{"rl_name": cell(0), "rl_mask": cell(1), "rl_drill": cell(2), "rl_req": cell(3), "rl_st": cell(4), "rl_err": cell(4) + 4})
	e.rebooting("tfake", nil)
	e.nm("t823a", rlSyms(map[string]uint32{"xl_tick": 0x1000, "cm_on": fakeBase + 0x104}))
	e.f.onPoke = func(a uint32, d []byte) {
		if a == cell(3) && d[0] == 1 {
			go e.f.onBoot(e.f, "")
		}
	}
	e.f.files["h720dev/xbx/t823a.xbe"] = []byte("xbe")
	relaunchLocalDirs = []string{t.TempDir()}
	defer func() { relaunchLocalDirs = []string{"builds"} }()
	if code, out, errs := e.run("relaunch", "h720dev/xbx/t823a.xbe"); code != 0 || !strings.Contains(out, "relaunched") {
		t.Fatalf("relaunch: %d %q %q", code, out, errs)
	}
	// the file's name and the tag the new boot reports both have the symbols now
	for _, tag := range []string{"t823a", "tfake"} {
		if !exists(filepath.Join(e.agent, "syms", tag, tag+".nm")) {
			t.Fatalf("agent/syms/%s was not kept", tag)
		}
	}
	if ct := loadConsoleTags()["run"]; ct.Tag != "tfake" || ct.FileTag != "t823a" {
		t.Fatalf("the running build must be recorded: %+v", ct)
	}
	// builds/ is cleaned: the console's symbols still resolve from agent/syms
	os.Remove(filepath.Join(e.builds, "tfake.nm"))
	os.Remove(filepath.Join(e.builds, "t823a.nm"))
	if code, out, errs := e.run("peek", "cm_on"); code != 0 {
		t.Fatalf("peek by symbol after builds/ was cleaned: %d %q %q", code, out, errs)
	}
}

func TestRelaunchRefusesNoLink(t *testing.T) {
	e := newCmdEnv(t)
	cell := func(n uint32) uint32 { return fakeBase + 0x200 + n*0x40 }
	e.nm("tfake", map[string]uint32{"rl_name": cell(0), "rl_mask": cell(1), "rl_drill": cell(2), "rl_req": cell(3), "rl_st": cell(4), "rl_err": cell(4) + 4})
	e.rebooting("tfake", nil)
	pokes := 0
	e.f.onPoke = func(a uint32, d []byte) {
		pokes++
		if a == cell(3) && d[0] == 1 {
			go e.f.onBoot(e.f, "")
		}
	}
	relaunchLocalDirs = []string{t.TempDir()}
	defer func() { relaunchLocalDirs = []string{"builds"} }()
	e.nm("trel", rlSyms(map[string]uint32{"main_loop": 0x1000})) // a release build: symbols, no xl_tick
	e.f.files["h720dev/xbx/trel.xbe"] = []byte("xbe")
	e.f.files["h720dev/xbx/tnone.xbe"] = []byte("xbe")
	code, _, errs := e.run("relaunch", "h720dev/xbx/trel.xbe")
	if code != 2 || !strings.Contains(errs, "no-link") || !strings.Contains(errs, "silent") || pokes != 0 {
		t.Fatalf("a release target must be refused, nothing sent: %d %q pokes %d", code, errs, pokes)
	}
	if code, _, errs := e.run("relaunch", "h720dev/xbx/tnone.xbe"); code != 2 || !strings.Contains(errs, "no-link") || pokes != 0 {
		t.Fatalf("a target with no symbols to tell must be refused too: %d %q pokes %d", code, errs, pokes)
	}
	code, _, errs = e.run("relaunch", "--no-link", "h720dev/xbx/trel.xbe")
	if code != 0 || pokes == 0 || !strings.Contains(errs, "goes silent") || !strings.Contains(errs, "person restarts") {
		t.Fatalf("--no-link relaunches and says the console goes silent: %d %q pokes %d", code, errs, pokes)
	}
	// the console's own image (no XBE) has the link by being reachable: not checked
	pokes = 0
	if code, _, errs := e.run("relaunch"); code != 0 || pokes == 0 {
		t.Fatalf("a relaunch of the running image is not checked: %d %q", code, errs)
	}
}

// rlSyms is a symbol set with the relaunch request cells of the fake console plus extra symbols: a relaunched build's
// symbols become the console's (the fake reports tag tfake whatever the file is), so every target needs the cells.
func rlSyms(extra map[string]uint32) map[string]uint32 {
	cell := func(n uint32) uint32 { return fakeBase + 0x200 + n*0x40 }
	m := map[string]uint32{"rl_name": cell(0), "rl_mask": cell(1), "rl_drill": cell(2), "rl_req": cell(3), "rl_st": cell(4), "rl_err": cell(4) + 4}
	for k, v := range extra {
		m[k] = v
	}
	return m
}

// The flow after xbx install: `xbx relaunch default.xbe --tag TAG`. The file name says nothing about the build, so the
// symbols are looked up by --tag first; the refusal and the --no-link warning name the case (silent vs not known).
func TestRelaunchDefaultXbeUsesTag(t *testing.T) {
	e := newCmdEnv(t)
	cell := func(n uint32) uint32 { return fakeBase + 0x200 + n*0x40 }
	e.nm("tfake", rlSyms(nil))
	e.rebooting("tfake", nil)
	pokes := 0
	e.f.onPoke = func(a uint32, d []byte) {
		pokes++
		if a == cell(3) && d[0] == 1 {
			go e.f.onBoot(e.f, "")
		}
	}
	relaunchLocalDirs = []string{t.TempDir()}
	defer func() { relaunchLocalDirs = []string{"builds"} }()
	e.f.files["default.xbe"] = []byte("xbe")
	e.nm("tdev823", rlSyms(map[string]uint32{"xl_tick": 0x1000}))
	e.nm("tplay823", rlSyms(map[string]uint32{"main_loop": 0x1000})) // playtest: symbols without xl_tick
	if code, out, errs := e.run("relaunch", "default.xbe", "--tag", "tnone823"); code != 2 || !strings.Contains(errs, "no-link") || !strings.Contains(errs, "cannot tell") || pokes != 0 {
		t.Fatalf("a tag with no symbols anywhere cannot be told: %d %q %q", code, out, errs)
	}
	if code, _, errs := e.run("relaunch", "default.xbe", "--tag", "tplay823"); code != 2 || !strings.Contains(errs, "has no xbx link") || pokes != 0 {
		t.Fatalf("a playtest build without xl_tick is refused by its tag: %d %q", code, errs)
	}
	e.rebooting("tdev823", nil)
	if code, out, errs := e.run("relaunch", "default.xbe", "--tag", "tdev823"); code != 0 {
		t.Fatalf("default.xbe with the tag of a dev build must pass the link check: %d %q %q", code, out, errs)
	}
	if pokes == 0 {
		t.Fatal("the dev build's relaunch was never sent")
	}
	// unknown symbols with --no-link: the warning does not claim the console goes silent for sure
	if code, _, errs := e.run("relaunch", "default.xbe", "--tag", "tnone823", "--no-link"); !strings.Contains(errs, "no symbols here") || strings.Contains(errs, "goes silent after this relaunch until") && !strings.Contains(errs, "if it has none") {
		t.Fatalf("unknown-symbols --no-link warning: %d %q", code, errs)
	}
}
