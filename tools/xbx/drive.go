package main

import (
	"bytes"
	"errors"
	"fmt"
	"image"
	"image/png"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"sync/atomic"
	"time"
)

// Live driving: press, hold, shot and step on an open session. One step is one queue datagram
// (the pad entry and the shot entry, both stamped relative to the console's Present counter), so
// the wait between them is counted in console frames whatever the link latency does.

// driveCfg is data/timings.tsv.
type driveCfg struct {
	PressHold int           // Presents a press is held (a menu needs the game to read it at least once)
	StepWait  int           // Presents between the release and the shot of a step
	Poll      time.Duration // result poll
	Grab      grabCfg
	HoldSlack time.Duration // extra wait for a hold to finish, over its length at 60 Hz
	PresentHz int
}

func loadDriveCfg(t Timings) (driveCfg, error) {
	in, err := t.Ints("press_hold_frames", "step_wait_frames", "result_poll_ms", "hold_slack_ms", "present_hz",
		"grab_inflight", "grab_resend_ms", "grab_total_s", "grab_run_blocks")
	if err != nil {
		return driveCfg{}, err
	}
	return driveCfg{
		PressHold: in[0],
		StepWait:  in[1],
		Poll:      time.Duration(in[2]) * time.Millisecond,
		HoldSlack: time.Duration(in[3]) * time.Millisecond,
		PresentHz: in[4],
		Grab:      grabCfg{Inflight: in[5], Resend: time.Duration(in[6]) * time.Millisecond, Total: time.Duration(in[7]) * time.Second, Run: in[8]},
	}, nil
}

// shotsDir is where the PNGs go: XBX_SHOTS, else <project>/HaloCeHD/screenshots (local only).
func shotsDir() (string, error) {
	d := os.Getenv("XBX_SHOTS")
	if d == "" {
		r, err := projectRoot()
		if err != nil {
			return "", err
		}
		d = filepath.Join(r, "HaloCeHD", "screenshots")
	}
	if err := os.MkdirAll(d, 0o755); err != nil {
		return "", err
	}
	return d, nil
}

var shotSeq atomic.Uint32
var nameBad = regexp.MustCompile(`[^A-Za-z0-9_.-]+`)

// shotPath is a fresh file name: xbx_<ticket>_<date>_<time>_<ms>_<n>[_<label>].png, the label
// alone (with .png) when name is given, or out verbatim (creating parent directories as needed).
func shotPath(ticket, label, name, out string) (string, error) {
	if out != "" {
		if fi, err := os.Stat(out); err == nil && fi.IsDir() {
			return "", fmt.Errorf("%s is a directory: want a file path", out)
		}
		if dir := filepath.Dir(out); dir != "" && dir != "." {
			if err := os.MkdirAll(dir, 0o755); err != nil {
				return "", err
			}
		}
		return out, nil
	}
	d, err := shotsDir()
	if err != nil {
		return "", err
	}
	if name != "" {
		name = nameBad.ReplaceAllString(name, "_")
		if !strings.HasSuffix(strings.ToLower(name), ".png") {
			name += ".png"
		}
		return filepath.Join(d, name), nil
	}
	now := time.Now()
	if ticket == "" {
		ticket = "0"
	}
	n := fmt.Sprintf("xbx_%s_%s_%03d_%02d", ticket, now.Format("20060102_150405"), now.Nanosecond()/1e6, shotSeq.Add(1)%100)
	if label != "" {
		n += "_" + nameBad.ReplaceAllString(label, "_")
	}
	return filepath.Join(d, n+".png"), nil
}

// writePNG saves RGB bytes (rows top down) as a PNG.
func writePNG(path string, w, h int, rgb []byte) error {
	if len(rgb) < w*h*3 {
		return fmt.Errorf("picture of %d bytes is short for %dx%d", len(rgb), w, h)
	}
	im := image.NewNRGBA(image.Rect(0, 0, w, h))
	for i := 0; i < w*h; i++ {
		im.Pix[4*i], im.Pix[4*i+1], im.Pix[4*i+2], im.Pix[4*i+3] = rgb[3*i], rgb[3*i+1], rgb[3*i+2], 255
	}
	var b bytes.Buffer
	if err := png.Encode(&b, im); err != nil {
		return err
	}
	err := os.WriteFile(path, b.Bytes(), 0o644)
	gcAfterWrite("shots")
	return err
}

// Shot describes one picture.
type Shot struct {
	Path    string  `json:"path"`
	W       int     `json:"w"`
	H       int     `json:"h"`
	Size    string  `json:"size"`
	Frame   uint32  `json:"frame"`
	GPUus   uint32  `json:"console_gpu_us"`
	CPUus   uint32  `json:"console_cpu_us"`
	TotalMS float64 `json:"total_ms"`
	FetchMS float64 `json:"fetch_ms"`
}

func sizeCode(name string) (uint16, error) {
	switch name {
	case "", "tiny":
		return shotTiny, nil
	case "half":
		return shotHalf, nil
	case "full":
		return shotFull, nil
	}
	return 0, fmt.Errorf("size %q: want tiny (320x180), half (640x360) or full (1280x720)", name)
}

// StepOpts is one press / hold / shot round.
type StepOpts struct {
	Port  int
	Pad   *PadState // nil: no input
	Hold  int       // Presents the pad is held
	Wait  int       // Presents between the release and the shot
	Size  string    // "": no shot
	Label string    // part of the PNG name
	Name  string    // the whole PNG name
	Out   string    // exact PNG output path (overrides Name/Label and shotsDir)
	Done  bool      // no shot: wait until the hold is over
}

// StepRes is what a round did.
type StepRes struct {
	PadFrame uint32  `json:"pad_frame,omitempty"` // the Present the pad applied at
	Presents uint32  `json:"presents"`            // the console's counter at the last poll
	Shot     *Shot   `json:"shot,omitempty"`
	Millis   float64 `json:"ms"`
}

func (s *Session) driveCfg() (driveCfg, error) { return loadDriveCfg(s.Timings) }

// Step runs one round: the pad entry at +1, the shot at +1+Hold+Wait, in one datagram.
func (s *Session) Step(pm PadMap, ticket string, o StepOpts) (*StepRes, error) {
	cfg, err := s.driveCfg()
	if err != nil {
		return nil, err
	}
	t0 := time.Now()
	var es []qEntry
	var padID, shotID uint32
	if o.Pad != nil {
		if o.Port < 0 || o.Port > 3 {
			return nil, fmt.Errorf("port %d: want 0 to 3", o.Port)
		}
		if o.Hold < 1 || o.Hold > 0xFFFF {
			return nil, fmt.Errorf("hold %d Presents: want 1 to 65535", o.Hold)
		}
		d, err := pm.encode(*o.Pad)
		if err != nil {
			return nil, err
		}
		padID = nextQID()
		es = append(es, qEntry{Frame: 1, ID: padID, Kind: qkPad, Fl: qfRel | qfMask, A: uint16(o.Port), B: uint32(o.Hold), D: d})
	} else {
		o.Hold = 0
	}
	if o.Size != "" {
		code, err := sizeCode(o.Size)
		if err != nil {
			return nil, err
		}
		shotID = nextQID()
		es = append(es, qEntry{Frame: uint32(1 + o.Hold + o.Wait), ID: shotID, Kind: qkShot, Fl: qfRel, A: code, B: shotID})
	}
	if len(es) == 0 {
		return nil, errors.New("nothing to do: no input and no shot")
	}
	dl := s.Soon()
	if _, err := s.X.Queue(es, dl); err != nil {
		return nil, err
	}
	wp := qWait{Poll: cfg.Poll}
	res := &StepRes{}
	last := padID
	if shotID != 0 {
		last = shotID
	}
	// a shot waits for the hold and the wait at 60 Hz: allow for it on top of the command deadline
	span := time.Duration(o.Hold+o.Wait) * time.Second / time.Duration(cfg.PresentHz)
	if shotID != 0 || o.Done {
		dl = dl.Add(span + cfg.HoldSlack)
	}
	r, q, err := s.X.WaitResult(last, wp, dl)
	if err != nil {
		return nil, s.crashOr(err, "the step")
	}
	for _, x := range q.Res {
		if padID != 0 && x.ID == padID {
			res.PadFrame = x.Frame
			if x.St != 0 {
				return nil, fmt.Errorf("the console refused the pad: %s", qResultText(qkPad, x.St))
			}
		}
	}
	if r.St != 0 {
		return nil, fmt.Errorf("the console's %s failed: %s", map[bool]string{true: "picture", false: "pad"}[shotID != 0], qResultText(qkShot, r.St))
	}
	res.Shot, res.Presents, err = s.finishDrive(cfg, q, r, shotID != 0, res.PadFrame+uint32(o.Hold), o.Done && res.PadFrame != 0, o.Size, o.Label, o.Name, o.Out, ticket, t0, dl)
	if err != nil {
		return nil, err
	}
	res.Millis = ms(time.Since(t0))
	return res, nil
}

// finishDrive fetches the shot (when hasShot) or waits until the console's Present counter reaches target.
func (s *Session) finishDrive(cfg driveCfg, q *QInfo, r QRes, hasShot bool, target uint32, waitRelease bool, size, label, name, out, ticket string, t0, dl time.Time) (*Shot, uint32, error) {
	if hasShot {
		if q.GID != r.Val || q.GBytes == 0 {
			return nil, q.Presents, fmt.Errorf("the grab the console describes (id %d) is not this shot's (id %d)", q.GID, r.Val)
		}
		tf := time.Now()
		buf, err := s.X.FetchGrab(q.GID, int(q.GBytes), s.Hello.BulkBS, cfg.Grab)
		if err != nil {
			return nil, q.Presents, err
		}
		fetch := time.Since(tf)
		path, err := shotPath(ticket, label, name, out)
		if err != nil {
			return nil, q.Presents, err
		}
		if err := writePNG(path, int(q.GW), int(q.GH), buf); err != nil {
			return nil, q.Presents, err
		}
		if size == "" {
			size = "tiny"
		}
		return &Shot{Path: path, W: int(q.GW), H: int(q.GH), Size: size, Frame: r.Frame, GPUus: q.GpuUS, CPUus: q.CpuUS, TotalMS: ms(time.Since(t0)), FetchMS: ms(fetch)}, q.Presents, nil
	}
	if waitRelease {
		var err error
		for int32(q.Presents-target) < 0 {
			time.Sleep(cfg.Poll * 2)
			if q, err = s.X.Qstat(0, dl); err != nil {
				return nil, 0, err
			}
		}
	}
	return nil, q.Presents, nil
}
