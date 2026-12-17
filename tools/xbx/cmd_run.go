package main

import (
	"flag"
	"fmt"
	"os"
	"path/filepath"
	"strings"
)

func runCmd(c *Ctx, pos []string, lookEvery int, keep bool, size string, replay bool, tag string, noLink, resume bool) int {
	if len(pos) != 1 {
		return c.Refuse("usage", "want: run SCRIPT or run LOCAL.xbe")
	}
	if !replay && strings.HasSuffix(strings.ToLower(pos[0]), ".xbe") {
		return runXbe(c, pos[0], tag, noLink, resume)
	}
	b, err := os.ReadFile(pos[0])
	if err != nil {
		return c.RefuseErr("no-script", err)
	}
	lines, err := parseScript(string(b))
	if err != nil {
		return c.Refuse("bad-script", pos[0]+": "+err.Error())
	}
	if len(lines) == 0 {
		return c.Refuse("bad-script", pos[0]+" has no commands")
	}
	if _, err := sizeCode(size); err != nil {
		return c.RefuseErr("bad-size", err)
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

// runTarget maps a local xbe to h720dev/xbx/<basename>.xbe, enforcing relaunch's 47-char limit.
func runTarget(local string) (string, error) {
	base := filepath.Base(local)
	if len(base) <= len(".xbe") || !strings.HasSuffix(strings.ToLower(base), ".xbe") {
		return "", fmt.Errorf("%s: run takes a local .xbe file", local)
	}
	remote := "h720dev/xbx/" + base
	if len(remote) > 47 {
		return "", fmt.Errorf("%s: staged as %s (%d chars, relaunch max 47): rename shorter", local, remote, len(remote))
	}
	return remote, nil
}

func runXbe(c *Ctx, local, tag string, noLink, resume bool) int {
	remote, err := runTarget(local)
	if err != nil {
		return c.RefuseErr("bad-target", err)
	}
	if err := checkRemoteName(remote); err != nil {
		return c.RefuseErr("bad-name", err)
	}
	files, err := localFiles(local, remote, false)
	if err != nil {
		return c.RefuseErr("bad-file", err)
	}
	ftag := xbeTag(remote)
	stag, rc := c.checkTargetLink(ftag, tag, filepath.Dir(local), "runs", noLink)
	if rc != ExitOK {
		return rc
	}
	if ftag == "" && tag == "" && !noLink {
		c.Errorf("xbx: no build tag in %s and no --tag: cannot check the xbx link before running it\n", filepath.Base(local))
	}
	return c.withSession(func(s *Session) int {
		var rotated []string
		if rc := c.makeRoomFor(s, files, &rotated); rc != ExitOK {
			return rc
		}
		res, err := s.PutFiles(files, resume)
		if err != nil {
			return c.TransferFail(s, err, "put")
		}
		if ftag != "" && keepDeploySyms(filepath.Dir(local), ftag) {
			noteConsoleTag("put:"+strings.ToLower(remote), ftag, ftag)
		}
		was := s.Hello.Tag
		r, err := s.Relaunch(remote, tag, 0, 0)
		if err != nil {
			c.Errorf("xbx: %s is staged on the console; retry with: xbx relaunch %s\n", remote, remote)
			return c.Fatal(s, err)
		}
		var b strings.Builder
		writeRotated(&b, rotated)
		if res.Files == 0 {
			fmt.Fprintf(&b, "%s already on the console, nothing sent\n", remote)
		} else {
			fmt.Fprintf(&b, "put %s (%d bytes: %s)\n", remote, res.Stats.Bytes, res.Stats.String())
		}
		return c.emitRelaunch(r, was, ftag, stag, "remote="+remote+" ", b.String(), M{
			"local": local, "remote": remote, "put_files": res.Files, "put_bytes": res.Stats.Bytes, "resumed": res.Resumed,
		})
	})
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

func runSetup(replay bool) func(*flag.FlagSet) func(*Ctx, []string) int {
	return func(fs *flag.FlagSet) func(*Ctx, []string) int {
		every := fs.Int("look-every", 0, "a picture after every Nth step")
		keep := fs.Bool("keep-going", false, "do not stop at a failed step")
		size := fs.String("size", "tiny", "size of the pictures")
		var tag string
		var noLink, resume bool
		if !replay {
			fs.StringVar(&tag, "tag", "", "xbe: demand this build tag")
			fs.BoolVar(&noLink, "no-link", false, "xbe: run without xbx link anyway")
			fs.BoolVar(&resume, "resume", false, "xbe: skip upload if already on console")
		}
		return func(c *Ctx, pos []string) int {
			return runCmd(c, pos, *every, *keep, *size, replay, tag, noLink, resume)
		}
	}
}

func init() {
	register(&Cmd{
		Name:  "run",
		Short: "run an xbx script or stage+relaunch a local .xbe",
		Usage: "xbx --ticket N run SCRIPT|LOCAL.xbe [--tag TAG] [--no-link] [--resume] [--look-every N] [--size S] [--keep-going]",
		Help: `
When given a local .xbe file, stages it as h720dev/xbx/<basename>.xbe and relaunches it in one session
(same #823 link check, put checks, and relaunch checks as put + relaunch; --tag, --no-link, --resume).
Otherwise runs SCRIPT line by line.` + scriptHelp + `

--look-every N takes a tiny picture after every Nth step (besides the look steps).

Example:
  xbx --ticket 764 run builds/t764dev4.xbe
  xbx --ticket 764 run --resume builds/t764dev4.xbe
  xbx --ticket 632 run tools/xbx/scripts/camo.xbx
  xbx --ticket 632 run tools/xbx/scripts/menu_a30.xbx --look-every 3

Exit codes: 0 ok; 1 failed; 2 refused (bad file/script/name, no seat, no xbx link); 3 console down; 4 CRASHED.`,
		Setup: runSetup(false),
	})
	register(&Cmd{
		Name:  "replay",
		Short: "run a script and look after every step",
		Usage: "xbx --ticket N replay SCRIPT [--look-every N] [--size S] [--keep-going]",
		Help: `
Runs SCRIPT exactly as run does, with a picture after every step (--look-every 1) unless you give
another N. Use it to re-check a flow you wrote earlier: the summary lists one picture per step.` + scriptHelp + `

Example:
  xbx --ticket 632 replay tools/xbx/scripts/camo.xbx

Exit codes: as run.`,
		Setup: runSetup(true),
	})
}
