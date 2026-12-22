package main

import (
	"io"
	"os"
	"strings"
)

// xbx help: the whole tool surface on one screen, grouped, and `xbx help play`: the play card.

// surfaceGroups is title|cmd,cmd,... per line: the `xbx help` screen, grouped.
const surfaceGroups = `seat (one agent drives the console at a time)|seat take,seat status,seat release
link and status|status,wait,log
memory and toggles|peek,poke,sym,codemap,ram,toggle,writes
files|ls,get,put,install,rm,hash,launch,relaunch,reboot
input and pictures|press,pad,shot,step
scenes and maps|scene ls,scene load,scene save,map,menu
scripts|run,replay
crash and telemetry|crash status,crash dump,telem ls,telem pull,telem tail,bench
outputs and cleanup|gc,keep`

const outputsHelp = `outputs: xbx gc [--dry-run] cleans per data/gc.tsv; xbx keep PATH --note "why" pins evidence.`

const verifyHelp = `verify: xbx shot (tiny/half/full), xbx status --screen, xbx step A, xbx scene save NAME.`

func printSurface(w io.Writer) {
	xfp(w, "xbx - Halo720 console CLI (xbx help COMMAND for details; tables in tools/xbx/data/*.tsv).\nFlags: --ticket N, --json, --timeout D, --bind IP. Exit: 0 ok, 1 fail, 2 refused, 3 down, 4 CRASHED.\n")
	used := xmb{}
	for _, line := range xsplit(surfaceGroups, "\n") {
		title, cmds, _ := xcut(line, "|")
		xfp(w, "\n%s\n", title)
		for _, n := range xsplit(cmds, ",") {
			if c, ok := registry[n]; ok {
				used[n] = true
				xfp(w, "  %-13s %s\n", n, c.Short)
			}
		}
	}
	rest := ""
	for _, n := range sortedNames() {
		if !used[n] {
			rest += xsp("  %-13s %s\n", n, registry[n].Short)
		}
	}
	if rest != "" {
		xfp(w, "%s", "\nother\n"+rest)
	}
	xfp(w, "\n%s\n%s\nxbx help play: play card.\n", verifyHelp, outputsHelp)
}

// playCard reads the card from docs/modules/tooling.md (one copy: the repo's).
func playCard() (card string, err error) {
	p, err := repoFile("docs/modules/tooling.md")
	if err != nil {
		return
	}
	b, err := os.ReadFile(p)
	if err != nil {
		return
	}
	return extractPlayCard(string(b))
}

func extractPlayCard(doc string) (string, error) {
	_, rest, ok := xcut(doc, "<!-- play-card:begin -->")
	card, _, ok2 := xcut(rest, "<!-- play-card:end -->")
	if !ok || !ok2 {
		return "", xef("docs/modules/tooling.md has no play card between the play-card markers")
	}
	return strings.ReplaceAll(strings.TrimSpace(card), "**", ""), nil
}

func printPlay(out, errw io.Writer) int {
	card, err := playCard()
	if err != nil {
		xfp(errw, "xbx: %v\n", err)
		return ExitFailed
	}
	xfp(out, "%s\n", card)
	return ExitOK
}
