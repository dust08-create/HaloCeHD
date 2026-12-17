package main

import (
	"flag"
	"fmt"
	"os"
	"strings"
	"time"
)

// press, pad, shot, step: live driving. Each is one queue datagram on the console (drive.go).

type padFlags struct {
	port   *int
	hold   *int
	wait   *int
	ls, rs *string
	size   *string
	name   *string
	out    *string
	label  *string
	noWait *bool
}

func addPadFlags(fs *flag.FlagSet, withShot bool) *padFlags {
	f := &padFlags{
		port: fs.Int("port", 0, "controller port 0 to 3"),
		hold: fs.Int("hold", 0, "Presents (frames at 60 Hz) the input is held (default: data/timings.tsv press_hold_frames)"),
		ls:   fs.String("ls", "", "left stick X,Y each -1..1 (0,1 = walk forward, 0,-1 back, -1,0 left)"),
		rs:   fs.String("rs", "", "right stick X,Y each -1..1 (1,0 = turn right, 0,1 = look up)"),
	}
	if withShot {
		f.wait = fs.Int("wait", -1, "Presents between the release and the picture (default: data/timings.tsv step_wait_frames)")
		f.size = fs.String("size", "tiny", "picture size: tiny 320x180, half 640x360, full 1280x720")
		f.name = fs.String("name", "", "PNG file name (default: a fresh name in the screenshots folder)")
		f.label = fs.String("label", "", "text added to the PNG file name")
	}
	return f
}

func (f *padFlags) state(pos []string) (PadState, error) {
	var st PadState
	for _, p := range pos {
		st.Buttons = append(st.Buttons, splitButtons(p)...)
	}
	var err error
	if st.LS, err = parseStick(*f.ls); err != nil {
		return st, err
	}
	st.RS, err = parseStick(*f.rs)
	return st, err
}

func loadPadDrive() (pm PadMap, t Timings, cfg driveCfg, err error) {
	if pm, err = loadPads(); err == nil {
		if t, err = loadTimings(); err == nil {
			cfg, err = loadDriveCfg(t)
		}
	}
	return
}

func runStep(c *Ctx, f *padFlags, pos []string, needPad, needShot bool, defaultShot bool) int {
	pm, _, cfg, err := loadPadDrive()
	if err != nil {
		return c.FailErr(err)
	}
	st, err := f.state(pos)
	if err != nil {
		return c.RefuseErr("bad-input", err)
	}
	hasInput := len(st.Buttons) > 0 || *f.ls != "" || *f.rs != ""
	if needPad && !hasInput {
		return c.Refuse("usage", "nothing to press: give buttons and/or --ls / --rs (names: see data/pads.tsv)")
	}
	if _, err := pm.encode(st); err != nil {
		return c.RefuseErr("bad-button", err)
	}
	o := StepOpts{Port: *f.port, Hold: *f.hold, Wait: cfg.StepWait, Done: f.noWait == nil || !*f.noWait}
	if o.Hold == 0 {
		o.Hold = cfg.PressHold
	}
	if f.wait != nil && *f.wait >= 0 {
		o.Wait = *f.wait
	}
	if hasInput {
		o.Pad = &st
	}
	if needShot || defaultShot {
		o.Size = "tiny"
		if f.size != nil {
			o.Size = *f.size
		}
		if _, err := sizeCode(o.Size); err != nil {
			return c.RefuseErr("bad-size", err)
		}
		if f.name != nil {
			o.Name, o.Label = *f.name, *f.label
		}
		if f.out != nil && *f.out != "" {
			if o.Name != "" {
				return c.Refuse("usage", "--out and --name cannot be used together")
			}
			if fi, err := os.Stat(*f.out); err == nil && fi.IsDir() {
				return c.Refuse("bad-out", *f.out+" is a directory: want a file path")
			}
			o.Out = *f.out
		}
	}
	return c.withSession(func(s *Session) int {
		r, err := s.Step(pm, c.Ticket, o)
		if err != nil {
			return c.Fatal(s, err)
		}
		prefix := ""
		if o.Pad != nil {
			prefix = fmt.Sprintf("pad port %d: %s held %d frames from frame %d\n", o.Port, padText(st), o.Hold, r.PadFrame)
		}
		return c.emitStep(r, prefix)
	})
}

func (c *Ctx) emitStep(r *StepRes, prefix string) int {
	path := ""
	if r.Shot != nil {
		s := r.Shot
		path = s.Path
		prefix += fmt.Sprintf("shot %s %dx%d at frame %d (%.0f ms)\n", s.Path, s.W, s.H, s.Frame, s.TotalMS)
		c.Detail = path
	}
	c.Emit(M{"ok": true, "result": r, "path": path, "presents": r.Presents}, prefix)
	return ExitOK
}

func padText(st PadState) string {
	p := append([]string(nil), st.Buttons...)
	if st.LS != (Stick{}) {
		p = append(p, fmt.Sprintf("ls=%.2f,%.2f", st.LS.X, st.LS.Y))
	}
	if st.RS != (Stick{}) {
		p = append(p, fmt.Sprintf("rs=%.2f,%.2f", st.RS.X, st.RS.Y))
	}
	return strings.Join(p, "+")
}

const padHelp = `
Input goes through the console's frame queue: it is stamped with the Present it applies at, so the
hold and the wait are counted in console frames (60 per second) whatever the link does. The console
has no real controller, so every input also sets the port's fake-pad bit (it clears itself after
120 s without input, or on a reboot). Button names are rows of tools/xbx/data/pads.tsv: UP DOWN LEFT
RIGHT START BACK L3 R3 A B X Y BLACK WHITE LT RT, and Halo's own names for them (JUMP MELEE ACTION
RELOAD SWAP GRENADE GRENADETYPE FIRE FLASHLIGHT CROUCH ZOOM). Join several with + (A+X).
Sticks: --ls X,Y and --rs X,Y, each axis -1..1 (left stick 0,1 walks forward; right stick 1,0
turns right). See: xbx help play.`

func init() {
	register(&Cmd{
		Name:  "press",
		Short: "press pad buttons one after another",
		Usage: "xbx --ticket N press BUTTONS... [--hold N] [--gap N] [--port N] [--shot SIZE]",
		Help: `
Presses each argument in turn: press A, then DOWN+A after the gap. Returns when the last one is
released. With --shot SIZE it takes a picture (tiny 320x180, half, full) one step_wait after the
last release and prints the PNG path.` + padHelp + `

Example:
  xbx --ticket 632 press DOWN DOWN A --shot tiny

Exit codes: 0 done; 1 the console refused or failed; 2 refused (bad button, no seat); 3 console down; 4 the game CRASHED and was relaunched (JSON crashed true: the owner relaunches; xbx status shows the build; there is no crash record).`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			f := addPadFlags(fs, false)
			gap := fs.Int("gap", -1, "Presents between two presses (default: data/timings.tsv press_gap_frames)")
			shot := fs.String("shot", "", "take a picture after the last press: tiny, half or full")
			wait := fs.Int("wait", -1, "Presents between the last release and the picture")
			return func(c *Ctx, pos []string) int {
				if len(pos) == 0 {
					return c.Refuse("usage", "press needs buttons: xbx press A or xbx press DOWN DOWN A")
				}
				pm, t, cfg, err := loadPadDrive()
				if err != nil {
					return c.FailErr(err)
				}
				hold, g := *f.hold, *gap
				if hold == 0 {
					hold = cfg.PressHold
				}
				if g < 0 {
					if g, err = t.Int("press_gap_frames"); err != nil {
						return c.FailErr(err)
					}
				}
				var seq []PadState
				for _, p := range pos {
					st := PadState{Buttons: splitButtons(p)}
					if _, err := pm.encode(st); err != nil {
						return c.RefuseErr("bad-button", err)
					}
					seq = append(seq, st)
				}
				if len(seq) > 14 {
					return c.Refuse("usage", "at most 14 presses per call (one queue datagram); use a script for more")
				}
				size := *shot
				if size != "" {
					if _, err := sizeCode(size); err != nil {
						return c.RefuseErr("bad-size", err)
					}
				}
				w := cfg.StepWait
				if *wait >= 0 {
					w = *wait
				}
				return c.withSession(func(s *Session) int {
					r, err := s.PressSeq(pm, c.Ticket, *f.port, seq, hold, g, size, w)
					if err != nil {
						return c.Fatal(s, err)
					}
					return c.emitStep(r, fmt.Sprintf("pressed %s on port %d (%d frames each, %d apart)\n", strings.Join(pos, " "), *f.port, hold, g))
				})
			}
		},
	})
	register(&Cmd{
		Name:  "pad",
		Short: "hold buttons or sticks for N frames",
		Usage: "xbx --ticket N pad [BUTTONS] [--ls X,Y] [--rs X,Y] [--for N] [--port N] [--no-wait] [--shot SIZE]",
		Help: `
Holds the given buttons and stick positions for --for frames (default press_hold_frames), then the
pad is released by the console itself. Waits for the hold to end unless --no-wait. At 60 frames a
second, --for 60 walks about one second.` + padHelp + `

Example:
  xbx --ticket 632 pad --ls 0,1 --for 90            walk forward 1.5 s
  xbx --ticket 632 pad --rs 1,0 --for 20 --shot tiny  turn right, then look
  xbx --ticket 632 pad FIRE --for 30                 fire for half a second

Exit codes: 0 done; 1 the console refused or failed; 2 refused (bad button or stick, no seat); 3 console down; 4 the game CRASHED and was relaunched (JSON crashed true: the owner relaunches; xbx status shows the build; there is no crash record).`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			f := addPadFlags(fs, true)
			hold := fs.Int("for", 0, "Presents (frames) to hold")
			f.noWait = fs.Bool("no-wait", false, "return at once, do not wait for the hold to end")
			shot := fs.String("shot", "", "take a picture after the hold: tiny, half or full")
			return func(c *Ctx, pos []string) int {
				if *hold > 0 {
					*f.hold = *hold
				}
				if *shot != "" {
					*f.size = *shot
				}
				return runStep(c, f, pos, true, *shot != "", false)
			}
		},
	})
	register(&Cmd{
		Name:  "shot",
		Short: "take a screenshot as a PNG on the PC",
		Usage: "xbx --ticket N shot [--size tiny|half|full] [--out PATH] [--name FILE]",
		Help: `
Grabs the front buffer on the console (the GPU scales it down), fetches it over the link and saves it as
a PNG in HaloCeHD/screenshots (local only, never in the repo; XBX_SHOTS overrides the folder; --out PATH
writes directly to PATH, creating parent directories). The path is printed (and is "path" in --json):
open it with your image viewer or the Read tool.
Sizes and what they cost an agent that looks at them: tiny 320x180 (about 80 image tokens, the
default), half 640x360 (about 300), full 1280x720 (about 1200; use it only when detail matters).
Needs a build with the frame queue (S6, #631).

Example:
  xbx --ticket 632 shot
  xbx --ticket 632 shot --size half --name a30_cliff_check
  xbx --ticket 632 shot --size full --out tmp/a30_check.png

Exit codes: 0 saved; 1 the console failed the grab; 2 refused (bad size, no seat); 3 console down; 4 the game CRASHED and was relaunched (JSON crashed true: the owner relaunches; xbx status shows the build; there is no crash record).`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			f := addPadFlags(flag.NewFlagSet("shot", flag.ContinueOnError), true) // the input flags are not offered; the pointers stay valid
			fs.StringVar(f.size, "size", "tiny", "picture size: tiny 320x180, half 640x360, full 1280x720")
			fs.StringVar(f.name, "name", "", "PNG file name (default: a fresh name in the screenshots folder)")
			f.out = fs.String("out", "", "write the PNG to this exact path instead of the screenshots folder")
			fs.StringVar(f.label, "label", "", "text added to the PNG file name")
			return func(c *Ctx, pos []string) int {
				if len(pos) > 0 {
					return c.Refuse("usage", "shot takes no arguments (see: xbx shot --help)")
				}
				*f.wait = 0
				return runStep(c, f, nil, false, true, true)
			}
		},
	})
	register(&Cmd{
		Name:  "step",
		Short: "press, wait N frames, take a shot in one call",
		Usage: "xbx --ticket N step [BUTTONS] [--ls X,Y] [--rs X,Y] [--hold N] [--wait N] [--size tiny|half|full]",
		Help: `
The agent's loop: press (held --hold frames), wait --wait frames after the release, grab a picture
(tiny by default) and save it. One call acts and sees. Without buttons or sticks it is just a shot
after --wait frames.` + padHelp + `

Example:
  xbx --ticket 632 step DOWN
  xbx --ticket 632 step --ls 0,1 --hold 60 --wait 5       walk forward a second, look

Exit codes: 0 done; 1 the console refused or failed; 2 refused; 3 console down; 4 the game CRASHED and was relaunched (JSON crashed true: the owner relaunches; xbx status shows the build; there is no crash record).`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			f := addPadFlags(fs, true)
			return func(c *Ctx, pos []string) int { return runStep(c, f, pos, false, true, true) }
		},
	})
}

// PressSeq queues presses one after another in one datagram (each hold + gap frames after the
// previous one) and an optional shot after the last, then waits for the picture or the last release.
func (s *Session) PressSeq(pm PadMap, ticket string, port int, seq []PadState, hold, gap int, size string, wait int) (*StepRes, error) {
	cfg, err := s.driveCfg()
	if err != nil {
		return nil, err
	}
	if port < 0 || port > 3 || hold < 1 || hold > 0xFFFF {
		return nil, fmt.Errorf("port %d / hold %d out of range", port, hold)
	}
	t0 := time.Now()
	var es []qEntry
	at := uint32(1)
	var lastID uint32
	var lastEnd uint32
	for _, p := range seq {
		d, err := pm.encode(p)
		if err != nil {
			return nil, err
		}
		lastID = nextQID()
		es = append(es, qEntry{Frame: at, ID: lastID, Kind: qkPad, Fl: qfRel | qfMask, A: uint16(port), B: uint32(hold), D: d})
		lastEnd = at + uint32(hold)
		at += uint32(hold + gap)
	}
	var shotID uint32
	if size != "" {
		code, err := sizeCode(size)
		if err != nil {
			return nil, err
		}
		shotID = nextQID()
		es = append(es, qEntry{Frame: lastEnd + uint32(wait), ID: shotID, Kind: qkShot, Fl: qfRel, A: code, B: shotID})
		lastID = shotID
	}
	dl := s.Soon().Add(time.Duration(at+uint32(wait))*time.Second/time.Duration(cfg.PresentHz) + cfg.HoldSlack)
	ack, err := s.X.Queue(es, dl)
	if err != nil {
		return nil, err
	}
	r, q, err := s.X.WaitResult(lastID, qWait{Poll: cfg.Poll}, dl)
	if err != nil {
		return nil, s.crashOr(err, "the presses")
	}
	for _, x := range q.Res {
		for _, e := range es {
			if x.ID == e.ID && x.St != 0 {
				return nil, fmt.Errorf("the console refused an entry: %s", qResultText(e.Kind, x.St))
			}
		}
	}
	res := &StepRes{PadFrame: ack.Presents}
	res.Shot, res.Presents, err = s.finishDrive(cfg, q, r, shotID != 0, ack.Presents+lastEnd, true, size, "", "", "", ticket, t0, dl)
	if err != nil {
		return nil, err
	}
	res.Millis = ms(time.Since(t0))
	return res, nil
}
