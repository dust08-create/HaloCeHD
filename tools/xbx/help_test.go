package main

import (
	"bytes"
	"strings"
	"testing"
	"unicode/utf8"
)

const helpLineWidth = 80

// Every command has its own complete one-line summary: never cut, never longer than the screen.
func TestHelpShortsAreCompletePhrases(t *testing.T) {
	dangling := map[string]bool{"a": true, "an": true, "the": true, "and": true, "or": true, "to": true, "of": true, "with": true, "for": true, "in": true, "on": true, "by": true, "from": true, "at": true, "is": true}
	for _, n := range sortedNames() {
		s := registry[n].Short
		if s == "" {
			t.Errorf("%s: no Short summary", n)
			continue
		}
		if 2+13+1+utf8.RuneCountInString(s) > helpLineWidth {
			t.Errorf("%s: summary %q is wider than %d columns", n, s, helpLineWidth)
		}
		if strings.HasSuffix(s, ",") || strings.HasSuffix(s, ";") || strings.HasSuffix(s, ":") || strings.HasSuffix(s, "(") || strings.Contains(s, "...") {
			t.Errorf("%s: summary %q ends mid-sentence", n, s)
		}
		if strings.Count(s, "(") != strings.Count(s, ")") {
			t.Errorf("%s: summary %q has an unclosed bracket", n, s)
		}
		w := strings.Fields(s)
		if last := strings.ToLower(w[len(w)-1]); dangling[last] {
			t.Errorf("%s: summary %q ends on the word %q", n, s, last)
		}
	}
}

func TestHelpSurfaceGroupsEveryCommand(t *testing.T) {
	var b bytes.Buffer
	printSurface(&b)
	out := b.String()
	if strings.Contains(out, "\nother\n") {
		t.Errorf("a command is in the 'other' group:\n%s", out)
	}
	for _, want := range []string{"crash and telemetry", "crash status", "telem tail", "4 the game CRASHED"} {
		if !strings.Contains(out, want) {
			t.Errorf("help lacks %q", want)
		}
	}
	for _, gone := range []string{"deploy", "good show", "crash ls", "bundle ls", "recover status"} {
		if registry[gone] != nil || strings.Contains(out, "\n  "+gone+" ") {
			t.Errorf("culled #733 stub %q is still registered or on the help screen", gone)
		}
	}
	for _, n := range sortedNames() {
		if !strings.Contains(out, "  "+n+" ") {
			t.Errorf("command %q is not on the help screen", n)
		}
	}
	for _, l := range strings.Split(out, "\n") {
		if strings.HasPrefix(l, "  ") && strings.Contains(l, "   ") && utf8.RuneCountInString(l) > helpLineWidth && !strings.HasPrefix(strings.TrimSpace(l), "look") {
			// command lines only (the verify section has its own longer lines)
			if _, ok := registry[strings.Fields(l)[0]]; ok {
				t.Errorf("help line too wide: %q", l)
			}
		}
	}
}

func TestBindIsAGlobalFlag(t *testing.T) {
	c := &Ctx{}
	rest, err := stripGlobals(c, []string{"link", "--bind", "10.0.0.5", "hello", "--ticket=7"})
	if err != nil || c.Bind != "10.0.0.5" || c.Ticket != "7" || strings.Join(rest, " ") != "link hello" {
		t.Fatalf("bind %q ticket %q rest %v err %v", c.Bind, c.Ticket, rest, err)
	}
}
