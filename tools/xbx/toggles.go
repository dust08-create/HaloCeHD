package main

import (
	"fmt"
	"strings"
)

// A toggle is a named switch on the console, defined in data/toggles.tsv (no symbol or value
// lives in Go code). Columns:
//   name        what the command takes
//   symbol      what is written (a symbol of the console's build, or a 0x address)
//   type        u8 u16 u32 f32: how on and off are written
//   on, off     the values
//   state       what is read to know the state (default: symbol)
//   state_type  width of that read (default: type)
//   mode        level: write on/off, state is on when it reads the on value, off when it reads the off value
//               edge:  the symbol is a request flag the game applies at the next frame (write "on" to
//                      ask for a change); the state is on when it reads non-zero
//               pulse: like edge, but the request is consumed by the game and the symbol goes back to 0 (checkpoint, revert): "on" writes it and the
//                      toggle is verified when the game has taken it (the symbol reads 0 again); only "on" fires
//   boot        the state after a boot ("off" unless the build says otherwise); shown by toggle --list
//   note        what the toggle does and what makes a request get dropped

type Toggle struct {
	Name, Symbol, Type, State, StateType, Mode, Boot, Note string
	On, Off                                                []byte
}

func parseToggles(rows []map[string]string) ([]Toggle, error) {
	var out []Toggle
	seen := map[string]bool{}
	for i, r := range rows {
		t := Toggle{r["name"], r["symbol"], r["type"], r["state"], r["state_type"], r["mode"], r["boot"], r["note"], nil, nil}
		where := fmt.Sprintf("data/toggles.tsv row %d (%q)", i+1, t.Name)
		if t.Name == "" || t.Symbol == "" {
			return nil, fmt.Errorf("%s: name and symbol are required", where)
		}
		if seen[t.Name] {
			return nil, fmt.Errorf("%s: duplicate name", where)
		}
		seen[t.Name] = true
		var err error
		if t.On, err = parseValue(t.Type + ":" + r["on"]); err != nil {
			return nil, fmt.Errorf("%s: on: %v", where, err)
		}
		if t.Off, err = parseValue(t.Type + ":" + r["off"]); err != nil {
			return nil, fmt.Errorf("%s: off: %v", where, err)
		}
		if t.State == "" {
			t.State = t.Symbol
		}
		if t.StateType == "" {
			t.StateType = t.Type
		}
		if !setOf("u8", "u16", "u32")[t.StateType] {
			return nil, fmt.Errorf("%s: state_type %q: want u8, u16 or u32", where, t.StateType)
		}
		if !setOf("level", "edge", "pulse")[t.Mode] {
			return nil, fmt.Errorf("%s: mode %q: want level, edge or pulse", where, t.Mode)
		}
		if t.Boot == "" {
			t.Boot = "off"
		}
		out = append(out, t)
	}
	return out, nil
}

func loadToggles() ([]Toggle, error) {
	rows, err := loadDataTSV("toggles.tsv")
	if err != nil {
		return nil, err
	}
	return parseToggles(rows)
}

func findToggle(ts []Toggle, name string) (Toggle, error) {
	for _, t := range ts {
		if t.Name == name {
			return t, nil
		}
	}
	var names []string
	for _, t := range ts {
		names = append(names, t.Name)
	}
	return Toggle{}, fmt.Errorf("no toggle %q in data/toggles.tsv; known: %s", name, strings.Join(names, ", "))
}

func (t Toggle) stateWidth() int { return map[string]int{"u8": 1, "u16": 2, "u32": 4}[t.StateType] }

// stateOf reads the state out of the bytes the state symbol holds: "on", "off", or "other".
func (t Toggle) stateOf(b []byte) string {
	v, ok := leValue(b)
	if !ok {
		return "other"
	}
	if t.Mode != "level" {
		if v != 0 {
			return "on"
		}
		return "off"
	}
	on, _ := leValue(padTo(t.On, len(b)))
	off, _ := leValue(padTo(t.Off, len(b)))
	switch v {
	case on:
		return "on"
	case off:
		return "off"
	}
	return "other"
}

func padTo(b []byte, n int) []byte {
	out := make([]byte, n)
	copy(out, b)
	return out
}

// godOn writes the god toggle on (the god row of data/toggles.tsv, never a hardcoded
// address) and returns the poke's error. Bench calls it after every scene load, because
// Halo may reset the cheat bytes on a map load, and a failed write must fail the scene
// rather than sample a combat scene that can die and revert to a checkpoint mid-sample.
func (s *Session) godOn() error {
	ts, err := loadToggles()
	if err != nil {
		return err
	}
	t, err := findToggle(ts, "god")
	if err != nil {
		return err
	}
	if t.Mode != "level" {
		return fmt.Errorf("toggle god: mode %q in data/toggles.tsv, want level", t.Mode)
	}
	sym, err := s.symsFor(t.Symbol)
	if err != nil {
		return err
	}
	set, err := parseAddr(t.Symbol, sym)
	if err != nil {
		return err
	}
	return s.X.poke1(set, t.On, "toggle god on", s.Soon())
}
