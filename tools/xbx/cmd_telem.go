package main

import (
	"fmt"

	"slices"
	"strings"
)

// telem ls / pull / tail: the console's streams (streams.go), decoded by the schema the console
// sends. No record layout and no counter name is written in this file; the few names it does
// look for (telem_on, the counters telem.on / telem.on_last, the stream "frame" with its
// frame_us / cpu_us / gpu_us fields) are the ones the capture summary is about, and a console
// without them gets a plain table instead of a summary.

func findStream(infos []StreamInfo, name string) (StreamInfo, bool) {
	if i := slices.IndexFunc(infos, func(s StreamInfo) bool { return s.Name == name }); i >= 0 {
		return infos[i], true
	}
	return StreamInfo{}, false
}

func streamNames(infos []StreamInfo) string {
	n := make(xss, len(infos))
	for i, s := range infos {
		n[i] = s.Name
	}
	return xjoin(n, ", ")
}

func (s *Session) counters(infos []StreamInfo) (m map[string]uint64, ci StreamInfo, err error) {
	defer catch(&err)
	for _, i := range infos {
		if i.Kind == xkCtr {
			ci = i
		}
	}
	if ci.Name == "" {
		bail("this console build has no counter stream")
	}
	r := try(s.pull(ci, 0, 0))
	m = map[string]uint64{}
	if r.Count == 1 {
		for _, f := range ci.Fields {
			if v, ok := ci.Num(f.Name, r.Recs); ok {
				m[f.Name] = uint64(v)
			}
		}
	}
	return
}

func (s *Session) telemCfg() (poll xdur, maxb int, err error) {
	in, err := s.Timings.Ints("telem_poll_ms telem_maxb")
	if err != nil {
		return
	}
	return xdur(in[0]) * xms, in[1], nil
}

// setCapture writes telem_on and waits until the game thread has applied it (telem.on_last).
func (s *Session) setCapture(infos []StreamInfo, on bool) (err error) {
	defer catch(&err)
	t := try(s.Symbols())
	addr := try(tableLookup(t)("telem_on"))
	v := byte(0)
	if on {
		v = 1
	}
	tryOK(s.poke1(addr, xbs{v}, "telem_on"))
	in := try(s.Timings.Ints("telem_on_wait_ms telem_poll_ms"))
	wait, poll := xdur(in[0])*xms, xdur(in[1])*xms
	end := xnow().Add(wait)
	for {
		m, _ := try2(s.counters(infos))
		if cur, ok := m["telem.on_last"]; ok && (cur != 0) == on {
			return nil
		}
		if xnow().After(end) {
			return xef("the console did not apply telem_on=%d within %v (no Present? a menu or a load holds the game thread)", v, wait)
		}
		xslp(poll / 5)
	}
}

func writeTSV(path string, header xss, rows []xss) error {
	var b xsb
	b.WriteString(xjoin(header, "\t") + "\n")
	for _, r := range rows {
		b.WriteString(xjoin(r, "\t") + "\n")
	}
	return xwf(path, xbs(b.String()), 0o644)
}

func (c *Ctx) withStreams(fn func(*Session, []StreamInfo) int) int {
	return c.withSession(func(s *Session) int {
		return fn(s, mustS(s.X.Streams(s.Soon())))
	})
}

func (c *Ctx) mustStream(infos []StreamInfo, name string) (StreamInfo, int) {
	si, ok := findStream(infos, name)
	if !ok {
		return si, c.Refuse("no-stream", xsp("no stream %q (the console has: %s)", name, streamNames(infos)))
	}
	return si, 0
}

func init() {
	regR("telem ls", "list the console's streams and their fields", "xbx --ticket N telem ls [STREAM]", `
Lists console telemetry streams, or prints one stream's field schema.
Example: xbx --ticket 633 telem ls frame
Exit codes: 0 listed; 1 failed; 2 refused; 3 console down.`, func(c *Ctx, pos xss) int {
		if len(pos) > 1 {
			return c.use("telem ls takes at most one STREAM (see: xbx telem ls --help)")
		}
		return c.withStreams(func(s *Session, infos []StreamInfo) int {
			if len(pos) == 1 {
				si, rc := c.mustStream(infos, pos[0])
				if rc != 0 {
					return rc
				}
				var b xsb
				xfp(&b, "%s: %s, %d-byte records, %d fields\n", si.Name, si.KindName(), si.RecSize, len(si.Fields))
				for _, f := range si.Fields {
					xfp(&b, "  +%-4d %-9s %s\n", f.Off, f.TypeName(), f.Name)
				}
				c.Detail = "schema " + si.Name
				return c.ok(M{"build_tag": s.Hello.Tag, "stream": si}, b.String())
			}
			var b xsb
			var rows []M
			for _, si := range infos {
				extra := ""
				m := M{"name": si.Name, "kind": si.KindName(), "recsz": si.RecSize, "fields": len(si.Fields)}
				if si.Kind == xkRing {
					r := mustS(s.pull(si, 1, 0))
					if r.Head > r.First || r.Count > 0 {
						extra = xsp("  batches %d..%d", r.First, r.Head-1)
					} else {
						extra = "  empty (no capture has run)"
					}
					m["first_batch"], m["head_batch"] = r.First, r.Head
				}
				rows = append(rows, m)
				xfp(&b, "%-8s %-9s %4d B  %3d fields%s\n", si.Name, si.KindName(), si.RecSize, len(si.Fields), extra)
			}
			c.Detail = xsp("%d streams tag=%s", len(infos), s.Hello.Tag)
			return c.ok(M{"build_tag": s.Hello.Tag, "streams": rows}, b.String())
		})
	})

	regS("telem pull", "pull streams and write one TSV per stream", "xbx --ticket N telem pull [--capture 20s] [--out DIR] [STREAM...]", `
Pulls console telemetry streams by schema and writes DIR/<stream>.tsv plus frame/CPU/GPU summary.
Example:
  xbx --ticket 633 telem pull --capture 20s

Exit codes: 0 pulled; 1 failed; 2 refused; 3 console down.`, func(fs xfs) xrun {
		capture := fs.Duration("capture", 0, "capture length")
		out := fs.String("out", "", "output folder")
		return func(c *Ctx, pos xss) int {
			if *capture < 0 || *capture > 10*xmin {
				return c.Refuse("bad-capture", "--capture: want a length between 1s and 10m")
			}
			return c.withStreams(func(s *Session, infos []StreamInfo) int {
				var want []StreamInfo
				if len(pos) == 0 {
					for _, si := range infos {
						if si.Name != "boot" {
							want = append(want, si)
						}
					}
				}
				for _, n := range pos {
					si, rc := c.mustStream(infos, n)
					if rc != 0 {
						return rc
					}
					want = append(want, si)
				}
				dir, err := *out, error(nil)
				if dir == "" {
					dir, err = agentPath("telem", s.Hello.Tag+"_"+xnow().Format("20060102_150405"))
				}
				mustOK(err)
				res := c.telemPull(s, infos, want, *capture, dir)
				c.Detail = xsp("%d streams %d records tag=%s", len(want), res.total, s.Hello.Tag)
				return c.okE(res.json, res.text)
			})
		}
	})

	regS("telem tail", "follow a stream live as decoded records", "xbx --ticket N telem tail [--seconds N] [--fields a,b] [--capture] [STREAM]", `
Streams live decoded records from a telemetry stream (default: frame).
Example:
  xbx --ticket 633 telem tail --capture --seconds 5

Exit codes: 0 ok; 1 failed; 2 refused; 3 console down.`, func(fs xfs) xrun {
		secs := fs.Int("seconds", 10, "how long")
		fields := fs.String("fields", "", "columns")
		capture := fs.Bool("capture", false, "switch the capture on")
		diff := fs.Bool("diff", false, "only changed values")
		return func(c *Ctx, pos xss) int {
			if len(pos) > 1 || *secs < 1 || *secs > 3600 {
				return c.use("want at most one STREAM and --seconds 1..3600 (see: xbx telem tail --help)")
			}
			name := "frame"
			if len(pos) == 1 {
				name = pos[0]
			}
			return c.withStreams(func(s *Session, infos []StreamInfo) int {
				si, rc := c.mustStream(infos, name)
				if rc != 0 {
					return rc
				}
				cols, err := tailColumns(si, *fields)
				mustROK("no-field", err)
				if *capture && si.Kind == xkRing {
					mustOK(s.setCapture(infos, true))
					defer func() { s.setCapture(infos, false) }()
				}
				poll, maxb, err := s.telemCfg()
				mustOK(err)
				put := func(s xss) { fmt.Fprintln(c.Out, xjoin(s, "\t")) }
				put(colNames(cols))
				end := xnow().Add(xdur(*secs) * xsec)
				n := 0
				if si.Kind == xkRing {
					cur := mustS(s.ringCursor(si, true))
					for xnow().Before(end) {
						rp := mustS(s.X.PullRing(si, cur, maxb, s.Soon()))
						cur = rp.Next
						for _, rec := range rp.Recs {
							put(rowOf(si, cols, rec))
							n++
						}
						if rp.Lost > 0 {
							xfp(c.Out, "# %d batches lost to ring wrap\n", rp.Lost)
						}
						xslp(poll)
					}
				} else {
					var last xss
					for xnow().Before(end) {
						r := mustS(s.pull(si, 0, 0))
						if r.Count == 1 {
							row := rowOf(si, cols, r.Recs)
							if *diff {
								var ch xss
								for i, v := range row {
									if last == nil || last[i] != v {
										ch = append(ch, cols[i].Name+"="+v)
									}
								}
								if len(ch) > 0 {
									xfp(c.Out, "presents=%d\t%s\n", r.Presents, xjoin(ch, " "))
									n++
								}
							} else {
								put(row)
								n++
							}
							last = row
						}
						xslp(poll)
					}
				}
				c.Detail = xsp("%s %d lines", name, n)
				return ExitOK
			})
		}
	})
}

func colNames(f []StreamField) xss {
	out := make(xss, len(f))
	for i, x := range f {
		out[i] = x.Name
	}
	return out
}

func rowOf(si StreamInfo, cols []StreamField, rec xbs) xss {
	out := make(xss, len(cols))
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
	for _, n := range xsplit(list, ",") {
		f, ok := si.Field(xtrim(n))
		if !ok {
			return nil, xef("stream %q has no field %q (telem ls %s lists them)", si.Name, n, si.Name)
		}
		cols = append(cols, f)
	}
	return cols, nil
}

type pullOut struct {
	text  string
	json  M
	total int
}

func (s *Session) ringCursor(si StreamInfo, fromHead bool) (uint32, error) {
	arg := uint32(0)
	if fromHead {
		arg = 0x7FFFFFFF
	}
	r, err := s.pull(si, 1, arg)
	if err != nil || !fromHead {
		return r.First, err
	}
	return r.Head, nil
}

func (s *Session) beginCapture(infos []StreamInfo, want bool) (ctr0 map[string]uint64, stop func() error, clean func(), err error) {
	if ctr0, _, err = s.counters(infos); err != nil {
		return
	}
	turnedOn := false
	if want && ctr0["telem.on"] == 0 {
		if err = s.setCapture(infos, true); err != nil {
			return
		}
		turnedOn = true
	}
	stop = func() error {
		if !turnedOn {
			return nil
		}
		turnedOn = false
		return s.setCapture(infos, false)
	}
	return ctr0, stop, func() { _ = stop() }, nil
}

func (c *Ctx) telemPull(s *Session, infos, want []StreamInfo, capture xdur, dir string) *pullOut {
	poll, maxb := must2(s.telemCfg())
	var rings []StreamInfo
	for _, w := range want {
		if w.Kind == xkRing {
			rings = append(rings, w)
		}
	}
	ctr0, stopCap, cleanCap, err := s.beginCapture(infos, capture > 0 && len(rings) > 0)
	mustSOK(err)
	defer cleanCap()
	cur, lost, recs := map[string]uint32{}, map[string]uint32{}, map[string][]xbs{}
	for _, rs := range rings {
		cur[rs.Name] = mustS(s.ringCursor(rs, capture > 0))
	}
	pullAll := func() {
		for _, rs := range rings {
			rp := mustS(s.X.PullRing(rs, cur[rs.Name], maxb, s.Soon()))
			cur[rs.Name], lost[rs.Name], recs[rs.Name] = rp.Next, lost[rs.Name]+rp.Lost, append(recs[rs.Name], rp.Recs...)
		}
	}
	t0 := xnow()
	if capture > 0 {
		for xsince(t0) < capture {
			pullAll()
			xslp(poll)
		}
		mustOK(stopCap())
	}
	pullAll()
	took := xsince(t0)
	ctr1, _, err := s.counters(infos)
	mustSOK(err)
	mustOK(xmk(dir, 0o755))
	out := &pullOut{json: M{"ok": true, "build_tag": s.Hello.Tag, "dir": dir, "seconds": took.Seconds()}}
	var b xsb
	files := xmss{}
	for _, w := range want {
		var rows []xss
		if w.Kind == xkRing {
			for _, r := range recs[w.Name] {
				rows = append(rows, w.Row(r))
			}
		} else if r := mustS(s.pull(w, 0, 0)); r.Count == 1 {
			rows = append(rows, w.Row(r.Recs))
		}
		p := pjoin(dir, w.Name+".tsv")
		mustOK(writeTSV(p, w.Header(), rows))
		files[w.Name], out.total = p, out.total+len(rows)
		xfp(&b, "%-7s %6d records -> %s", w.Name, len(rows), p)
		if lost[w.Name] > 0 {
			xfp(&b, "  (%d batches lost to ring wrap)", lost[w.Name])
		}
		b.WriteByte('\n')
	}
	out.json["files"], out.json["lost_batches"] = files, lost
	if fr, ok := findStream(want, "frame"); ok {
		out.json["frames"] = summarizeFrames(fr, recs["frame"], &b)
	}
	if delta := counterDelta(ctr0, ctr1); len(delta) > 0 {
		m := map[string]uint64{}
		xfp(&b, "counters that moved (%.1f s):", took.Seconds())
		for _, kv := range delta {
			xfp(&b, " %s=+%d", kv.k, kv.v)
			m[kv.k] = kv.v
		}
		b.WriteByte('\n')
		out.json["counter_delta"] = m
	}
	out.text = b.String()
	return out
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
	slices.SortFunc(out, func(a, b kv) int { return strings.Compare(a.k, b.k) })
	return out
}

// summarizeFrames prints the frame-time picture of a capture (fields the console named
// frame_us, cpu_us, gpu_us, gpu_wait_us, wait_us; a missing one is skipped) and returns it.
func summarizeFrames(fr StreamInfo, recs []xbs, b *xsb) M {
	res := M{"n": len(recs)}
	if len(recs) == 0 {
		xfp(b, "frame: no records (is a capture running? use --capture)\n")
		return res
	}
	for _, name := range xfields("frame_us cpu_us gpu_us gpu_wait_us wait_us") {
		n, mn, mean, p50, p99, mx := statOf(column(fr, recs, name))
		if n == 0 {
			continue
		}
		xfp(b, "%-12s n=%d min=%.0f mean=%.0f p50=%.0f p99=%.0f max=%.0f us\n", name, n, mn, mean, p50, p99, mx)
		res[name] = map[string]float64{"min": mn, "mean": mean, "p50": p50, "p99": p99, "max": mx}
		if name == "frame_us" && mean > 0 {
			xfp(b, "frame rate   %.1f fps (mean frame time)\n", 1e6/mean)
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
		xfp(b, "frames       seq %.0f..%.0f, %d gaps\n", seq[0], seq[len(seq)-1], gaps)
		res["seq_gaps"] = gaps
	}
	return res
}
