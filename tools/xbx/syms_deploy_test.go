package main

import (
	"maps"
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
	e.prints(0, "kept the symbols of t823", "put", filepath.Join(dir, "t823.xbe"), "h720dev/xbx/t823.xbe")
	for _, ext := range []string{".nm", ".map"} {
		if !exists(filepath.Join(e.agent, "syms", "t823", "t823"+ext)) {
			t.Fatalf("agent/syms/t823/t823%s was not kept", ext)
		}
	}
	if ct := loadConsoleTags()["put:h720dev/xbx/t823.xbe"]; ct.Tag != "t823" {
		t.Fatalf("the put build must be recorded as on the console (gc keeps its syms): %+v", ct)
	}
	// a file that is not a build (no symbol files anywhere) puts without a copy and without an error
	if out := e.prints(0, "", "put", locFile(t, "plain.xbe", []byte("x")), "h720dev/xbx/plain.xbe"); strings.Contains(out, "kept the symbols") {
		t.Fatalf("a non-build xbe: %q", out)
	}
}

func TestRelaunchKeepsSymbolsAndReadsThem(t *testing.T) {
	e, _ := relaunchEnv(t)
	e.nm("t823a", rlSyms(map[string]uint32{"xl_tick": 0x1000, "cm_on": fakeBase + 0x104}))
	e.store("h720dev/xbx/t823a.xbe")
	e.prints(0, "relaunched", "relaunch", "h720dev/xbx/t823a.xbe")
	// the file's name and the tag the new boot reports both have the symbols now
	for _, tag := range []string{"t823a", "tfake"} {
		if !exists(filepath.Join(e.agent, "syms", tag, tag+".nm")) {
			t.Fatalf("agent/syms/%s was not kept", tag)
		}
		os.Remove(filepath.Join(e.builds, tag+".nm"))
	}
	if ct := loadConsoleTags()["run"]; ct.Tag != "tfake" || ct.FileTag != "t823a" {
		t.Fatalf("the running build must be recorded: %+v", ct)
	}
	e.prints(0, "", "peek", "cm_on") // builds/ is cleaned: the console's symbols still resolve from agent/syms
}

func TestRelaunchRefusesNoLink(t *testing.T) {
	e, pokes := relaunchEnv(t)
	e.nm("trel", rlSyms(map[string]uint32{"main_loop": 0x1000})) // a release build: symbols, no xl_tick
	e.store("h720dev/xbx/trel.xbe", "h720dev/xbx/tnone.xbe")
	e.warns(2, "no-link|silent", "relaunch", "h720dev/xbx/trel.xbe")
	e.warns(2, "no-link", "relaunch", "h720dev/xbx/tnone.xbe") // no symbols to tell
	if len(*pokes) != 0 {
		t.Fatalf("a refused target sends nothing: pokes %x", *pokes)
	}
	e.warns(0, "goes silent|person restarts", "relaunch", "--no-link", "h720dev/xbx/trel.xbe")
	n := len(*pokes)
	e.warns(0, "", "relaunch") // the console's own image (no XBE) has the link by being reachable: not checked
	if n == 0 || len(*pokes) == n {
		t.Fatalf("both relaunches poke the console: %d, then %d", n, len(*pokes))
	}
}

// rlSyms is a symbol set with the relaunch request cells of the fake console plus extra symbols: a relaunched build's
// symbols become the console's (the fake reports tag tfake whatever the file is), so every target needs the cells.
func rlSyms(extra map[string]uint32) map[string]uint32 {
	m := map[string]uint32{"rl_name": rlCell(0), "rl_mask": rlCell(1), "rl_drill": rlCell(2), "rl_req": rlCell(3), "rl_st": rlCell(4), "rl_err": rlCell(4) + 4}
	maps.Copy(m, extra)
	return m
}

// The flow after xbx install: `xbx relaunch default.xbe --tag TAG`. The file name says nothing about the build, so the
// symbols are looked up by --tag first; the refusal and the --no-link warning name the case (silent vs not known).
func TestRelaunchDefaultXbeUsesTag(t *testing.T) {
	e, pokes := relaunchEnv(t)
	e.store("default.xbe")
	e.nm("tdev823", rlSyms(map[string]uint32{"xl_tick": 0x1000}))
	e.nm("tplay823", rlSyms(map[string]uint32{"main_loop": 0x1000})) // playtest: symbols without xl_tick
	e.warns(2, "no-link|cannot tell", "relaunch", "default.xbe", "--tag", "tnone823")
	e.warns(2, "has no xbx link", "relaunch", "default.xbe", "--tag", "tplay823")
	if len(*pokes) != 0 {
		t.Fatalf("a refused tag sends nothing: pokes %x", *pokes)
	}
	e.rebooting("tdev823", nil)
	e.prints(0, "", "relaunch", "default.xbe", "--tag", "tdev823")
	if len(*pokes) == 0 {
		t.Fatal("the dev build's relaunch was never sent")
	}
	// unknown symbols with --no-link: the warning does not claim the console goes silent for sure
	if code, _, errs := e.run("relaunch", "default.xbe", "--tag", "tnone823", "--no-link"); !strings.Contains(errs, "no symbols here") || strings.Contains(errs, "goes silent after this relaunch until") && !strings.Contains(errs, "if it has none") {
		t.Fatalf("unknown-symbols --no-link warning: %d %q", code, errs)
	}
}
