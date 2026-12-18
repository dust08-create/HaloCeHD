package main

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestParseScript(t *testing.T) {
	ls, err := parseScript("# camo\n\npress A   # then look\nstep 'DOWN' --hold 4\nscene load \"a30 x\"\n")
	if err != nil {
		t.Fatal(err)
	}
	if len(ls) != 3 || strings.Join(ls[0].Args, "|") != "press|A" || ls[1].Args[1] != "DOWN" || ls[2].Args[2] != "a30 x" || ls[2].N != 5 {
		t.Fatalf("%+v", ls)
	}
	for _, bad := range []string{"run other.xbx", "press 'A"} {
		if _, err := parseScript(bad); err == nil {
			t.Errorf("%q must be refused", bad)
		}
	}
}

func writeScript(t *testing.T, body string) string {
	p := filepath.Join(t.TempDir(), "flow.xbx")
	if err := os.WriteFile(p, []byte(body), 0o644); err != nil {
		t.Fatal(err)
	}
	return p
}

func TestCmdRunLooks(t *testing.T) {
	e, fq := newQEnv(t, "", "")
	p := writeScript(t, "press A\nlook\nwait 3\nsleep 5ms\npad --ls 0,1 --for 5\nexpect map b30\nwait frame>=1\nlook half\n")
	code, out, errs := e.run("--json", "run", p, "--look-every", "5")
	if code != 0 {
		t.Fatalf("run: %d %q %q", code, out, errs)
	}
	var sum RunSummary
	if err := json.Unmarshal([]byte(out), &sum); err != nil {
		t.Fatal(err, out)
	}
	if !sum.OK || len(sum.Steps) != 8 {
		t.Fatalf("%+v", sum)
	}
	// look steps (2) plus --look-every 5 after step 5: three pictures, each with the step and the frame in its name
	if len(sum.Looks) != 3 {
		t.Fatalf("looks: %v", sum.Looks)
	}
	for i, want := range []string{"_s02_f", "_s05_f", "_s08_f"} {
		if !strings.Contains(filepath.Base(sum.Looks[i]), want) {
			t.Errorf("look %d name %s should contain %s", i, sum.Looks[i], want)
		}
		if _, err := os.Stat(sum.Looks[i]); err != nil {
			t.Errorf("look file: %v", err)
		}
	}
	pngOK(t, sum.Looks[0], 320, 180)
	pngOK(t, sum.Looks[2], 640, 360)
	if len(fq.Pads) != 2 {
		t.Fatalf("pads: %d", len(fq.Pads))
	}
	// the text summary names the paths
	code, out, _ = e.run("run", p)
	if code != 0 || !strings.Contains(out, "looks (open two or three") || strings.Count(out, ".png") < 2 {
		t.Fatalf("summary text: %d %q", code, out)
	}
}

func TestCmdRunStopsAtFailure(t *testing.T) {
	e, fq := newQEnv(t, "", "")
	p := writeScript(t, "press A\nexpect map a30\npress B\n")
	code, out, _ := e.run("--json", "run", p)
	var sum RunSummary
	json.Unmarshal([]byte(out), &sum)
	if code != 1 || sum.OK || sum.Failed != 2 || len(sum.Steps) != 2 || !strings.Contains(sum.Steps[1].Detail, "a30") || len(fq.Pads) != 1 {
		t.Fatalf("a failing step stops the run: %d %+v pads %d", code, sum, len(fq.Pads))
	}
	code, out, _ = e.run("--json", "run", p, "--keep-going")
	json.Unmarshal([]byte(out), &sum)
	if code != 1 || len(sum.Steps) != 3 {
		t.Fatalf("--keep-going runs on: %d %+v", code, sum)
	}
	if code, _, _ := e.run("run", filepath.Join(t.TempDir(), "none.xbx")); code != 2 {
		t.Fatalf("a missing script is refused: %d", code)
	}
	if code, _, _ := e.run("run", writeScript(t, "# nothing\n")); code != 2 {
		t.Fatalf("an empty script is refused")
	}
}

func TestCmdReplayLooksEveryStep(t *testing.T) {
	e, _ := newQEnv(t, "", "")
	p := writeScript(t, "press A\npad --ls 0,1 --for 4\n")
	code, out, errs := e.run("--json", "replay", p)
	var sum RunSummary
	json.Unmarshal([]byte(out), &sum)
	if code != 0 || len(sum.Looks) != 2 {
		t.Fatalf("replay looks after every step: %d %v %q", code, sum.Looks, errs)
	}
}

func TestShippedCamoScriptParses(t *testing.T) {
	p, err := repoFile("tools/xbx/scripts/camo.xbx")
	if err != nil {
		t.Fatal(err)
	}
	b, _ := os.ReadFile(p)
	ls, err := parseScript(string(b))
	if err != nil || len(ls) < 6 {
		t.Fatalf("%v %d", err, len(ls))
	}
	for _, l := range ls {
		switch l.Args[0] {
		case "look", "wait", "sleep", "expect":
		default:
			if registry[l.Args[0]] == nil && registry[l.Args[0]+" "+l.Args[1]] == nil {
				t.Errorf("line %d: %q is not a command", l.N, l.Text)
			}
		}
	}
}

// ---- help

func TestHelpSurface(t *testing.T) {
	var o, er bytes.Buffer
	if code := realMain([]string{"help"}, &o, &er); code != 0 {
		t.Fatalf("%d %q", code, er.String())
	}
	out := o.String()
	for _, g := range []string{"seat", "link and status", "memory and toggles", "files and deploy", "input and pictures", "scenes and maps", "scripts", "how to verify things"} {
		if !strings.Contains(out, g) {
			t.Errorf("group %q missing", g)
		}
	}
	inGroup := map[string]bool{}
	for _, line := range strings.Split(surfaceGroups, "\n") {
		_, cmds, _ := strings.Cut(line, "|")
		for _, c := range strings.Split(cmds, ",") {
			inGroup[c] = true
			if registry[c] == nil && c != "link hello" && c != "link probe" {
				t.Errorf("group names %q, which is not a command", c)
			}
		}
	}
	for _, mine := range []string{"press", "pad", "shot", "step", "run", "replay", "scene ls", "scene load", "scene save", "map", "menu", "toggle", "status"} {
		if !inGroup[mine] {
			t.Errorf("%s is not in a help group", mine)
		}
		if !strings.Contains(out, "  "+mine+" ") {
			t.Errorf("%s is not in the help output", mine)
		}
	}
	if n := strings.Count(out, "\n"); n > 98 { // #858 added writes (limit 98); #857 added saves; #793 added install; #764 added relaunch; #761 added prof; #651 added the outputs and cleanup group and paragraph; #673 the three dump readers; #682 the bundle commands; #678 the three recover commands
		t.Errorf("the help is %d lines: it must stay one screen-ish", n)
	}
	if !strings.Contains(out, "scene save") || !strings.Contains(out, "xbx status --screen") {
		t.Error("the how-to-verify section is missing")
	}
	// the old --help and a bare xbx print the same surface
	var o2 bytes.Buffer
	realMain(nil, &o2, &er)
	if o2.String() != out {
		t.Error("xbx with no arguments must print the same surface as xbx help")
	}
	// help of one command still works
	o.Reset()
	if code := realMain([]string{"help", "step"}, &o, &er); code != 0 || !strings.Contains(o.String(), "Usage:") {
		t.Fatalf("help step: %d %q", code, o.String())
	}
}

func TestHelpPlay(t *testing.T) {
	var o, er bytes.Buffer
	if code := realMain([]string{"help", "play"}, &o, &er); code != 0 {
		t.Fatalf("%d %q", code, er.String())
	}
	out := o.String()
	for _, want := range []string{"left stick", "right stick", "RT", "LT", "JUMP", "MELEE", "BLACK", "WHITE", "L3", "R3", "pad --ls", "toggle god", "scene save", "xbx map"} {
		if !strings.Contains(out, want) {
			t.Errorf("the play card lacks %q", want)
		}
	}
	if strings.Contains(out, "**") || strings.Contains(out, "play-card") {
		t.Error("markdown markers leaked into the card")
	}
	if _, err := extractPlayCard("nothing"); err == nil {
		t.Error("a doc without the card is an error")
	}
}
