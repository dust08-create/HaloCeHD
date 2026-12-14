package main

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// Review fix round of #632 (D-proc-157): the tests run the real commands over the fake console.

// the boot note reaches --json (Emit, Fail, Refuse)
func TestBootNoteInJSON(t *testing.T) {
	e, _ := newQEnv(t, "", "")
	e.f.mapName = "a30"
	writeBootLast(0x1111) // xbx last saw another boot: the console restarted since
	_, out, _ := e.run("--json", "status")
	var res map[string]any
	if err := json.Unmarshal([]byte(out), &res); err != nil || res["boot_note"] == nil {
		t.Fatalf("Emit: no boot_note in %q (%v)", out, err)
	}
	writeBootLast(0x1111)
	_, out, _ = e.run("--json", "ram", "0x10000", "0") // refused after the session opened
	res = nil
	json.Unmarshal([]byte(out), &res)
	if res["refused"] == nil && res["error"] == nil {
		t.Fatalf("expected a refusal or failure: %q", out)
	}
	// Refuse and Fail directly (the code paths every command shares)
	for name, f := range map[string]func(c *Ctx) int{
		"Refuse": func(c *Ctx) int { return c.Refuse("x", "no", nil) },
		"Fail":   func(c *Ctx) int { return c.Fail("bad") },
	} {
		var b bytes.Buffer
		c := &Ctx{JSON: true, Out: &b, Err: &b, BootNote: "the console restarted"}
		f(c)
		var m map[string]any
		if err := json.Unmarshal(b.Bytes(), &m); err != nil || m["boot_note"] != "the console restarted" {
			t.Errorf("%s: %q (%v)", name, b.String(), err)
		}
	}
}

func TestCrashIsItsOwnSignal(t *testing.T) {
	var b bytes.Buffer
	c := &Ctx{JSON: true, Out: &b, Err: &b}
	code := c.Fatal(nil, &CrashedErr{Was: 1, Now: 2, During: "the test"})
	var m map[string]any
	json.Unmarshal(b.Bytes(), &m)
	if code != ExitCrashed || ExitCrashed != 4 || m["crashed"] != true {
		t.Fatalf("code %d json %q", code, b.String())
	}
	var o, er bytes.Buffer
	realMain([]string{"help"}, &o, &er)
	if !strings.Contains(o.String(), "4 the game CRASHED") {
		t.Error("help must document exit code 4")
	}
	if !strings.Contains((&MenuFail{Route: "r", Step: 1, Want: "a", Found: "b", Why: "not on the screen the step starts from"}).Error(), "Next:") ||
		!strings.Contains((&MenuFail{Route: "r", Step: 1, Want: "a", Found: "b", Why: "the screen did not change as expected after the press"}).Error(), "Next:") {
		t.Error("a menu failure names its next action")
	}
}

func TestStaleStart(t *testing.T) {
	lv := []string{"a10", "a30", "a50", "b30"}
	// asked for a50 from a10 (2 RIGHT) but ended in b30: the carousel opened on a30
	if got := staleStart(lv, "b30", []string{"RIGHT", "RIGHT"}); got != "a30" {
		t.Errorf("got %q", got)
	}
	// wraps: one LEFT from a10 would be b30; ended in a50 -> opened on b30
	if got := staleStart(lv, "a50", []string{"LEFT"}); got != "b30" {
		t.Errorf("got %q", got)
	}
	if staleStart(lv, "ui", nil) != "" {
		t.Error("not a level: no guess")
	}
}

func TestMapUIRefusedBeforeOpen(t *testing.T) {
	e, _ := newQEnv(t, "", "")
	e.seat(false) // no seat: an Open would refuse for that; the ui refusal must come first and say why
	code, _, errs := e.run("map", "ui")
	if code != 2 || !strings.Contains(errs, "no-ui-load") {
		t.Fatalf("%d %q", code, errs)
	}
	if _, err := os.Stat(filepath.Join(os.Getenv("XBX_AGENT"), seatFile)); err == nil {
		t.Error("a refused map ui must not create or renew the seat")
	}
}

func TestSceneRowsNoTestRows(t *testing.T) {
	rows, err := loadDataTSV("scenes.tsv")
	if err != nil {
		t.Fatal(err)
	}
	for _, r := range rows {
		if strings.Contains(r["name"], "_test") || strings.Contains(r["name"], "mcp_spot") || strings.Contains(r["name"], "script_walk") {
			t.Errorf("test row %q in the tracked scenes.tsv", r["name"])
		}
	}
}

func TestSceneLocalMerge(t *testing.T) {
	newQEnv(t, "", "")
	if err := saveLocalScenes([]SceneRow{{"a30_local", "a30", `levels\a30\a30`, "1", "mine"}}); err != nil {
		t.Fatal(err)
	}
	rows, err := loadScenes()
	if err != nil {
		t.Fatal(err)
	}
	if _, ok := findScene(rows, "a30_local"); !ok {
		t.Error("the local row is not merged")
	}
	if _, ok := findScene(rows, "a30_sun"); !ok {
		t.Error("the tracked rows are lost")
	}
}

func TestRebootDoesNotLookLikeACrash(t *testing.T) {
	e, _ := newQEnv(t, "", "")
	writeBootLast(e.f.boot)
	if code, _, errs := e.run("reboot"); code != 0 {
		t.Fatalf("reboot: %d %q", code, errs)
	}
	if readBootLast() != 0 {
		t.Fatal("reboot must clear the remembered boot id so the next command is not told about a crash")
	}
	e.f.boot++ // the console is up as a new boot
	_, out, errs := e.run("--json", "status")
	if strings.Contains(out, "boot_note") || strings.Contains(errs, "restarted") {
		t.Fatalf("a deliberate reboot was reported as a crash: %q %q", out, errs)
	}
}

// `wait N` in a script counts the console's frames (Presents), not PC time.
func TestScriptWaitCountsConsoleFrames(t *testing.T) {
	e, _ := newQEnv(t, "", "")
	p := writeScript(t, "wait 70\n")
	if code, out, errs := e.run("run", p); code != 0 {
		t.Fatalf("wait 70: %d %q %q", code, out, errs)
	}
	// the fake console advances 7 Presents per status; a frozen console must keep wait N waiting
	e.f.freeze.Store(true)
	waitFramesSlack = 0
	defer func() { waitFramesSlack = 20 * time.Second }()
	code, _, _ := e.run("--timeout", "300ms", "run", writeScript(t, "wait 20\n"))
	if code == 0 {
		t.Fatal("a console whose frames stand still must not satisfy wait N")
	}
}
