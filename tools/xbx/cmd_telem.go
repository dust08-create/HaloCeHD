package main

import (
	"bufio"
	"flag"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"time"
)

// telem ls / pull / tail: the console's streams (streams.go), decoded by the schema the console
// sends. No record layout and no counter name is written in this file; the few names it does
// look for (telem_on, the counters telem.on / telem.on_last, the stream "frame" with its
// frame_us / cpu_us / gpu_us fields) are the ones the capture summary is about, and a console
// without them gets a plain table instead of a summary.

// ringStreams: the streams of kind ring, in the console's order.
func ringStreams(infos []StreamInfo) []StreamInfo {
	var out []StreamInfo
	for _, s := range infos {
		if s.Kind == xkRing {
			out = append(out, s)
		}
	}
	return out
}

func findStream(infos []StreamInfo, name string) (StreamInfo, bool) {
	for _, s := range infos {
		if s.Name == name {
			return s, true
		}
	}
	return StreamInfo{}, false
}

func streamNames(infos []StreamInfo) string {
	var n []string
	for _, s := range infos {
		n = append(n, s.Name)
	}
	return strings.Join(n, ", ")
}

// counters reads the counter stream into a name -> value map.
func (s *Session) counters(infos []StreamInfo) (map[string]uint64, StreamInfo, error) {
	var ci StreamInfo
	for _, i := range infos {
		if i.Kind == xkCtr {
			ci = i
		}
	}
	if ci.Name == "" {
		return nil, ci, fmt.Errorf("this console build has no counter stream")
	}
	r, err := s.X.Pull(ci, 0, 0, s.Soon())
	if err != nil {
		return nil, ci, err
	}
	m := map[string]uint64{}
	if r.Count == 1 {
		for _, f := range ci.Fields {
			if v, ok := ci.Num(f.Name, r.Recs); ok {
				m[f.Name] = uint64(v)
			}
		}
	}
	return m, ci, nil
}

// setCapture writes telem_on and waits until the game thread has applied it (telem.on_last).
func (s *Session) setCapture(infos []StreamInfo, on bool) error {
	t, err := s.Symbols()
	if err != nil {
		return err
	}
	addr, err := tableLookup(t)("telem_on")
	if err != nil {
		return err
	}
	v := byte(0)
	if on {
		v = 1
	}
	sts, err := s.X.Poke([]PokeReq{{addr, []byte{v}}}, s.Soon())
	if err != nil {
		return err
	}
	if sts[0] != 0 {
		return fmt.Errorf("telem_on: %s", pokeStatusText(sts[0]))
	}
	wait, err := s.Timings.Millis("telem_on_wait_ms")
	if err != nil {
		return err
	}
	poll, err := s.Timings.Millis("telem_poll_ms")
	if err != nil {
		return err
	}
	end := time.Now().Add(wait)
	for {
		m, _, err := s.counters(infos)
		if err != nil {
			return err
		}
		if cur, ok := m["telem.on_last"]; ok && (cur != 0) == on {
			return nil
		}
		if time.Now().After(end) {
			return fmt.Errorf("the console did not apply telem_on=%d within %v (no Present? a menu or a load holds the game thread)", v, wait)
		}
		time.Sleep(poll / 5)
	}
}

func writeTSV(path string, header []string, rows [][]string) error {
	f, err := os.Create(path)
	if err != nil {
		return err
	}
	w := bufio.NewWriter(f)
	fmt.Fprintln(w, strings.Join(header, "\t"))
	for _, r := range rows {
		fmt.Fprintln(w, strings.Join(r, "\t"))
	}
	if err := w.Flush(); err != nil {
		f.Close()
		return err
	}
	return f.Close()
}

func telemOutDir(flagDir, tag string) (string, error) {
	if flagDir != "" {
		return flagDir, nil
	}
	a, err := agentDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(a, "telem", tag+"_"+time.Now().Format("20060102_150405")), nil
}

func init() {
	register(&Cmd{
		Name:    "telem ls",
		Short:   "list the console's streams and their fields",
		Summary: "list the console's streams (telemetry, counters, profiler, boot record) and their fields",
		Usage:   "xbx --ticket N telem ls [STREAM]",
		Help: `
Lists the streams the console registered (src/dev/xl/xs.c): name, kind, record size and field
count; for a ring stream also the batches it holds right now. With a STREAM name it prints that
stream's schema: offset, type, size and name of every field. The schema comes from the console,
so a counter added there (one line of C) is listed here with no change to xbx.

Kinds: ring = records of the telem batch ring (cursor = batch number; filled while a capture
runs, see telem pull --capture), snapshot = one record read live, counters = every console
counter as u32.

Example:
  xbx --ticket 633 telem ls
  xbx --ticket 633 telem ls frame

Exit codes: 0 listed; 1 failed; 2 refused (no such stream, no seat); 3 console down.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			bind := fs.String("bind", "", "PC adapter address")
			return func(c *Ctx, pos []string) int {
				if len(pos) > 1 {
					return c.Refuse("usage", "telem ls takes at most one STREAM (see: xbx telem ls --help)", nil)
				}
				s, rc := c.Open(*bind)
				if s == nil {
					return rc
				}
				defer s.Close()
				infos, err := s.X.Streams(s.Soon())
				if err != nil {
					return c.Fatal(s, err)
				}
				if len(pos) == 1 {
					si, ok := findStream(infos, pos[0])
					if !ok {
						return c.Refuse("no-stream", fmt.Sprintf("no stream %q (the console has: %s)", pos[0], streamNames(infos)), nil)
					}
					var b strings.Builder
					fmt.Fprintf(&b, "%s: %s, %d-byte records, %d fields\n", si.Name, si.KindName(), si.RecSize, len(si.Fields))
					for _, f := range si.Fields {
						fmt.Fprintf(&b, "  +%-4d %-9s %s\n", f.Off, f.TypeName(), f.Name)
					}
					c.Detail = "schema " + si.Name
					c.Emit(map[string]any{"ok": true, "build_tag": s.Hello.Tag, "stream": si}, b.String())
					return ExitOK
				}
				var b strings.Builder
				var rows []map[string]any
				for _, si := range infos {
					extra := ""
					m := map[string]any{"name": si.Name, "kind": si.KindName(), "recsz": si.RecSize, "fields": len(si.Fields)}
					if si.Kind == xkRing {
						r, err := s.X.Pull(si, 1, 0, s.Soon())
						if err != nil {
							return c.Fatal(s, err)
						}
						if r.Head > r.First || r.Count > 0 {
							extra = fmt.Sprintf("  batches %d..%d", r.First, r.Head-1)
						} else {
							extra = "  empty (no capture has run)"
						}
						m["first_batch"], m["head_batch"] = r.First, r.Head
					}
					rows = append(rows, m)
					fmt.Fprintf(&b, "%-8s %-9s %4d B  %3d fields%s\n", si.Name, si.KindName(), si.RecSize, len(si.Fields), extra)
				}
				c.Detail = fmt.Sprintf("%d streams tag=%s", len(infos), s.Hello.Tag)
				c.Emit(map[string]any{"ok": true, "build_tag": s.Hello.Tag, "streams": rows}, b.String())
				return ExitOK
			}
		},
	})

	register(&Cmd{
		Name:    "telem pull",
		Short:   "pull streams and write one TSV per stream",
		Summary: "pull streams from the console, decode them by the console's schema, write one TSV per stream and summarise",
		Usage:   "xbx --ticket N telem pull [--capture 20s] [--out DIR] [STREAM...]",
		Help: `
Reads streams by cursor and decodes every record with the field names, types and offsets the
console sent (telem ls shows them). Writes DIR/<stream>.tsv, one row per record, array fields
comma separated, and prints a summary: for the frame stream the frame, CPU and GPU times
(min, mean, median, 99th percentile, max) and the frame rate; the counters that moved; batches
lost to ring wrap.

STREAM names default to ctr, pf, frame, cpu, win, phase and event (every stream but the boot
record). Ring streams are filled only while a capture runs:

  --capture D   turn the capture on (writes telem_on, found in the build map of the console's own
                build), pull the ring every telem_poll_ms while it runs for D, turn it off, pull
                the rest, and write the files. A capture that was already running is left on.
  without it    pull whatever the ring holds now.
Pulling during a capture also tells the console a client is reading, so the capture's end does not
also write D:\h720dev\telem\telemNNNN.bin.

Arguments:
  --capture D   capture length, for example 20s
  --out DIR     where the files go (default agent/telem/<tag>_<time>)

Example:
  xbx --ticket 633 telem pull --capture 20s
  xbx --ticket 633 telem pull --json ctr pf

Exit codes: 0 pulled; 1 failed (the capture is switched off again); 2 refused (no such stream, bad length, no seat, no symbols); 3 console down.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			capture := fs.Duration("capture", 0, "capture length")
			out := fs.String("out", "", "output folder")
			bind := fs.String("bind", "", "PC adapter address")
			return func(c *Ctx, pos []string) int {
				if *capture < 0 || *capture > 10*time.Minute {
					return c.Refuse("bad-capture", "--capture: want a length between 1s and 10m", nil)
				}
				s, rc := c.Open(*bind)
				if s == nil {
					return rc
				}
				defer s.Close()
				infos, err := s.X.Streams(s.Soon())
				if err != nil {
					return c.Fatal(s, err)
				}
				var want []StreamInfo
				if len(pos) == 0 {
					for _, si := range infos {
						if si.Name != "boot" {
							want = append(want, si)
						}
					}
				}
				for _, n := range pos {
					si, ok := findStream(infos, n)
					if !ok {
						return c.Refuse("no-stream", fmt.Sprintf("no stream %q (the console has: %s)", n, streamNames(infos)), nil)
					}
					want = append(want, si)
				}
				dir, err := telemOutDir(*out, s.Hello.Tag)
				if err != nil {
					return c.Fail(err.Error())
				}
				res, code := c.telemPull(s, infos, want, *capture, dir)
				if res == nil {
					return code
				}
				c.Detail = fmt.Sprintf("%d streams %d records tag=%s", len(want), res.total, s.Hello.Tag)
				c.Emit(res.json, res.text)
				return ExitOK
			}
		},
	})

	register(&Cmd{
		Name:    "telem tail",
		Short:   "follow a stream live as decoded records",
		Summary: "follow a stream live: new records as they arrive, decoded by the console's schema",
		Usage:   "xbx --ticket N telem tail [--seconds N] [--fields a,b] [--capture] [STREAM]",
		Help: `
Prints the new records of a stream as they arrive (default stream: frame), one line each, with the
fields the console's schema names (default: every scalar field; --fields picks and orders them).
A ring stream is only filled while a capture runs: add --capture to switch it on for the length of
the tail (and off again), or start one with telem pull or the old tools. A counter or snapshot
stream prints one line per poll; with --diff only the values that changed.

Arguments:
  --seconds N   how long to follow (default 10)
  --fields a,b  columns, by field name
  --capture     switch the capture on for the tail
  --diff        counters / snapshots: print only the fields that changed since the last line

Example:
  xbx --ticket 633 telem tail --capture --seconds 5 --fields seq,frame_us,cpu_us,gpu_us
  xbx --ticket 633 telem tail ctr --diff --seconds 30

Exit codes: 0 followed; 1 failed; 2 refused (no such stream or field, no seat, no symbols); 3 console down.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			secs := fs.Int("seconds", 10, "how long")
			fields := fs.String("fields", "", "columns")
			capture := fs.Bool("capture", false, "switch the capture on")
			diff := fs.Bool("diff", false, "only changed values")
			bind := fs.String("bind", "", "PC adapter address")
			return func(c *Ctx, pos []string) int {
				if len(pos) > 1 || *secs < 1 || *secs > 3600 {
					return c.Refuse("usage", "want at most one STREAM and --seconds 1..3600 (see: xbx telem tail --help)", nil)
				}
				name := "frame"
				if len(pos) == 1 {
					name = pos[0]
				}
				s, rc := c.Open(*bind)
				if s == nil {
					return rc
				}
				defer s.Close()
				infos, err := s.X.Streams(s.Soon())
				if err != nil {
					return c.Fatal(s, err)
				}
				si, ok := findStream(infos, name)
				if !ok {
					return c.Refuse("no-stream", fmt.Sprintf("no stream %q (the console has: %s)", name, streamNames(infos)), nil)
				}
				cols, err := tailColumns(si, *fields)
				if err != nil {
					return c.Refuse("no-field", err.Error(), nil)
				}
				if *capture && si.Kind == xkRing {
					if err := s.setCapture(infos, true); err != nil {
						return c.Fail(err.Error())
					}
					defer func() { s.setCapture(infos, false) }()
				}
				poll, err := s.Timings.Millis("telem_poll_ms")
				if err != nil {
					return c.Fail(err.Error())
				}
				maxb, err := s.Timings.Int("telem_maxb")
				if err != nil {
					return c.Fail(err.Error())
				}
				fmt.Fprintln(c.Out, strings.Join(colNames(cols), "\t"))
				end := time.Now().Add(time.Duration(*secs) * time.Second)
				n := 0
				if si.Kind == xkRing {
					r0, err := s.X.Pull(si, 1, 0x7FFFFFFF, s.Soon())
					if err != nil {
						return c.Fatal(s, err)
					}
					cur := r0.Head
					for time.Now().Before(end) {
						rp, err := s.X.PullRing(si, cur, maxb, s.Soon())
						if err != nil {
							return c.Fatal(s, err)
						}
						cur = rp.Next
						for _, rec := range rp.Recs {
							fmt.Fprintln(c.Out, strings.Join(rowOf(si, cols, rec), "\t"))
							n++
						}
						if rp.Lost > 0 {
							fmt.Fprintf(c.Out, "# %d batches lost to ring wrap\n", rp.Lost)
						}
						time.Sleep(poll)
					}
				} else {
					var last []string
					for time.Now().Before(end) {
						r, err := s.X.Pull(si, 0, 0, s.Soon())
						if err != nil {
							return c.Fatal(s, err)
						}
						if r.Count == 1 {
							row := rowOf(si, cols, r.Recs)
							if *diff {
								var ch []string
								for i, v := range row {
									if last == nil || last[i] != v {
										ch = append(ch, cols[i].Name+"="+v)
									}
								}
								if len(ch) > 0 {
									fmt.Fprintf(c.Out, "presents=%d\t%s\n", r.Presents, strings.Join(ch, " "))
									n++
								}
							} else {
								fmt.Fprintln(c.Out, strings.Join(row, "\t"))
								n++
							}
							last = row
						}
						time.Sleep(poll)
					}
				}
				c.Detail = fmt.Sprintf("%s %d lines", name, n)
				return ExitOK
			}
		},
	})
}

func colNames(f []StreamField) []string {
	out := make([]string, len(f))
	for i, x := range f {
		out[i] = x.Name
	}
	return out
}

func rowOf(si StreamInfo, cols []StreamField, rec []byte) []string {
	out := make([]string, len(cols))
	for i, f := range cols {
		out[i] = FormatValue(si.Decode(f, rec))
	}
	return out
}

// tailColumns: the --fields list, or every scalar field.
func tailColumns(si StreamInfo, list string) ([]StreamField, error) {
	var cols []StreamField
	if list == "" {
		for _, f := range si.Fields {
			if f.Count() == 1 && f.Name != "type" {
				cols = append(cols, f)
			}
		}
		return cols, nil
	}
	for _, n := range strings.Split(list, ",") {
		f, ok := si.Field(strings.TrimSpace(n))
		if !ok {
			return nil, fmt.Errorf("stream %q has no field %q (telem ls %s lists them)", si.Name, n, si.Name)
		}
		cols = append(cols, f)
	}
	return cols, nil
}

type pullOut struct {
	text  string
	json  map[string]any
	total int
}

// telemPull is the pull command's body: optional capture, the pulls, the files, the summary.
func (c *Ctx) telemPull(s *Session, infos []StreamInfo, want []StreamInfo, capture time.Duration, dir string) (*pullOut, int) {
	poll, err := s.Timings.Millis("telem_poll_ms")
	if err != nil {
		return nil, c.Fail(err.Error())
	}
	maxb, err := s.Timings.Int("telem_maxb")
	if err != nil {
		return nil, c.Fail(err.Error())
	}
	var rings []StreamInfo
	for _, w := range want {
		if w.Kind == xkRing {
			rings = append(rings, w)
		}
	}
	ctr0, _, err := s.counters(infos)
	if err != nil {
		return nil, c.Fatal(s, err)
	}
	turnedOn := false
	if capture > 0 && len(rings) > 0 {
		if ctr0["telem.on"] == 0 {
			if err := s.setCapture(infos, true); err != nil {
				return nil, c.Fail(err.Error())
			}
			turnedOn = true
			defer func() {
				if turnedOn {
					s.setCapture(infos, false)
				}
			}()
		}
	}
	// the start cursor of every ring stream: the console's head now (a capture just started) or the oldest batch it holds
	cur := map[string]uint32{}
	lost := map[string]uint32{}
	recs := map[string][][]byte{}
	for _, rs := range rings {
		if capture > 0 {
			r, err := s.X.Pull(rs, 1, 0x7FFFFFFF, s.Soon())
			if err != nil {
				return nil, c.Fatal(s, err)
			}
			cur[rs.Name] = r.Head
		} else {
			r, err := s.X.Pull(rs, 1, 0, s.Soon())
			if err != nil {
				return nil, c.Fatal(s, err)
			}
			cur[rs.Name] = r.First
		}
	}
	pullAll := func() error {
		for _, rs := range rings {
			rp, err := s.X.PullRing(rs, cur[rs.Name], maxb, s.Soon())
			if err != nil {
				return err
			}
			cur[rs.Name] = rp.Next
			lost[rs.Name] += rp.Lost
			recs[rs.Name] = append(recs[rs.Name], rp.Recs...)
		}
		return nil
	}
	t0 := time.Now()
	if capture > 0 {
		for time.Since(t0) < capture {
			if err := pullAll(); err != nil {
				return nil, c.Fatal(s, err)
			}
			time.Sleep(poll)
		}
		if turnedOn {
			if err := s.setCapture(infos, false); err != nil {
				return nil, c.Fail(err.Error())
			}
			turnedOn = false
		}
	}
	if err := pullAll(); err != nil {
		return nil, c.Fatal(s, err)
	}
	took := time.Since(t0)
	ctr1, _, err := s.counters(infos)
	if err != nil {
		return nil, c.Fatal(s, err)
	}
	if err := os.MkdirAll(dir, 0o755); err != nil {
		return nil, c.Fail(err.Error())
	}
	out := &pullOut{json: map[string]any{"ok": true, "build_tag": s.Hello.Tag, "dir": dir, "seconds": took.Seconds()}}
	var b strings.Builder
	files := map[string]string{}
	for _, w := range want {
		var rows [][]string
		switch w.Kind {
		case xkRing:
			for _, r := range recs[w.Name] {
				rows = append(rows, w.Row(r))
			}
		default:
			r, err := s.X.Pull(w, 0, 0, s.Soon())
			if err != nil {
				return nil, c.Fatal(s, err)
			}
			if r.Count == 1 {
				rows = append(rows, w.Row(r.Recs))
			}
		}
		p := filepath.Join(dir, w.Name+".tsv")
		if err := writeTSV(p, w.Header(), rows); err != nil {
			return nil, c.Fail(err.Error())
		}
		files[w.Name] = p
		out.total += len(rows)
		fmt.Fprintf(&b, "%-7s %6d records -> %s", w.Name, len(rows), p)
		if lost[w.Name] > 0 {
			fmt.Fprintf(&b, "  (%d batches lost to ring wrap)", lost[w.Name])
		}
		b.WriteByte('\n')
	}
	out.json["files"] = files
	out.json["lost_batches"] = lost
	if fr, ok := findStream(want, "frame"); ok {
		sum := summarizeFrames(fr, recs["frame"], &b)
		out.json["frames"] = sum
	}
	delta := counterDelta(ctr0, ctr1)
	if len(delta) > 0 {
		fmt.Fprintf(&b, "counters that moved (%.1f s):", took.Seconds())
		for _, kv := range delta {
			fmt.Fprintf(&b, " %s=+%d", kv.k, kv.v)
		}
		b.WriteByte('\n')
		m := map[string]uint64{}
		for _, kv := range delta {
			m[kv.k] = kv.v
		}
		out.json["counter_delta"] = m
	}
	out.text = b.String()
	return out, 0
}

type kv struct {
	k string
	v uint64
}

// counterDelta lists the counters that grew between two reads (32-bit wrap handled), sorted by name.
func counterDelta(a, b map[string]uint64) []kv {
	var out []kv
	for k, v1 := range b {
		v0, ok := a[k]
		if !ok {
			continue
		}
		if d := uint64(uint32(v1) - uint32(v0)); d > 0 && d < 1<<31 {
			out = append(out, kv{k, d})
		}
	}
	sort.Slice(out, func(i, j int) bool { return out[i].k < out[j].k })
	return out
}

// summarizeFrames prints the frame-time picture of a capture (fields the console named
// frame_us, cpu_us, gpu_us, gpu_wait_us, wait_us; a missing one is skipped) and returns it.
func summarizeFrames(fr StreamInfo, recs [][]byte, b *strings.Builder) map[string]any {
	res := map[string]any{"n": len(recs)}
	if len(recs) == 0 {
		fmt.Fprintf(b, "frame: no records (is a capture running? use --capture)\n")
		return res
	}
	for _, name := range []string{"frame_us", "cpu_us", "gpu_us", "gpu_wait_us", "wait_us"} {
		n, mn, mean, p50, p99, mx := statOf(column(fr, recs, name))
		if n == 0 {
			continue
		}
		fmt.Fprintf(b, "%-12s n=%d min=%.0f mean=%.0f p50=%.0f p99=%.0f max=%.0f us\n", name, n, mn, mean, p50, p99, mx)
		res[name] = map[string]float64{"min": mn, "mean": mean, "p50": p50, "p99": p99, "max": mx}
		if name == "frame_us" && mean > 0 {
			fmt.Fprintf(b, "frame rate   %.1f fps (mean frame time)\n", 1e6/mean)
			res["fps"] = 1e6 / mean
		}
	}
	if seq := column(fr, recs, "seq"); len(seq) > 1 {
		gaps := 0
		for i := 1; i < len(seq); i++ {
			if seq[i] != seq[i-1]+1 {
				gaps++
			}
		}
		fmt.Fprintf(b, "frames       seq %.0f..%.0f, %d gaps\n", seq[0], seq[len(seq)-1], gaps)
		res["seq_gaps"] = gaps
	}
	return res
}
