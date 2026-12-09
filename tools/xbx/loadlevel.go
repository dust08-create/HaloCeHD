package main

import (
	"fmt"
	"regexp"
	"strings"
	"time"
)

// Level and scene loads on the console (queue kinds SCENE and MAP, xq.c) and the checks that come
// before them (D-proc-152: a load asked for while the attract video plays is lost, so the main
// menu is made sure of first: one pad press ends the video).

var levelRe = regexp.MustCompile(`^[a-z][a-z0-9_]{1,15}$`)

// levelOf is the short level name of a map argument: "a30" or "levels\a30\a30".
func levelOf(arg string) (string, error) {
	a := strings.ToLower(strings.ReplaceAll(arg, "/", `\`))
	if i := strings.LastIndex(a, `\`); i >= 0 {
		a = a[i+1:]
	}
	if !levelRe.MatchString(a) {
		return "", fmt.Errorf("level %q: want a name like a30, b30, c20 or ui", arg)
	}
	return a, nil
}

// mapPathOf is the console's map name for a level: levels\a30\a30.
func mapPathOf(level string) string { return `levels\` + level + `\` + level }

// diffOf reads a difficulty: easy, normal, hard, legendary or 0 to 3 ("" = leave it as it is).
func diffOf(s string) (uint32, error) {
	switch strings.ToLower(s) {
	case "":
		return 0xFF, nil
	case "easy", "0":
		return 0, nil
	case "normal", "1":
		return 1, nil
	case "hard", "2":
		return 2, nil
	case "legendary", "3":
		return 3, nil
	}
	return 0, fmt.Errorf("difficulty %q: want easy, normal, hard or legendary", s)
}

var sceneNameRe = regexp.MustCompile(`^[A-Za-z0-9_-]{1,32}$`)

// sceneEntry builds the SCENE entry: name[33] and map[64], b = difficulty.
func sceneEntry(mode byte, name, mapPath string, diff uint32) (qEntry, error) {
	if !sceneNameRe.MatchString(name) {
		return qEntry{}, fmt.Errorf("scene name %q: want 1 to 32 characters of A-Z a-z 0-9 _ -", name)
	}
	d := make([]byte, 97)
	copy(d, name)
	copy(d[33:], mapPath)
	return qEntry{Frame: 1, ID: nextQID(), Kind: qkScene, Fl: qfRel, A: uint16(mode), B: diff, D: d}, nil
}

// LoadRes is a finished load or save.
type LoadRes struct {
	Millis uint32  `json:"console_ms"` // the console's own time for the job
	Wall   float64 `json:"wall_s"`
}

func (s *Session) jobWait() (time.Duration, error) { return s.Timings.Seconds("scene_wait_s") }

// runJob queues one heavy entry and waits for its result (the console's job).
func (s *Session) runJob(e qEntry) (*LoadRes, error) {
	cfg, err := s.driveCfg()
	if err != nil {
		return nil, err
	}
	w, err := s.jobWait()
	if err != nil {
		return nil, err
	}
	if s.Timeout > w {
		w = s.Timeout
	}
	t0 := time.Now()
	if _, err := s.X.Queue([]qEntry{e}, s.Soon()); err != nil {
		return nil, err
	}
	r, _, err := s.X.WaitResult(e.ID, qWait{Poll: cfg.Poll}, time.Now().Add(w))
	if err != nil {
		return nil, err
	}
	if r.St != 0 {
		return nil, fmt.Errorf("the console's %s failed: %s", map[uint8]string{qkScene: "scene", qkMap: "map load"}[e.Kind], qResultText(e.Kind, r.St))
	}
	return &LoadRes{Millis: r.Val, Wall: time.Since(t0).Seconds()}, nil
}

// DirectMap loads a level by the console's own map request (the dev fallback; the default way to a
// level is the game's menus, xbx map NAME).
func (s *Session) DirectMap(level string, diff uint32) (*LoadRes, error) {
	d := make([]byte, 64)
	copy(d, mapPathOf(level))
	return s.runJob(qEntry{Frame: 1, ID: nextQID(), Kind: qkMap, Fl: qfRel, B: diff, D: d})
}

// SceneLoad loads scene name; mapPath "" = the current map, else the level is loaded first.
func (s *Session) SceneLoad(name, mapPath string, diff uint32) (*LoadRes, error) {
	e, err := sceneEntry('L', name, mapPath, diff)
	if err != nil {
		return nil, err
	}
	return s.runJob(e)
}

// SceneSave saves the running level's full state as scene name.
func (s *Session) SceneSave(name string) (*LoadRes, error) {
	e, err := sceneEntry('S', name, "", 0xFF)
	if err != nil {
		return nil, err
	}
	return s.runJob(e)
}

// EnsureMenu makes sure a load will not be lost to the attract video: in the menu map, one press
// ends a playing video (the route "ensure" of data/menus.tsv), then the main menu is checked.
// Inside a level there is nothing to do. It returns a note for the log.
func (s *Session) EnsureMenu(pm PadMap, ticket string) (string, error) {
	st, _, err := s.X.Status(s.Soon())
	if err != nil {
		return "", err
	}
	if st.Map != "ui" {
		return "in level " + st.Map + ": no menu to check", nil
	}
	m, err := loadMenus()
	if err != nil {
		return "", err
	}
	route := m["ensure"]
	if len(route) == 0 {
		return "", fmt.Errorf("data/menus.tsv has no route %q (the press that ends an attract video)", "ensure")
	}
	if _, err := s.WalkMenu(pm, ticket, route, false, nil); err != nil {
		return "", err
	}
	return "menu map: one press sent, the main menu is up", nil
}
