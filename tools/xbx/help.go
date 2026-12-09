package main

import (
	"fmt"
	"io"
	"os"
	"sort"
	"strings"
)

// xbx help: the whole tool surface on one screen, grouped, and `xbx help play`: the play card.

type helpGroup struct {
	Title string
	Cmds  []string
}

var surfaceGroups = []helpGroup{
	{"seat (one agent drives the console at a time)", []string{"seat take", "seat status", "seat release"}},
	{"link and status", []string{"link hello", "link probe", "status", "wait", "log"}},
	{"memory and toggles", []string{"peek", "poke", "sym", "ram", "toggle"}},
	{"files and deploy", []string{"ls", "get", "put", "rm", "df", "hash", "deploy", "launch", "reboot", "good show", "good set"}},
	{"input and pictures", []string{"press", "pad", "shot", "step", "queue"}},
	{"scenes and maps", []string{"scene ls", "scene load", "scene save", "map", "menu"}},
	{"scripts", []string{"run", "replay"}},
	{"mcp", []string{"mcp"}},
}

const verifyHelp = `how to verify things
  look      xbx shot (tiny 320x180 PNG, about 80 image tokens; --size half 300, full 1200 only when detail matters)
  state     xbx status --screen (map, frame counters, and the screen id = the top menu widget): no picture needed
  act+look  xbx step A (press, wait, shot in one call); in a script: look, or run --look-every N
  bookmark  xbx scene save a30_cliff --note "where and why": reload it any time with scene load
  then open the PNG path the command printed (Read tool or an image viewer)`

func shortSummary(s string) string {
	for _, sep := range []string{"; ", " (", ", or ", ": "} {
		if i := strings.Index(s, sep); i > 20 {
			s = s[:i]
		}
	}
	if len(s) > 78 {
		if i := strings.LastIndex(s[:75], " "); i > 40 {
			s = s[:i]
		} else {
			s = s[:75]
		}
	}
	return s
}

// printSurface is `xbx help` with no command.
func printSurface(w io.Writer) {
	fmt.Fprintln(w, "xbx - drive the Halo720 console from the PC. One command per call, no daemon. xbx help COMMAND, or COMMAND --help, gives the details.")
	fmt.Fprintln(w, "State: agent/ (seat.lock, xbx.log.tsv, one line per command); tunables and tables: tools/xbx/data/*.tsv.")
	fmt.Fprintln(w, "Global flags: --ticket N (or env XBX_TICKET), --json, --timeout D. Exit: 0 ok, 1 failed, 2 refused (nothing sent), 3 console down.")
	used := map[string]bool{}
	for _, g := range surfaceGroups {
		fmt.Fprintf(w, "\n%s\n", g.Title)
		for _, n := range g.Cmds {
			c, ok := registry[n]
			if !ok {
				continue
			}
			used[n] = true
			fmt.Fprintf(w, "  %-12s %s\n", n, shortSummary(c.Summary))
		}
	}
	var rest []string
	for _, n := range sortedNames() {
		if !used[n] {
			rest = append(rest, n)
		}
	}
	if len(rest) > 0 {
		sort.Strings(rest)
		fmt.Fprintln(w, "\nother")
		for _, n := range rest {
			fmt.Fprintf(w, "  %-12s %s\n", n, shortSummary(registry[n].Summary))
		}
	}
	fmt.Fprintf(w, "\n%s\n\nxbx help play: the play card (controls, walking, cheats, bookmarks, the way to a level).\n", verifyHelp)
}

const (
	playBegin = "<!-- play-card:begin -->"
	playEnd   = "<!-- play-card:end -->"
)

// playCard reads the card from docs/modules/tooling.md (one copy: the repo's).
func playCard() (string, error) {
	p, err := repoFile("docs/modules/tooling.md")
	if err != nil {
		return "", err
	}
	b, err := os.ReadFile(p)
	if err != nil {
		return "", err
	}
	return extractPlayCard(string(b))
}

func extractPlayCard(doc string) (string, error) {
	i := strings.Index(doc, playBegin)
	j := strings.Index(doc, playEnd)
	if i < 0 || j < i {
		return "", fmt.Errorf("docs/modules/tooling.md has no play card between %s and %s", playBegin, playEnd)
	}
	card := strings.TrimSpace(doc[i+len(playBegin) : j])
	card = strings.ReplaceAll(card, "**", "")
	return card, nil
}

func printPlay(out, errw io.Writer) int {
	card, err := playCard()
	if err != nil {
		fmt.Fprintf(errw, "xbx: %v\n", err)
		return ExitFailed
	}
	fmt.Fprintln(out, card)
	return ExitOK
}
