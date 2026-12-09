package main

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"testing"
)

// Review fix round of #632 (D-proc-157): the tests run the real commands over the fake console.

// the boot note reaches --json (Emit, Fail, Refuse) and the MCP reply
func TestBootNoteInJSONAndMCP(t *testing.T) {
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
	// through the MCP path: the text block of a tool reply carries it
	writeBootLast(0x1111)
	c := startMCP(t, e)
	r := c.call("tools/call", map[string]any{"name": "status", "arguments": map[string]any{}})
	txt := r["result"].(map[string]any)["content"].([]any)[0].(map[string]any)["text"].(string)
	if !strings.Contains(txt, `"boot_note"`) || !strings.Contains(txt, `"ticket":"630"`) {
		t.Fatalf("MCP reply lacks boot_note or the ticket: %s", txt)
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

func TestDeployKeepsSymbols(t *testing.T) {
	e := newCmdEnv(t)
	e.image("t632sym", 7, "ptagent", true)
	if _, err := resolveImage("t632sym", false); err != nil {
		t.Fatal(err)
	}
	if _, err := deployKeepSymbols("t632sym", "t632sym", false); err != nil {
		t.Fatal(err)
	}
	kept := filepath.Join(e.agent, "syms", "t632sym", "t632sym.nm")
	if _, err := os.Stat(kept); err != nil {
		t.Fatalf("the symbols were not kept: %v", err)
	}
	os.Remove(filepath.Join(e.builds, "t632sym.nm")) // builds/ cleaned: the kept copy still decodes
	if st, err := loadSymTab("t632sym"); err != nil || len(st.Syms) == 0 {
		t.Fatalf("symtab from the kept copy: %v", err)
	}
	e.image("t632none", 8, "ptagent", true)
	os.Remove(filepath.Join(e.builds, "t632none.nm"))
	// good set (a rollback) resolves a symbol-less image; only the deploy refuses it, unless --no-symbols
	if _, err := resolveImage("t632none", false); err != nil {
		t.Fatalf("good set must work without symbols: %v", err)
	}
	if _, err := deployKeepSymbols("t632none", "t632none", false); err == nil || !strings.Contains(err.Error(), ".nm") {
		t.Fatalf("a deploy without .nm and .map must be refused: %v", err)
	}
	if warn, err := deployKeepSymbols("t632none", "t632none", true); err != nil || !strings.Contains(warn, "cannot be decoded") {
		t.Fatalf("--no-symbols must warn and go on: %q %v", warn, err)
	}
}

func TestMCPNeedsTicketAndNamesIt(t *testing.T) {
	e, _ := newQEnv(t, "", "")
	m := &mcpServer{c: &Ctx{}}
	if m.ticket() != "" { // the seat in the env is held by ticket 630: it must not be borrowed
		t.Fatalf("no fallback to the seat holder, got %q", m.ticket())
	}
	var o, er bytes.Buffer
	if code := realMain([]string{"mcp"}, &o, &er); code != 2 || !strings.Contains(er.String(), "ticket") {
		t.Fatalf("mcp without a ticket: %d %q", code, er.String())
	}
	c := startMCP(t, e)
	r := c.call("tools/call", map[string]any{"name": "toggle", "arguments": map[string]any{"name": "nope", "action": "on"}})
	if txt := r["result"].(map[string]any)["content"].([]any)[0].(map[string]any)["text"].(string); !strings.Contains(txt, "ticket 630") {
		t.Fatalf("an error reply names the ticket: %q", txt)
	}
}

func TestMCPArgumentValidation(t *testing.T) {
	e, fq := newQEnv(t, "", "")
	c := startMCP(t, e)
	bad := []struct {
		tool string
		args map[string]any
	}{
		{"press", map[string]any{"buttons": "-x"}},
		{"press", map[string]any{"buttons": "A --json"}},
		{"press", map[string]any{"buttons": "FLY"}},
		{"step", map[string]any{"buttons": "A+NOPE"}},
		{"toggle", map[string]any{"name": "--json", "action": "on"}},
		{"toggle", map[string]any{"name": "god", "action": "maybe"}},
		{"scene", map[string]any{"action": "load", "name": "../x"}},
		{"scene", map[string]any{"action": "save", "name": "a30_x", "note": "--json"}},
		{"map", map[string]any{"level": "-a30"}},
		{"menu", map[string]any{"route": "--help"}},
		{"hold", map[string]any{"frames": 5, "ls": "9,9"}},
	}
	for _, b := range bad {
		r := c.call("tools/call", map[string]any{"name": b.tool, "arguments": b.args})
		if r["result"].(map[string]any)["isError"] != true {
			t.Errorf("%s %v must be rejected: %v", b.tool, b.args, r)
		}
	}
	if len(fq.Pads) != 0 || len(fq.Scenes) != 0 {
		t.Errorf("a rejected call sent something: pads %d scenes %d", len(fq.Pads), len(fq.Scenes))
	}
	if err := checkMCPArgs("press", map[string]any{"buttons": "DOWN a+x LT"}); err != nil {
		t.Errorf("valid buttons rejected: %v", err)
	}
}

func TestMcpJSONPathForm(t *testing.T) {
	p, err := repoFile(".mcp.json")
	if err != nil {
		t.Fatal(err)
	}
	b, _ := os.ReadFile(p)
	var cfg struct {
		McpServers map[string]struct {
			Command string            `json:"command"`
			Args    []string          `json:"args"`
			Env     map[string]string `json:"env"`
		} `json:"mcpServers"`
	}
	if err := json.Unmarshal(b, &cfg); err != nil {
		t.Fatal(err)
	}
	x, ok := cfg.McpServers["xbx"]
	if !ok || len(x.Args) != 1 || x.Args[0] != "mcp" {
		t.Fatalf("xbx server: %+v", x)
	}
	// from the HaloCeHD checkout the default is the sibling toolchain folder; XBX_EXE overrides it
	if !regexp.MustCompile(`^\$\{XBX_EXE:-\.\./toolchain/bin/xbx\.exe\}$`).MatchString(x.Command) {
		t.Errorf("command %q: want ${XBX_EXE:-../toolchain/bin/xbx.exe}", x.Command)
	}
	if strings.Contains(x.Command, ":\\") || strings.Contains(x.Command, "/Users/") {
		t.Errorf("no absolute user path in .mcp.json: %q", x.Command)
	}
	if !strings.Contains(x.Env["XBX_TICKET"], "XBX_TICKET") {
		t.Errorf("the ticket must be passed on to the server: %v", x.Env)
	}
	doc, _ := repoFile("docs/modules/tooling.md")
	d, _ := os.ReadFile(doc)
	if !strings.Contains(string(d), "XBX_EXE") {
		t.Error("tooling.md must document XBX_EXE for worktrees")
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
	p := writeScript(t, "wait 200\n")
	if code, out, errs := e.run("run", p); code != 0 {
		t.Fatalf("wait 200: %d %q %q", code, out, errs)
	}
	// the fake console advances 7 Presents per status; a frozen console must keep wait N waiting
	e.f.freeze.Store(true)
	code, _, _ := e.run("--timeout", "1s", "run", writeScript(t, "wait 50\n"))
	if code == 0 {
		t.Fatal("a console whose frames stand still must not satisfy wait N")
	}
}
