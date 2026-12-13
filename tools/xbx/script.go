package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"
)

// Scripts: a text file of xbx command lines, one per line, run in one process (xbx run FILE). A
// script line and a live command are the same thing. Blank lines and # comments are skipped; text
// in "double" or 'single' quotes is one word. Besides every xbx command (press, pad, step, toggle,
// scene load, map, wait ...) a script has:
//   look [SIZE] [LABEL]    a picture (tiny by default) saved as <run>_sNN_fFRAME.png; the run summary lists it
//   wait N                 pause N console frames (60 per second)
//   sleep DURATION         pause on the PC clock (500ms, 2s)
//   expect map LEVEL       stop the run unless the console's map is LEVEL
//   expect screen ID       stop the run unless the screen id (top UI widget) is ID

// ScriptLine is one command of a script.
type ScriptLine struct {
	N    int      // line number in the file
	Text string   // as written
	Args []string // the words
}

func tokenize(s string) ([]string, error) {
	var out []string
	var cur strings.Builder
	in := false
	var q rune
	for _, r := range s {
		switch {
		case q != 0:
			if r == q {
				q = 0
			} else {
				cur.WriteRune(r)
			}
		case r == '"' || r == '\'':
			q, in = r, true
		case r == ' ' || r == '\t' || r == '\r':
			if in || cur.Len() > 0 {
				out = append(out, cur.String())
				cur.Reset()
				in = false
			}
		default:
			cur.WriteRune(r)
		}
	}
	if q != 0 {
		return nil, fmt.Errorf("unterminated quote in %q", s)
	}
	if in || cur.Len() > 0 {
		out = append(out, cur.String())
	}
	return out, nil
}

// parseScript reads the lines. A # starts a comment when it begins a word.
func parseScript(src string) ([]ScriptLine, error) {
	var out []ScriptLine
	for i, ln := range strings.Split(src, "\n") {
		ln = strings.TrimRight(ln, "\r")
		if t := strings.TrimSpace(ln); t == "" || strings.HasPrefix(t, "#") {
			continue
		}
		if j := strings.Index(ln, " #"); j >= 0 && !strings.ContainsAny(ln[:j], `"'`) {
			ln = ln[:j]
		}
		w, err := tokenize(ln)
		if err != nil {
			return nil, fmt.Errorf("line %d: %v", i+1, err)
		}
		if len(w) == 0 {
			continue
		}
		switch w[0] {
		case "run", "replay", "mcp", "help":
			return nil, fmt.Errorf("line %d: %q cannot be used inside a script", i+1, w[0])
		}
		out = append(out, ScriptLine{N: i + 1, Text: strings.TrimSpace(ln), Args: w})
	}
	return out, nil
}

// StepLog is one executed line.
type StepLog struct {
	Step   int     `json:"step"`
	Line   int     `json:"line"`
	Text   string  `json:"text"`
	Code   int     `json:"code"`
	MS     float64 `json:"ms"`
	Look   string  `json:"look,omitempty"`
	Frame  uint32  `json:"frame,omitempty"`
	Detail string  `json:"detail,omitempty"`
}

// RunSummary is the result of a script.
type RunSummary struct {
	OK      bool      `json:"ok"`
	Script  string    `json:"script"`
	Steps   []StepLog `json:"steps"`
	Looks   []string  `json:"looks"`
	WallS   float64   `json:"wall_s"`
	Failed  int       `json:"failed_step,omitempty"`
	Crashed bool      `json:"crashed,omitempty"`
}

func (r RunSummary) text() string {
	var b strings.Builder
	for _, s := range r.Steps {
		mark := "ok  "
		if s.Code != 0 {
			mark = fmt.Sprintf("FAIL %d", s.Code)
		}
		fmt.Fprintf(&b, "step %2d (line %d) %-6s %6.0f ms  %s", s.Step, s.Line, mark, s.MS, s.Text)
		if s.Detail != "" && s.Code != 0 {
			fmt.Fprintf(&b, "\n         %s", s.Detail)
		}
		b.WriteString("\n")
	}
	state := "done"
	if !r.OK {
		state = fmt.Sprintf("STOPPED at step %d", r.Failed)
	}
	fmt.Fprintf(&b, "%s: %d steps in %.1f s\n", state, len(r.Steps), r.WallS)
	if len(r.Looks) > 0 {
		b.WriteString("looks (open two or three to check the script flowed as intended):\n")
		for _, l := range r.Looks {
			fmt.Fprintf(&b, "  %s\n", l)
		}
	}
	return b.String()
}

// runOpts are the run's options.
type runOpts struct {
	LookEvery int
	KeepGoing bool
	Size      string
	Progress  func(StepLog)
}

// sub runs one xbx command line in this process and parses its --json answer.
func (c *Ctx) sub(args []string) (code int, res map[string]any, errText string) {
	pre := []string{"--json"}
	if c.Ticket != "" {
		pre = append(pre, "--ticket", c.Ticket)
	}
	if c.Timeout > 0 {
		pre = append(pre, "--timeout", c.Timeout.String())
	}
	var o, e bytes.Buffer
	code = realMain(append(pre, args...), &o, &e)
	res = map[string]any{}
	if o.Len() > 0 {
		json.Unmarshal(o.Bytes(), &res)
	}
	et := strings.TrimSpace(e.String())
	if m, ok := res["error"].(string); ok && et == "" {
		et = m
	}
	if m, ok := res["message"].(string); ok && et == "" {
		et = m
	}
	return code, res, et
}

// lookNamed takes a picture and names the file <run>_sNN_fFRAME.png.
func (c *Ctx) lookNamed(run string, step int, size string) (path string, frame uint32, code int, errText string) {
	if size == "" {
		size = "tiny"
	}
	name := fmt.Sprintf("%s_s%02d", run, step)
	code, res, et := c.sub([]string{"shot", "--size", size, "--name", name})
	if code != 0 {
		return "", 0, code, et
	}
	p, _ := res["path"].(string)
	if r, ok := res["result"].(map[string]any); ok {
		if sh, ok := r["shot"].(map[string]any); ok {
			if f, ok := sh["frame"].(float64); ok {
				frame = uint32(f)
			}
		}
	}
	if p != "" && frame != 0 {
		np := strings.TrimSuffix(p, ".png") + fmt.Sprintf("_f%d.png", frame)
		if os.Rename(p, np) == nil {
			p = np
		}
	}
	return p, frame, 0, ""
}

// runScript executes the lines in order; the first failing line stops the run unless KeepGoing.
func (c *Ctx) runScript(path string, lines []ScriptLine, o runOpts) RunSummary {
	t0 := time.Now()
	base := strings.TrimSuffix(filepath.Base(path), filepath.Ext(path))
	run := fmt.Sprintf("run_%s_%s", nameBad.ReplaceAllString(base, "_"), time.Now().Format("150405"))
	sum := RunSummary{OK: true, Script: path}
	step := 0
	fail := func(sl StepLog) {
		sum.OK = false
		if sl.Code == ExitCrashed {
			sum.Crashed = true
		}
		if sum.Failed == 0 {
			sum.Failed = sl.Step
		}
	}
	for _, ln := range lines {
		step++
		sl := StepLog{Step: step, Line: ln.N, Text: ln.Text}
		t1 := time.Now()
		a := ln.Args
		switch a[0] {
		case "look":
			size := ""
			if len(a) > 1 {
				size = a[1]
			}
			p, f, code, et := c.lookNamed(run, step, size)
			sl.Code, sl.Look, sl.Frame, sl.Detail = code, p, f, et
			if p != "" {
				sum.Looks = append(sum.Looks, p)
			}
		case "wait":
			n, err := strconv.Atoi(strings.Join(a[1:], ""))
			if len(a) != 2 || err != nil {
				code, res, et := c.sub(a) // not a frame count: the xbx wait command (conditions on the console state)
				_ = res
				sl.Code, sl.Detail = code, et
				break
			}
			if n < 0 {
				sl.Code, sl.Detail = ExitRefused, "wait N: N is a number of console frames (0 or more)"
				break
			}
			if n > 0 {
				sl.Code, sl.Detail = c.waitFrames(n)
			}
		case "sleep":
			d, err := time.ParseDuration(strings.Join(a[1:], ""))
			if len(a) != 2 || err != nil || d < 0 || d > time.Minute {
				sl.Code, sl.Detail = ExitRefused, "sleep DURATION: for example 500ms or 2s (at most 1m)"
				break
			}
			time.Sleep(d)
		case "expect":
			sl.Code, sl.Detail = c.expect(a[1:])
		default:
			code, res, et := c.sub(a)
			sl.Code, sl.Detail = code, et
			if r, ok := res["result"].(map[string]any); ok {
				if sh, ok := r["shot"].(map[string]any); ok {
					if p, _ := sh["path"].(string); p != "" {
						sl.Look = p
						sum.Looks = append(sum.Looks, p)
					}
				}
			}
		}
		sl.MS = ms(time.Since(t1))
		sum.Steps = append(sum.Steps, sl)
		if sl.Code != 0 {
			fail(sl)
			if o.Progress != nil {
				o.Progress(sl)
			}
			if !o.KeepGoing {
				break
			}
			continue
		}
		if o.LookEvery > 0 && a[0] != "look" && step%o.LookEvery == 0 && sl.Look == "" {
			p, f, code, et := c.lookNamed(run, step, o.Size)
			if code == 0 && p != "" {
				sum.Looks = append(sum.Looks, p)
				sum.Steps[len(sum.Steps)-1].Look, sum.Steps[len(sum.Steps)-1].Frame = p, f
				sl.Look = p
			} else if et != "" {
				sum.Steps[len(sum.Steps)-1].Detail = "look failed: " + et
			}
		}
		if o.Progress != nil {
			o.Progress(sl)
		}
	}
	sum.WallS = time.Since(t0).Seconds()
	return sum
}

// expect checks the console's map or screen id against the script's claim.
func (c *Ctx) expect(a []string) (int, string) {
	if len(a) != 2 || (a[0] != "map" && a[0] != "screen") {
		return ExitRefused, "expect map LEVEL  or  expect screen ID"
	}
	args := []string{"status"}
	if a[0] == "screen" {
		args = append(args, "--screen")
	}
	code, res, et := c.sub(args)
	if code != 0 {
		return code, et
	}
	got := ""
	if a[0] == "map" {
		if st, ok := res["status"].(map[string]any); ok {
			got, _ = st["map"].(string)
		}
	} else if sc, ok := res["screen"].(map[string]any); ok {
		got, _ = sc["id"].(string)
	}
	if got != a[1] {
		return ExitFailed, fmt.Sprintf("expected %s %q, the console shows %q", a[0], a[1], got)
	}
	return 0, ""
}

// waitFrames waits N console frames: it reads the console's Present counter (status) and waits on
// the console until the counter has advanced by N, so a slow or stalled console waits longer and
// the count is the console's, not the PC clock's. A console that stops ticking fails the wait.
// waitFramesSlack is added to twice the nominal time of N frames to give the wait's timeout; tests shorten it so a frozen console fails fast.
var waitFramesSlack = 20 * time.Second

func (c *Ctx) waitFrames(n int) (code int, et string) {
	code, res, et := c.sub([]string{"status"})
	if code != 0 {
		return code, et
	}
	st, _ := res["status"].(map[string]any)
	p, ok := st["presents"].(float64)
	if !ok {
		return ExitFailed, "wait N: the status reply has no presents counter"
	}
	cc := *c
	if need := time.Duration(n)*time.Second/60*2 + waitFramesSlack; cc.Timeout < need {
		cc.Timeout = need
	}
	code, _, et = cc.sub([]string{"wait", fmt.Sprintf("presents>=%d", uint32(p)+uint32(n))})
	return code, et
}
