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
	{"memory and toggles", []string{"peek", "poke", "sym", "prof", "codemap", "ram", "toggle", "writes", "saves"}},
	{"files and deploy", []string{"ls", "get", "put", "install", "rm", "df", "hash", "deploy", "launch", "relaunch", "reboot", "good show", "good set"}},
	{"input and pictures", []string{"press", "pad", "shot", "step", "queue"}},
	{"scenes and maps", []string{"scene ls", "scene load", "scene save", "map", "menu"}},
	{"scripts and bundles", []string{"run", "replay", "bundle ls", "bundle pull", "bundle replay"}},
	{"crash and telemetry", []string{"crash ls", "crash pull", "crash decode", "crash mem", "crash bt", "crash rings", "recover status", "recover dump", "recover resume", "telem ls", "telem pull", "telem tail", "bench"}},
	{"outputs and cleanup", []string{"gc", "keep"}},
}

const outputsHelp = `outputs and cleanup
  xbx cleans its own outputs as it writes them (caps in tools/xbx/data/gc.tsv): screenshots 300 MB / 3 days, pulls 200 MB / 14 days,
  ram captures 1 GB, the command log rotated at 20 MB, old builds and symbol copies by count. Oldest go first; nothing needs a script.
  xbx gc [--dry-run]   run every kind now and print before / freed / after
  xbx keep PATH --note "why"   pin a screenshot or pull as evidence (moved to agent/keep/, never cleaned): do this before a ticket needs it`

const verifyHelp = `how to verify things
  look      xbx shot (tiny 320x180 PNG, about 80 image tokens; --size half 300, full 1200 only when detail matters)
  state     xbx status --screen (map, frame counters, and the screen id = the top menu widget): no picture needed
  act+look  xbx step A (press, wait, shot in one call); in a script: look, or run --look-every N
  bookmark  xbx scene save a30_cliff --note "where and why": reload it any time with scene load
  then open the PNG path the command printed (Read tool or an image viewer)`

// printSurface is `xbx help` with no command.
func printSurface(w io.Writer) {
	fmt.Fprintln(w, "xbx - drive the Halo720 console from the PC. One command per call, no daemon. xbx help COMMAND, or COMMAND --help, gives the details.")
	fmt.Fprintln(w, "State: agent/ (seat.lock, xbx.log.tsv, one line per command); tunables and tables: tools/xbx/data/*.tsv.")
	fmt.Fprintln(w, "Global flags: --ticket N (or env XBX_TICKET), --json, --timeout D, --bind IP (the PC adapter address). Exit: 0 ok, 1 failed, 2 refused (nothing sent), 3 console down, 4 the game CRASHED (JSON: crashed true; the owner relaunches; xbx status shows the build; no crash record).")
	used := map[string]bool{}
	for _, g := range surfaceGroups {
		fmt.Fprintf(w, "\n%s\n", g.Title)
		for _, n := range g.Cmds {
			c, ok := registry[n]
			if !ok {
				continue
			}
			used[n] = true
			fmt.Fprintf(w, "  %-13s %s\n", n, c.Short)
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
			fmt.Fprintf(w, "  %-13s %s\n", n, registry[n].Short)
		}
	}
	fmt.Fprintf(w, "\n%s\n\n%s\n\nxbx help play: the play card (controls, walking, cheats, bookmarks, the way to a level).\n", verifyHelp, outputsHelp)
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
