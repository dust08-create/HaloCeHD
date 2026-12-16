package main

import (
	"bytes"
	"encoding/binary"
	"encoding/json"
	"image/png"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestPadsEncode(t *testing.T) {
	t.Parallel()
	pm, err := loadPads()
	if err != nil {
		t.Fatal(err)
	}
	b, err := pm.encode(PadState{Buttons: []string{"a", "DOWN", "FIRE"}, LS: Stick{0, 1}, RS: Stick{-0.5, 0}})
	if err != nil {
		t.Fatal(err)
	}
	if len(b) != 18 || binary.LittleEndian.Uint16(b) != 2 || b[2] != 255 || b[2+7] != 255 || b[2+1] != 0 {
		t.Fatalf("buttons: %x", b)
	}
	if int16(binary.LittleEndian.Uint16(b[10:])) != 0 || int16(binary.LittleEndian.Uint16(b[12:])) != 32767 || int16(binary.LittleEndian.Uint16(b[14:])) != -16384 {
		t.Fatalf("sticks: %x", b)
	}
	for name, want := range map[string]string{"JUMP": "A", "MELEE": "B", "ACTION": "X", "SWAP": "Y", "GRENADETYPE": "BLACK", "FLASHLIGHT": "WHITE", "GRENADE": "LT", "FIRE": "RT", "CROUCH": "L3", "ZOOM": "R3"} {
		if pm[name] != pm[want] {
			t.Errorf("%s should be %s", name, want)
		}
	}
	if _, err := pm.encode(PadState{Buttons: []string{"TURBO"}}); err == nil || !strings.Contains(err.Error(), "TURBO") {
		t.Fatalf("a bad button must be named: %v", err)
	}
	if _, err := parseStick("2,0"); err == nil {
		t.Fatal("a stick over 1 must fail")
	}
	if _, err := parseStick("1"); err == nil {
		t.Fatal("a stick needs X,Y")
	}
}

func TestCmdPressAndShot(t *testing.T) {
	e, fq := newQEnv(t, "", "")
	code, out, errs := e.run("--json", "press", "DOWN", "A+X", "--shot", "tiny")
	if code != 0 {
		t.Fatalf("press: %d %q %q", code, out, errs)
	}
	var r struct {
		Path   string
		Result struct{ Shot struct{ W, H int } }
	}
	if err := json.Unmarshal([]byte(out), &r); err != nil {
		t.Fatal(err, out)
	}
	if len(fq.Pads) != 2 || binary.LittleEndian.Uint16(fq.Pads[0].D) != 2 || fq.Pads[1].D[2] != 255 || fq.Pads[1].D[4] != 255 {
		t.Fatalf("the two presses (DOWN, then A+X) must reach the console: %+v", fq.Pads)
	}
	if fq.Pads[0].Fl&qfMask == 0 || fq.Pads[0].Hold != 6 {
		t.Fatalf("a press holds 6 frames and sets the fake-pad mask: %+v", fq.Pads[0])
	}
	if fq.Pads[1].Frame-fq.Pads[0].Frame != 14 { // hold 6 + gap 8, counted in console frames
		t.Fatalf("presses must be hold+gap apart in frames: %d", fq.Pads[1].Frame-fq.Pads[0].Frame)
	}
	pngOK(t, r.Path, 320, 180)
	// a shot alone, half size, named
	code, out, errs = e.run("--json", "shot", "--size", "half", "--name", "unit_half")
	if code != 0 {
		t.Fatalf("shot: %d %q %q", code, out, errs)
	}
	json.Unmarshal([]byte(out), &r)
	if filepath.Base(r.Path) != "unit_half.png" {
		t.Fatalf("name: %s", r.Path)
	}
	pngOK(t, r.Path, 640, 360)
	if code, _, errs := e.run("press", "TURBO"); code != 2 || !strings.Contains(errs, "TURBO") {
		t.Fatalf("a bad button is refused before anything is sent: %d %q", code, errs)
	}
	if code, _, _ := e.run("shot", "--size", "huge"); code != 2 {
		t.Fatalf("a bad size is refused: %d", code)
	}
}

func pngOK(t *testing.T, path string, w, h int) {
	t.Helper()
	b, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	im, err := png.Decode(bytes.NewReader(b))
	if err != nil {
		t.Fatalf("%s: %v", path, err)
	}
	if im.Bounds().Dx() != w || im.Bounds().Dy() != h {
		t.Fatalf("%s is %v, want %dx%d", path, im.Bounds(), w, h)
	}
	r, g, bl, _ := im.At(10, 20).RGBA()
	if r>>8 != 10 || g>>8 != 20 || bl>>8 != 128 {
		t.Fatalf("pixel (10,20) = %d %d %d: the grab bytes did not arrive in order", r>>8, g>>8, bl>>8)
	}
}

func TestCmdPadHoldsSticks(t *testing.T) {
	e, fq := newQEnv(t, "", "")
	code, out, errs := e.run("pad", "--ls", "0,1", "--rs", "1,0", "--for", "40", "--port", "2")
	if code != 0 {
		t.Fatalf("pad: %d %q %q", code, out, errs)
	}
	if len(fq.Pads) != 1 || fq.Pads[0].Port != 2 || fq.Pads[0].Hold != 40 {
		t.Fatalf("%+v", fq.Pads)
	}
	d := fq.Pads[0].D
	if int16(binary.LittleEndian.Uint16(d[12:])) != 32767 || int16(binary.LittleEndian.Uint16(d[14:])) != 32767 {
		t.Fatalf("sticks: %x", d)
	}
	if code, _, _ := e.run("pad"); code != 2 {
		t.Fatalf("pad with nothing to press is refused: %d", code)
	}
	if code, _, _ := e.run("pad", "--port", "7", "A"); code != 1 && code != 2 {
		t.Fatalf("a bad port must not succeed: %d", code)
	}
	// pad then look
	code, out, _ = e.run("--json", "pad", "--ls", "0,1", "--for", "10", "--shot", "tiny")
	if code != 0 || !strings.Contains(out, ".png") {
		t.Fatalf("pad --shot: %d %s", code, out)
	}
}

func TestCmdStep(t *testing.T) {
	e, fq := newQEnv(t, "", "")
	code, out, errs := e.run("--json", "step", "A", "--hold", "4", "--wait", "9")
	if code != 0 {
		t.Fatalf("%d %q %q", code, out, errs)
	}
	var r struct {
		Path   string
		Result struct {
			Shot     struct{ Frame uint32 }
			PadFrame uint32 `json:"pad_frame"`
		}
	}
	json.Unmarshal([]byte(out), &r)
	if got := r.Result.Shot.Frame - fq.Pads[0].Frame; got != 4+9 {
		t.Fatalf("the shot comes hold+wait frames after the pad: %d", got)
	}
	pngOK(t, r.Path, 320, 180)
	// no buttons: just a picture
	if code, _, errs := e.run("step"); code != 0 {
		t.Fatalf("step alone: %d %q", code, errs)
	}
	// a full queue is said so
	fq.full = true
	if code, _, errs := e.run("step", "A"); code != 1 || !strings.Contains(errs, "queue is full") {
		t.Fatalf("full queue: %d %q", code, errs)
	}
}

func TestCmdScenes(t *testing.T) {
	e, fq := newQEnv(t, "", "")
	dd := os.Getenv("XBX_DATA")
	code, out, _ := e.run("scene", "ls", "--level", "a30")
	if code != 0 || !strings.Contains(out, "vista1") || strings.Contains(out, "beach") {
		t.Fatalf("ls: %d %q", code, out)
	}
	e.f.mapName = "a30"
	code, out, errs := e.run("scene", "load", "a30_sun")
	if code != 0 || len(fq.Scenes) != 1 {
		t.Fatalf("load: %d %q %q", code, out, errs)
	}
	s := fq.Scenes[0]
	if s.A != 'L' || cstrAt(s.D, 0) != "a30_sun" || cstrAt(s.D, 33) != `levels\a30\a30` || s.B != 1 {
		t.Fatalf("the scene entry: %+v name %q map %q", s, cstrAt(s.D, 0), cstrAt(s.D, 33))
	}
	if code, _, errs := e.run("scene", "load", "nowhere_spot"); code != 2 || !strings.Contains(errs, "--map") {
		t.Fatalf("an unknown scene without a level is refused: %d %q", code, errs)
	}
	code, _, errs = e.run("scene", "load", "xyz1", "--map", "c20", "--diff", "legendary")
	if code != 0 || fq.Scenes[1].B != 3 || cstrAt(fq.Scenes[1].D, 33) != `levels\c20\c20` {
		t.Fatalf("--map and --diff: %d %q %+v", code, errs, fq.Scenes)
	}
	// save: needs a level; writes the sidecar row
	e.f.mapName = "ui"
	if code, _, _ := e.run("scene", "save", "ui_x"); code != 2 {
		t.Fatalf("save in the menu map is refused: %d", code)
	}
	e.f.mapName = "a30"
	e.f.mu.Lock()
	binary.LittleEndian.PutUint16(e.f.mem[0x2C0:], 2)
	e.f.mu.Unlock()
	code, out, errs = e.run("scene", "save", "a30_cliff", "--note", "the cliff\tabove the bridge")
	if code != 0 {
		t.Fatalf("save: %d %q %q", code, out, errs)
	}
	if last := fq.Scenes[len(fq.Scenes)-1]; last.A != 'S' || cstrAt(last.D, 0) != "a30_cliff" {
		t.Fatalf("%+v", last)
	}
	tracked, _ := os.ReadFile(filepath.Join(dd, "scenes.tsv"))
	if strings.Contains(string(tracked), "\na30_cliff\t") {
		t.Fatalf("scene save must not touch the tracked data/scenes.tsv:\n%s", tracked)
	}
	b, _ := os.ReadFile(filepath.Join(os.Getenv("XBX_AGENT"), "scenes.local.tsv"))
	if !strings.Contains(string(b), "a30_cliff\ta30\tlevels\\a30\\a30\t2\tthe cliff above the bridge\n") {
		t.Fatalf("sidecar row missing or malformed:\n%s", b)
	}
	code, out, _ = e.run("--json", "scene", "ls", "--level", "a30")
	if code != 0 || !strings.Contains(out, "a30_cliff") {
		t.Fatalf("the saved scene shows in ls: %s", out)
	}
	// the naming convention is warned about
	code, out, _ = e.run("scene", "save", "cliff2")
	if code != 0 || !strings.Contains(out, "warning") {
		t.Fatalf("a name without the level gets a warning: %d %q", code, out)
	}
	if code, _, _ := e.run("scene", "save", "bad name!"); code != 2 {
		t.Fatalf("a bad name is refused: %d", code)
	}
}

func cstrAt(d []byte, o int) string { return cstr(d[o:]) }

func TestCmdSceneLoadEnsuresMenu(t *testing.T) {
	menus := "ensure\t1\t\tWHITE\t\tone press\n"
	e, fq := newQEnv(t, menus, "")
	e.f.mapName = "ui"
	// the menu is up: no press, the load goes
	e.setScreen("the_main_menu")
	if code, out, errs := e.run("scene", "load", "a30_sun"); code != 0 || len(fq.Pads) != 0 || len(fq.Scenes) != 1 {
		t.Fatalf("menu up: %d %q %q pads %d", code, out, errs, len(fq.Pads))
	}
	// no widget (a video plays): one press, the menu comes, the load goes
	e.setScreen("")
	fq.onPad = func(fq *fakeQ, p fqPad) { e.setScreenLocked("the_main_menu") }
	if code, out, errs := e.run("scene", "load", "a30_sun"); code != 0 || len(fq.Pads) != 1 || fq.Pads[0].D[2+5] != 255 || len(fq.Scenes) != 2 {
		t.Fatalf("video: %d %q %q pads %d", code, out, errs, len(fq.Pads))
	}
	// in a level: no press
	fq.Pads = nil
	e.f.mapName = "a30"
	if code, _, _ := e.run("scene", "load", "a30_sun"); code != 0 || len(fq.Pads) != 0 {
		t.Fatalf("no press inside a level: %d %+v", code, fq.Pads)
	}
}

func TestMenuWalkAndMap(t *testing.T) {
	menus := "ensure\t1\t\tWHITE\t\tx\n" +
		"campaign-open\t1\tthe_main_menu\tA\tcampaign\tmain to campaign\n" +
		"campaign-open\t2\tcampaign\tA\tsolo_level_select_screen\tcarousel\n" +
		"campaign-go\t1\tsolo_level_select_screen\tA\tdifficulty_select_list_screen\tpick\n" +
		"campaign-go\t2\tdifficulty_select_list_screen\tA\t\tgo\n" +
		"broken\t1\tthe_main_menu\tA\tnowhere\tnever reached\n"
	e, fq := newQEnv(t, menus, "")
	e.f.mapName = "ui"
	e.setScreen("the_main_menu")
	fq.onPad = func(fq *fakeQ, p fqPad) {
		if p.D[2] == 255 { // A: the game moves on
			switch cstr(fq.f.mem[fakeNameStr-fakeBase:]) {
			case "the_main_menu":
				e.setScreenLocked("campaign")
			case "campaign":
				e.setScreenLocked("solo_level_select_screen")
			case "solo_level_select_screen":
				e.setScreenLocked("difficulty_select_list_screen")
			case "difficulty_select_list_screen":
				fq.f.mapName = "a30"
			}
		}
	}
	code, out, errs := e.run("--json", "menu")
	if code != 0 || !strings.Contains(out, "the_main_menu") {
		t.Fatalf("menu: %d %q %q", code, out, errs)
	}
	if code, _, errs := e.run("map", "a30"); code != 2 || !strings.Contains(errs, "--from") {
		t.Fatalf("an unknown carousel start is refused: %d %q", code, errs)
	}
	code, out, errs = e.run("map", "a30", "--from", "b30", "--look")
	if code != 0 {
		t.Fatalf("map: %d %q %q", code, out, errs)
	}
	// A, A, then the shortest way round the wrapping carousel b30 -> a30 (LEFT, LEFT), A, A
	if len(fq.Pads) != 6 || binary.LittleEndian.Uint16(fq.Pads[2].D) != 4 || binary.LittleEndian.Uint16(fq.Pads[3].D) != 4 {
		t.Fatalf("pads: %d %+v", len(fq.Pads), fq.Pads)
	}
	if !strings.Contains(out, "up through the menus") {
		t.Fatalf("%q", out)
	}
	if got := readMenuLast(); got != "a30" {
		t.Fatalf("the carousel start is remembered: %q", got)
	}
	if len(fq.Shots) < 2 {
		t.Fatalf("--look must take a picture per step: %v", fq.Shots)
	}
	// a route that never reaches its screen stops with a picture
	e.setScreen("the_main_menu")
	code, _, errs = e.run("menu", "broken")
	if code != 1 || !strings.Contains(errs, "found \"campaign\"") || !strings.Contains(errs, "menufail_broken_1") {
		t.Fatalf("a wrong screen stops the walk with a picture: %d %q", code, errs)
	}
	if code, _, errs := e.run("map", "zz9"); code != 2 || !strings.Contains(errs, "carousel") {
		t.Fatalf("a level outside the carousel is refused: %d %q", code, errs)
	}
	// from inside a level the console is quick-relaunched to the menu first (no cold reboot, no direct ui load: #905, #934)
	e.f.mapName = "b30"
	fq.Maps = nil
	e.setScreen("the_main_menu")
	e.nm("tfake", map[string]uint32{
		"rl_name":  fakeBase + 0x400,
		"rl_mask":  fakeBase + 0x440,
		"rl_drill": fakeBase + 0x480,
		"rl_req":   fakeBase + 0x4C0,
		"rl_st":    fakeBase + 0x500,
	})
	e.rebooting("tfake", func(f *fakeXL) { f.mapName = "ui" })
	relaunched := false
	e.f.onPoke = func(a uint32, d []byte) {
		if a == fakeBase+0x4C0 && d[0] == 1 {
			relaunched = true
			go e.f.onBoot(e.f, "")
		}
	}
	code, out, errs = e.run("map", "a30")
	if code != 0 || len(fq.Maps) != 0 || !relaunched || e.f.reboots.Load() != 0 {
		t.Fatalf("in a level: quick-relaunch first, no cold reboot or ui map load: %d %q %q maps %+v relaunched %v reboots %d", code, out, errs, fq.Maps, relaunched, e.f.reboots.Load())
	}
}

func TestDirectLoadNeedsMenuWidget(t *testing.T) {
	e, fq := newQEnv(t, "", "")
	e.f.mapName = "ui"
	e.setScreen("") // the known bad state: ui map, no menu widget
	for _, args := range [][]string{{"map", "a30", "--direct"}, {"scene", "load", "a30_sun"}} {
		code, _, errs := e.run(args...)
		if code != 1 || !strings.Contains(errs, "ui map, no menu widget") || !strings.Contains(errs, "xbx launch") {
			t.Fatalf("%v must refuse in the bad state and name the recovery: %d %q", args, code, errs)
		}
	}
	if len(fq.Maps)+len(fq.Scenes) != 0 {
		t.Fatalf("nothing may be queued: %+v %+v", fq.Maps, fq.Scenes)
	}
	if code, out, _ := e.run("status", "--screen"); code != 0 || !strings.Contains(out, "ui map, no menu widget") {
		t.Fatalf("status names the state: %d %q", code, out)
	}
	if code, _, _ := e.run("map", "ui", "--direct"); code != 2 {
		t.Fatalf("a direct load of the menu map is refused: %d", code)
	}
	// with the menu drawn the direct load goes through
	e.setScreen("the_main_menu")
	if code, _, errs := e.run("map", "a30", "--direct"); code != 0 {
		t.Fatalf("%d %q", code, errs)
	}
}

func TestCarouselPresses(t *testing.T) {
	t.Parallel()
	lv := []string{"a10", "a30", "a50", "b30", "b40", "c10", "c20", "c40", "d20", "d40"}
	for _, c := range []struct {
		from, to string
		want     string
	}{{"c10", "a30", "LEFT LEFT LEFT LEFT"}, {"b30", "a30", "LEFT LEFT"}, {"a10", "d40", "LEFT"}, {"d40", "a10", "RIGHT"}, {"a30", "a30", ""}, {"a10", "c10", "RIGHT RIGHT RIGHT RIGHT RIGHT"}} {
		got, err := carouselPresses(lv, c.from, c.to)
		if err != nil || strings.Join(got, " ") != c.want {
			t.Errorf("%s -> %s: %v %v, want %q", c.from, c.to, got, err, c.want)
		}
	}
	if _, err := carouselPresses(lv, "zz", "a10"); err == nil {
		t.Error("a level outside the carousel must fail")
	}
}

func TestMapDirect(t *testing.T) {
	e, fq := newQEnv(t, "", "")
	code, out, errs := e.run("map", "a30", "--direct", "--diff", "hard")
	if code != 0 || len(fq.Maps) != 1 {
		t.Fatalf("%d %q %q", code, out, errs)
	}
	if m := fq.Maps[0]; cstr(m.D) != `levels\a30\a30` || m.B != 2 {
		t.Fatalf("%+v %q", m, cstr(m.D))
	}
	if code, _, _ := e.run("map", "A 30", "--direct"); code != 2 {
		t.Fatalf("a bad level is refused: %d", code)
	}
}

func TestMenusParse(t *testing.T) {
	t.Parallel()
	m, err := parseMenus([]map[string]string{
		{"route": "r", "step": "2", "press": "A"}, {"route": "r", "step": "1", "press": "DOWN*3 A+B", "expect": "x", "after": "y"}})
	if err != nil {
		t.Fatal(err)
	}
	if len(m["r"]) != 2 || m["r"][0].N != 1 || strings.Join(m["r"][0].Press, ",") != "DOWN,DOWN,DOWN,A+B" {
		t.Fatalf("%+v", m)
	}
	if _, err := parseMenus([]map[string]string{{"route": "r", "step": "2"}}); err == nil {
		t.Fatal("steps must start at 1")
	}
	if _, err := parseMenus([]map[string]string{{"route": "r", "step": "1", "press": "A*99"}}); err == nil {
		t.Fatal("a repeat over 14 must fail")
	}
	// the shipped menus parse
	if _, err := loadMenus(); err != nil {
		t.Fatal(err)
	}
}

func TestShippedData(t *testing.T) {
	t.Parallel()
	ts, err := loadToggles()
	if err != nil {
		t.Fatal(err)
	}
	want := map[string]string{"god": "0x2FAB50", "ammo": "0x2FAB52", "clip": "0x2FAB59", "checkpoint": "0x2E36A0", "revert": "0x2E369E"}
	for n, sym := range want {
		tg, err := findToggle(ts, n)
		if err != nil || tg.Symbol != sym {
			t.Errorf("toggle %s: %v %+v", n, err, tg)
		}
	}
	if tg, _ := findToggle(ts, "checkpoint"); tg.Mode != "pulse" {
		t.Error("checkpoint is a pulse")
	}
	if _, err := loadScenes(); err != nil {
		t.Fatal(err)
	}
	if _, err := loadPads(); err != nil {
		t.Fatal(err)
	}
	tm, err := loadTimings()
	if err != nil {
		t.Fatal(err)
	}
	if _, err := loadDriveCfg(tm); err != nil {
		t.Fatal(err)
	}
	if a, err := tm.Addr("screen_top_addr"); err != nil || a != 0x2E4000 {
		t.Fatalf("%#x %v", a, err)
	}
}

func TestCmdToggleLevelAndPulse(t *testing.T) {
	rows := "god\t" + hex32(fakeBase+0x300) + "\tu8\t1\t0\t\t\tlevel\toff\tgod\n" +
		"checkpoint\t" + hex32(fakeBase+0x304) + "\tu8\t1\t0\t\t\tpulse\toff\tcheckpoint\n"
	e, _ := newQEnv(t, "", rows)
	if code, out, errs := e.run("toggle", "god", "on"); code != 0 || !strings.Contains(out, "verified") {
		t.Fatalf("god on: %d %q %q", code, out, errs)
	}
	if e.f.mem[0x300] != 1 {
		t.Fatal("god byte not written")
	}
	if code, _, _ := e.run("toggle", "god", "off"); code != 0 || e.f.mem[0x300] != 0 {
		t.Fatal("god off")
	}
	// a pulse: the game takes the request (clears it): verified
	e.f.onPoke = func(a uint32, d []byte) {
		if a == fakeBase+0x304 {
			go func() {
				e.f.mu.Lock()
				e.f.mem[0x304] = 0
				e.f.mu.Unlock()
			}()
		}
	}
	if code, out, errs := e.run("toggle", "checkpoint", "on"); code != 0 || !strings.Contains(out, "took it") {
		t.Fatalf("checkpoint: %d %q %q", code, out, errs)
	}
	// a game that never takes it: the command fails
	e.f.onPoke = nil
	e.f.mem[0x304] = 0
	if code, _, errs := e.run("toggle", "checkpoint", "on"); code != 1 || !strings.Contains(errs, "not taken") {
		t.Fatalf("an untaken pulse must fail: %d %q", code, errs)
	}
	if code, _, _ := e.run("toggle", "checkpoint", "off"); code != 2 {
		t.Fatal("pulse off is refused")
	}
}

func TestCmdStatusScreen(t *testing.T) {
	e, _ := newQEnv(t, "", "")
	e.setScreen("campaign_menu")
	code, out, errs := e.run("--json", "status", "--screen")
	if code != 0 || !strings.Contains(out, `"id": "campaign_menu"`) {
		t.Fatalf("%d %q %q", code, out, errs)
	}
	e.setScreen("")
	if code, out, _ := e.run("menu"); code != 0 || !strings.Contains(out, "no menu widget") {
		t.Fatalf("%d %q", code, out)
	}
}

func TestWalkReportsCrash(t *testing.T) {
	menus := "campaign-open\t1\tthe_main_menu\tA\tcampaign\t\tmain to campaign\n" +
		"campaign-open\t2\tcampaign\tA\tsolo_level_select_screen\t\tcarousel\n" +
		"campaign-go\t1\tsolo_level_select_screen\tA\tdifficulty_select_list_screen\t\tpick\n" +
		"campaign-go\t2\tdifficulty_select_list_screen\tA\t\t\tgo\n"
	e, fq := newQEnv(t, menus, "")
	e.f.mapName = "ui"
	e.setScreen("the_main_menu")
	n := 0
	fq.onPad = func(fq *fakeQ, p fqPad) {
		n++
		switch n {
		case 1:
			e.setScreenLocked("campaign")
		case 2: // the game dies and the crash catcher restarts it: a new boot id, no menu yet
			fq.f.boot++
			e.setScreenLocked("")
		}
	}
	code, _, errs := e.run("map", "a30", "--from", "a30")
	if code != ExitCrashed || !strings.Contains(errs, "CRASHED + relaunched") || !strings.Contains(errs, "xbx status shows the build") || strings.Contains(errs, "did not change as expected") {
		t.Fatalf("a boot id change mid-walk must be reported as a crash, not a back-out: %d %q", code, errs)
	}
	// the next command names the restart it was not told about
	code, _, errs = e.run("status")
	if code != 0 && code != 1 {
		t.Fatal(code)
	}
	e.f.boot++
	if _, _, errs = e.run("status"); !strings.Contains(errs, "CRASHED") {
		t.Fatalf("status must name an unasked restart: %q", errs)
	}
	if _, _, errs = e.run("status"); strings.Contains(errs, "CRASHED") {
		t.Fatalf("the note is shown once: %q", errs)
	}
}
