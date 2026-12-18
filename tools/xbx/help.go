package main

import (
	"io"
	"os"
	"strings"
)

// xbx help: the whole tool surface on one screen, grouped, and `xbx help play`: the play card.

// surfaceGroups is title|cmd,cmd,... per line: the `xbx help` screen, grouped.
const surfaceGroups = `seat (one agent drives the console at a time)|seat take,seat status,seat release
link and status|link hello,link probe,status,wait,log
memory and toggles|peek,poke,sym,prof,codemap,ram,toggle,writes,saves
files and deploy|ls,get,put,install,rm,df,hash,deploy,launch,relaunch,reboot,good show,good set
input and pictures|press,pad,shot,step,queue
scenes and maps|scene ls,scene load,scene save,map,menu
scripts and bundles|run,replay,bundle ls,bundle pull,bundle replay
crash and telemetry|crash status,crash dump,crash ls,crash pull,crash decode,crash mem,crash bt,crash rings,recover status,recover dump,recover resume,telem ls,telem pull,telem tail,bench
outputs and cleanup|gc,keep`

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

func printSurface(w io.Writer) {
	xfp(w, "xbx - drive the Halo720 console from the PC. One command per call, no daemon. xbx help COMMAND, or COMMAND --help, gives the details.\nState: agent/ (seat.lock, xbx.log.tsv, one line per command); tunables and tables: tools/xbx/data/*.tsv.\nGlobal flags: --ticket N (or env XBX_TICKET), --json, --timeout D, --bind IP (the PC adapter address). Exit: 0 ok, 1 failed, 2 refused (nothing sent), 3 console down, 4 the game CRASHED (JSON: crashed true; the owner relaunches; xbx status shows the build; no crash record).\n")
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
	xfp(w, "\n%s\n\n%s\n\nxbx help play: the play card (controls, walking, cheats, bookmarks, the way to a level).\n", verifyHelp, outputsHelp)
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
