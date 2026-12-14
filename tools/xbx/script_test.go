package main

import (
	"bufio"
	"bytes"
	"encoding/base64"
	"encoding/json"
	"image"
	"image/png"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestParseScript(t *testing.T) {
	ls, err := parseScript("# camo\n\npress A   # then look\nstep 'DOWN' --hold 4\nscene load \"a30 x\"\n")
	if err != nil {
		t.Fatal(err)
	}
	if len(ls) != 3 || strings.Join(ls[0].Args, "|") != "press|A" || ls[1].Args[1] != "DOWN" || ls[2].Args[2] != "a30 x" || ls[2].N != 5 {
		t.Fatalf("%+v", ls)
	}
	for _, bad := range []string{"run other.xbx", "mcp", "press 'A"} {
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
	for _, g := range []string{"seat", "link and status", "memory and toggles", "files and deploy", "input and pictures", "scenes and maps", "scripts", "mcp", "how to verify things"} {
		if !strings.Contains(out, g) {
			t.Errorf("group %q missing", g)
		}
	}
	inGroup := map[string]bool{}
	for _, g := range surfaceGroups {
		for _, c := range g.Cmds {
			inGroup[c] = true
			if registry[c] == nil && c != "link hello" && c != "link probe" {
				t.Errorf("group names %q, which is not a command", c)
			}
		}
	}
	for _, mine := range []string{"press", "pad", "shot", "step", "run", "replay", "scene ls", "scene load", "scene save", "map", "menu", "mcp", "toggle", "status"} {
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

// ---- mcp

type mcpClient struct {
	t   *testing.T
	in  io.WriteCloser
	out *bufio.Reader
	id  int
}

func startMCP(t *testing.T, e *cmdEnv) *mcpClient {
	t.Helper()
	ir, iw := io.Pipe()
	or, ow := io.Pipe()
	m := &mcpServer{c: &Ctx{Ticket: "630", Timeout: 4 * time.Second}, tools: mcpTools("PLAYCARD"), card: "PLAYCARD", out: ow}
	done := make(chan struct{})
	go func() { m.serve(ir); ow.Close(); close(done) }()
	t.Cleanup(func() { iw.Close(); <-done })
	return &mcpClient{t: t, in: iw, out: bufio.NewReader(or)}
}

func (c *mcpClient) call(method string, params any) map[string]any {
	c.t.Helper()
	c.id++
	b, _ := json.Marshal(map[string]any{"jsonrpc": "2.0", "id": c.id, "method": method, "params": params})
	c.in.Write(append(b, '\n'))
	line, err := c.out.ReadBytes('\n')
	if err != nil {
		c.t.Fatal(err)
	}
	var r map[string]any
	if err := json.Unmarshal(line, &r); err != nil {
		c.t.Fatalf("%v: %q", err, line)
	}
	if int(r["id"].(float64)) != c.id {
		c.t.Fatalf("reply id %v for request %d", r["id"], c.id)
	}
	return r
}

func TestMCPProtocol(t *testing.T) {
	e, fq := newQEnv(t, "", "")
	c := startMCP(t, e)
	r := c.call("initialize", map[string]any{"protocolVersion": "2025-03-26", "capabilities": map[string]any{}, "clientInfo": map[string]any{"name": "t", "version": "1"}})
	res := r["result"].(map[string]any)
	if res["protocolVersion"] != "2025-03-26" || res["serverInfo"].(map[string]any)["name"] != "xbx" || !strings.Contains(res["instructions"].(string), "PLAYCARD") {
		t.Fatalf("initialize: %v", res)
	}
	if _, ok := res["capabilities"].(map[string]any)["tools"]; !ok {
		t.Fatal("the server must announce tools")
	}
	// a notification gets no reply: the next reply must be for the next request
	c.in.Write([]byte(`{"jsonrpc":"2.0","method":"notifications/initialized"}` + "\n"))
	if r := c.call("ping", nil); r["error"] != nil {
		t.Fatalf("ping: %v", r)
	}
	r = c.call("tools/list", nil)
	var names []string
	for _, x := range r["result"].(map[string]any)["tools"].([]any) {
		tm := x.(map[string]any)
		names = append(names, tm["name"].(string))
		if tm["inputSchema"].(map[string]any)["type"] != "object" || tm["description"].(string) == "" {
			t.Errorf("tool %v has no schema or description", tm["name"])
		}
	}
	for _, want := range []string{"step", "shot", "press", "hold", "status", "toggle", "scene"} {
		if !strings.Contains(strings.Join(names, " "), want) {
			t.Errorf("tool %s missing from %v", want, names)
		}
	}
	// step: one call acts and sees
	r = c.call("tools/call", map[string]any{"name": "step", "arguments": map[string]any{"buttons": "A", "hold": 4, "wait": 3}})
	img := imageOf(t, r)
	if len(fq.Pads) != 1 || fq.Pads[0].Hold != 4 || fq.Pads[0].D[2] != 255 {
		t.Fatalf("the step's pad: %+v", fq.Pads)
	}
	if img.Bounds().Dx() != 320 || img.Bounds().Dy() != 180 {
		t.Fatalf("the default picture is tiny: %v", img.Bounds())
	}
	// hold: sticks for N frames, then a picture
	r = c.call("tools/call", map[string]any{"name": "hold", "arguments": map[string]any{"ls": "0,1", "frames": 12, "size": "half"}})
	if img := imageOf(t, r); img.Bounds().Dx() != 640 {
		t.Fatalf("hold size: %v", img.Bounds())
	}
	if len(fq.Pads) != 2 || fq.Pads[1].Hold != 12 {
		t.Fatalf("hold pad: %+v", fq.Pads)
	}
	// press: several presses, a picture
	r = c.call("tools/call", map[string]any{"name": "press", "arguments": map[string]any{"buttons": "DOWN DOWN A"}})
	imageOf(t, r)
	if len(fq.Pads) != 5 {
		t.Fatalf("press pads: %d", len(fq.Pads))
	}
	// status: text with the screen, no picture
	e.setScreen("the_main_menu")
	r = c.call("tools/call", map[string]any{"name": "status", "arguments": map[string]any{}})
	cont := r["result"].(map[string]any)["content"].([]any)
	if len(cont) != 1 || !strings.Contains(cont[0].(map[string]any)["text"].(string), "the_main_menu") {
		t.Fatalf("status: %v", cont)
	}
	// scene load returns a picture
	r = c.call("tools/call", map[string]any{"name": "scene", "arguments": map[string]any{"action": "load", "name": "b30_x", "level": "b30"}})
	imageOf(t, r)
	if len(fq.Scenes) != 1 {
		t.Fatalf("scene: %d", len(fq.Scenes))
	}
	// errors: a tool failure is a result with isError, an unknown tool a protocol error
	r = c.call("tools/call", map[string]any{"name": "toggle", "arguments": map[string]any{"name": "nope", "action": "on"}})
	if r["result"].(map[string]any)["isError"] != true {
		t.Fatalf("a failing tool must say isError: %v", r)
	}
	if r := c.call("tools/call", map[string]any{"name": "fly", "arguments": map[string]any{}}); r["error"] == nil {
		t.Fatal("unknown tool must be a protocol error")
	}
	if r := c.call("nothing/here", nil); r["error"] == nil {
		t.Fatal("unknown method must be a protocol error")
	}
	r = c.call("tools/call", map[string]any{"name": "hold", "arguments": map[string]any{"ls": "0,1"}})
	if r["result"].(map[string]any)["isError"] != true {
		t.Fatalf("hold without frames: %v", r)
	}
}

// imageOf checks a tool result carries a text block and a PNG image block and returns the image.
func imageOf(t *testing.T, r map[string]any) image.Image {
	t.Helper()
	res, ok := r["result"].(map[string]any)
	if !ok || res["isError"] == true {
		t.Fatalf("tool failed: %v", r)
	}
	var data string
	var sawText bool
	for _, b := range res["content"].([]any) {
		bm := b.(map[string]any)
		switch bm["type"] {
		case "text":
			sawText = true
		case "image":
			if bm["mimeType"] != "image/png" {
				t.Fatalf("image block: %v", bm["mimeType"])
			}
			data = bm["data"].(string)
		}
	}
	if !sawText || data == "" {
		t.Fatalf("a reply has the result text and the picture: %v", res["content"])
	}
	raw, err := base64.StdEncoding.DecodeString(data)
	if err != nil {
		t.Fatal(err)
	}
	im, err := png.Decode(bytes.NewReader(raw))
	if err != nil {
		t.Fatal(err)
	}
	return im
}
