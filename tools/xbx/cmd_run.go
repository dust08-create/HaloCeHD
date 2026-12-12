package main

import (
	"flag"
	"fmt"
	"os"
)

func runCmd(c *Ctx, pos []string, lookEvery int, keep bool, size string, replay bool) int {
	if len(pos) != 1 {
		return c.Refuse("usage", "want: run SCRIPT (a text file of xbx command lines)", nil)
	}
	b, err := os.ReadFile(pos[0])
	if err != nil {
		return c.Refuse("no-script", err.Error(), nil)
	}
	lines, err := parseScript(string(b))
	if err != nil {
		return c.Refuse("bad-script", pos[0]+": "+err.Error(), nil)
	}
	if len(lines) == 0 {
		return c.Refuse("bad-script", pos[0]+" has no commands", nil)
	}
	if _, err := sizeCode(size); err != nil {
		return c.Refuse("bad-size", err.Error(), nil)
	}
	if replay && lookEvery == 0 {
		lookEvery = 1
	}
	o := runOpts{LookEvery: lookEvery, KeepGoing: keep, Size: size}
	if !c.JSON {
		o.Progress = func(s StepLog) {
			mark := "ok"
			if s.Code != 0 {
				mark = fmt.Sprintf("FAIL %d", s.Code)
			}
			c.Errorf("step %d %s %.0f ms: %s\n", s.Step, mark, s.MS, s.Text)
		}
	}
	sum := c.runScript(pos[0], lines, o)
	c.Detail = fmt.Sprintf("%d steps %.1fs looks=%d", len(sum.Steps), sum.WallS, len(sum.Looks))
	c.Emit(sum, sum.text())
	if sum.OK {
		return ExitOK
	}
	last := sum.Steps[len(sum.Steps)-1]
	if last.Code == ExitDown || last.Code == ExitCrashed {
		return last.Code
	}
	return ExitFailed
}

const scriptHelp = `
A script is a text file of xbx command lines, one per line (# starts a comment; "quotes" keep a word
together), run in one process: a script line and a live command are the same thing, so anything you
type live works in a script. Besides every xbx command (press, pad, step, toggle, scene load, map,
wait COND ...) it has:
  look [SIZE]          a picture (tiny by default), saved as <run>_sNN_fFRAME.png: the step number and
                       the console frame are in the name, and the summary lists the paths
  wait N               pause N console frames (60 per second); wait with a condition is the xbx wait
  sleep DURATION       pause on the PC clock (500ms, 2s)
  expect map LEVEL     stop unless the console's map is LEVEL
  expect screen ID     stop unless the top UI widget is ID
The first line that fails (exit code not 0) stops the run unless --keep-going. The run summary lists
every step and the look paths: open two or three of them to confirm the script flowed as intended
(right menu, right level, the effect on screen) without running it again.`

func init() {
	register(&Cmd{
		Name:    "run",
		Short:   "run a script of xbx command lines",
		Summary: "run a script of xbx command lines in one process; look steps save pictures, the summary lists their paths",
		Usage:   "xbx --ticket N run SCRIPT [--look-every N] [--size S] [--keep-going]",
		Help: `
Runs SCRIPT line by line.` + scriptHelp + `

--look-every N takes a tiny picture after every Nth step (besides the look steps).

Example:
  xbx --ticket 632 run tools/xbx/scripts/camo.xbx
  xbx --ticket 632 run tools/xbx/scripts/menu_a30.xbx --look-every 3

Exit codes: 0 every step ok; 1 a step failed (the run stopped); 2 refused (no script, bad script); 3 console down; 4 the game CRASHED and was relaunched (JSON crashed true: the owner relaunches; xbx status shows the build; there is no crash record).`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			every := fs.Int("look-every", 0, "a picture after every Nth step")
			keep := fs.Bool("keep-going", false, "do not stop at a failed step")
			size := fs.String("size", "tiny", "size of the look-every pictures")
			return func(c *Ctx, pos []string) int { return runCmd(c, pos, *every, *keep, *size, false) }
		},
	})
	register(&Cmd{
		Name:    "replay",
		Short:   "run a script and look after every step",
		Summary: "run a script and look after every step: the check that a recorded flow still goes the same way",
		Usage:   "xbx --ticket N replay SCRIPT [--look-every N] [--size S] [--keep-going]",
		Help: `
Runs SCRIPT exactly as run does, with a picture after every step (--look-every 1) unless you give
another N. Use it to re-check a flow you wrote earlier: the summary lists one picture per step.` + scriptHelp + `

Example:
  xbx --ticket 632 replay tools/xbx/scripts/camo.xbx

Exit codes: as run.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			every := fs.Int("look-every", 0, "a picture after every Nth step (default 1)")
			keep := fs.Bool("keep-going", false, "do not stop at a failed step")
			size := fs.String("size", "tiny", "size of the pictures")
			return func(c *Ctx, pos []string) int { return runCmd(c, pos, *every, *keep, *size, true) }
		},
	})
}
