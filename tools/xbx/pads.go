package main

import (
	"encoding/binary"
	"fmt"
	"math"
	"sort"
	"strconv"
	"strings"
)

// Button names live in data/pads.tsv (name, kind, value, note): dig = a bit of the buttons word,
// ana = an index of the 8 analog bytes, alias = another name. No button number is in Go code.

type padDef struct {
	Kind string // dig, ana
	Val  uint32
}

// PadMap is the loaded names.
type PadMap map[string]padDef

func parsePads(rows []map[string]string) (PadMap, error) {
	m := PadMap{}
	alias := map[string]string{}
	for i, r := range rows {
		n := strings.ToUpper(r["name"])
		where := fmt.Sprintf("data/pads.tsv row %d (%q)", i+1, n)
		if n == "" {
			return nil, fmt.Errorf("%s: no name", where)
		}
		if _, dup := m[n]; dup || alias[n] != "" {
			return nil, fmt.Errorf("%s: duplicate name", where)
		}
		switch r["kind"] {
		case "alias":
			alias[n] = strings.ToUpper(r["value"])
		case "dig", "ana":
			v, err := strconv.ParseUint(r["value"], 0, 16)
			if err != nil || (r["kind"] == "ana" && v > 7) {
				return nil, fmt.Errorf("%s: value %q", where, r["value"])
			}
			m[n] = padDef{r["kind"], uint32(v)}
		default:
			return nil, fmt.Errorf("%s: kind %q: want dig, ana or alias", where, r["kind"])
		}
	}
	for n, t := range alias {
		d, ok := m[t]
		if !ok {
			return nil, fmt.Errorf("data/pads.tsv: alias %s points at %q, which is not a button", n, t)
		}
		m[n] = d
	}
	return m, nil
}

func loadPads() (PadMap, error) {
	rows, err := loadDataTSV("pads.tsv")
	if err != nil {
		return nil, err
	}
	return parsePads(rows)
}

// names lists the known names for an error message.
func (m PadMap) names() string {
	var out []string
	for n := range m {
		out = append(out, n)
	}
	sort.Strings(out)
	return strings.Join(out, " ")
}

// Stick is a stick position, each axis in -1..1 (1 = right / forward, as XInput).
type Stick struct{ X, Y float64 }

// parseStick reads "X,Y" (for example 0,1 = full forward).
func parseStick(s string) (Stick, error) {
	if s == "" {
		return Stick{}, nil
	}
	a, b, ok := strings.Cut(s, ",")
	if !ok {
		return Stick{}, fmt.Errorf("stick %q: want X,Y with each in -1..1 (for example 0,1 = forward)", s)
	}
	x, err1 := strconv.ParseFloat(strings.TrimSpace(a), 64)
	y, err2 := strconv.ParseFloat(strings.TrimSpace(b), 64)
	if err1 != nil || err2 != nil || math.Abs(x) > 1 || math.Abs(y) > 1 || math.IsNaN(x) || math.IsNaN(y) {
		return Stick{}, fmt.Errorf("stick %q: want X,Y with each in -1..1", s)
	}
	return Stick{x, y}, nil
}

func (s Stick) raw() (int16, int16) {
	return int16(math.Round(s.X * 32767)), int16(math.Round(s.Y * 32767))
}

// PadState is what a press or a hold sets: buttons and both sticks.
type PadState struct {
	Buttons []string
	LS, RS  Stick
}

// splitButtons splits "A+B" / "a,b" / "A B" into names.
func splitButtons(s string) []string {
	return strings.FieldsFunc(s, func(r rune) bool { return r == ',' || r == '+' || r == ' ' })
}

// encode builds the 18-byte XINPUT_GAMEPAD: buttons u16, 8 analog bytes, 4 thumbs s16.
func (m PadMap) encode(p PadState) ([]byte, error) {
	b := make([]byte, 18)
	var dig uint16
	for _, n := range p.Buttons {
		d, ok := m[strings.ToUpper(n)]
		if !ok {
			return nil, fmt.Errorf("no button %q (known: %s)", n, m.names())
		}
		if d.Kind == "dig" {
			dig |= uint16(d.Val)
		} else {
			b[2+d.Val] = 255
		}
	}
	binary.LittleEndian.PutUint16(b, dig)
	lx, ly := p.LS.raw()
	rx, ry := p.RS.raw()
	for i, v := range []int16{lx, ly, rx, ry} {
		binary.LittleEndian.PutUint16(b[10+2*i:], uint16(v))
	}
	return b, nil
}
