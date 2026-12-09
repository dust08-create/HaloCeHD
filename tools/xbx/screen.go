package main

import (
	"fmt"
	"strconv"
	"strings"
	"time"
)

// The screen id: which widget (menu page) is on top, read from the console's memory with peeks.
// The UI keeps a list of open widgets at the cell screen_top_addr (RE ledger: widget_render_all
// DAT_002e4000; q_is_string_equal 0xCEC30 compares the top widget's name with "the_main_menu" when
// screen_active_addr is 1). The top widget's name pointer is at +4 of the widget.
// The addresses are rows of data/timings.tsv, not Go code.

// Addr reads an address key (a number, 0x hex allowed).
func (t Timings) Addr(key string) (uint32, error) {
	v, ok := t[key]
	if !ok {
		return 0, fmt.Errorf("data/timings.tsv has no key %q", key)
	}
	n, err := strconv.ParseUint(strings.TrimSpace(v), 0, 32)
	if err != nil {
		return 0, fmt.Errorf("data/timings.tsv key %q: %v", key, err)
	}
	return uint32(n), nil
}

// Screen is the answer of one screen read.
type Screen struct {
	ID     string `json:"id"`     // the top widget's name ("" = no widget list: a level, or not up yet)
	Active bool   `json:"active"` // the widget system's flag
	Top    uint32 `json:"top"`    // the pointer in the widget cell
	Map    string `json:"map"`    // the console's map name (status)
	Note   string `json:"note,omitempty"`
}

// stateNoMenu names the known bad state: the menu map up with no menu drawn (#225, #579).
const stateNoMenu = "ui map, no menu widget"

func (sc Screen) String() string {
	if sc.ID == "" && sc.Map == "ui" {
		return fmt.Sprintf("%s (map %q): relaunch with xbx launch, do not poke", stateNoMenu, sc.Map)
	}
	if sc.ID == "" {
		return fmt.Sprintf("no menu widget (map %q)", sc.Map)
	}
	return fmt.Sprintf("%s (map %q)", sc.ID, sc.Map)
}

// Screen reads the id of the top widget with up to three peeks (the map name comes from status).
func (s *Session) Screen() (Screen, error) {
	var sc Screen
	topA, err := s.Timings.Addr("screen_top_addr")
	if err != nil {
		return sc, err
	}
	actA, err := s.Timings.Addr("screen_active_addr")
	if err != nil {
		return sc, err
	}
	st, _, err := s.X.Status(s.Soon())
	if err != nil {
		return sc, err
	}
	sc.Map = st.Map
	rememberLevel(st.Map)
	if err := s.checkBoot(st.Boot, "the menu walk"); err != nil {
		return sc, err
	}
	r, err := s.X.Peek([]PeekReq{{topA, 4}, {actA, 1}}, s.Soon())
	if err != nil {
		return sc, err
	}
	if r[0].Status != 0 || r[1].Status != 0 {
		sc.Note = "the widget cells are not readable"
		return sc, nil
	}
	sc.Top, sc.Active = le32(r[0].Data, 0), r[1].Data[0] == 1
	if sc.Top == 0 || !sc.Active {
		return sc, nil
	}
	r, err = s.X.Peek([]PeekReq{{sc.Top + 4, 4}}, s.Soon())
	if err != nil {
		return sc, err
	}
	if r[0].Status != 0 || le32(r[0].Data, 0) == 0 {
		sc.Note = "the top widget has no name"
		return sc, nil
	}
	r, err = s.X.Peek([]PeekReq{{le32(r[0].Data, 0), 48}}, s.Soon())
	if err != nil {
		return sc, err
	}
	if r[0].Status != 0 {
		sc.Note = "the widget name is not readable"
		return sc, nil
	}
	sc.ID = cstr(r[0].Data)
	for _, ch := range sc.ID {
		if ch < 0x20 || ch > 0x7e {
			sc.Note, sc.ID = "the widget name is not text", ""
			break
		}
	}
	return sc, nil
}

// WaitScreen polls the screen id until it is want (any non-empty screen when want is "*") or the wait is over.
func (s *Session) WaitScreen(want string, wait, poll time.Duration) (Screen, bool, error) {
	end := time.Now().Add(wait)
	for {
		sc, err := s.Screen()
		if err != nil {
			return sc, false, err
		}
		if (want == "*" && sc.ID != "") || (want != "*" && sc.ID == want) {
			return sc, true, nil
		}
		if !time.Now().Before(end) {
			return sc, false, nil
		}
		time.Sleep(poll)
	}
}
