package main

import (
	"errors"
	"flag"
	"fmt"
	"regexp"
	"strconv"
	"strings"
	"time"
)

// A wait condition: NAME OP VALUE. NAME is a status field (frame, map, presents, ...), or a
// memory target with a width: cm_on:u8, 0x2e3594:u16, cm_n_on (u32).
type cond struct {
	Text string
	Name string
	Op   string
	RHS  string
	// memory targets
	Mem   bool
	Spec  string
	Width int
}

var condRe = regexp.MustCompile(`^\s*([^=!<>\s]+)\s*(==|!=|>=|<=|>|<)\s*(.+?)\s*$`)

func parseCond(s string) (cond, error) {
	m := condRe.FindStringSubmatch(s)
	if m == nil {
		return cond{}, fmt.Errorf("condition %q: want NAME OP VALUE with OP one of == != >= <= > < (for example frame>=600 or map==b30)", s)
	}
	c := cond{Text: s, Name: m[1], Op: m[2], RHS: m[3]}
	if _, _, _, ok := (StatusInfo{}).field(c.Name); ok {
		if c.Name == "map" {
			if c.Op != "==" && c.Op != "!=" {
				return cond{}, fmt.Errorf("condition %q: map compares with == or != only", s)
			}
			return c, nil
		}
		if _, err := strconv.ParseUint(c.RHS, 0, 32); err != nil {
			return cond{}, fmt.Errorf("condition %q: %q is not a number", s, c.RHS)
		}
		return c, nil
	}
	c.Mem, c.Spec, c.Width = true, c.Name, 4
	if i := strings.LastIndex(c.Name, ":"); i >= 0 {
		w, ok := map[string]int{"u8": 1, "u16": 2, "u32": 4}[c.Name[i+1:]]
		if !ok {
			return cond{}, fmt.Errorf("condition %q: width %q: want u8, u16 or u32", s, c.Name[i+1:])
		}
		c.Spec, c.Width = c.Name[:i], w
	}
	if _, err := strconv.ParseUint(c.RHS, 0, 32); err != nil {
		return cond{}, fmt.Errorf("condition %q: %q is not a number", s, c.RHS)
	}
	return c, nil
}

func compare(op string, a, b uint64) bool {
	switch op {
	case "==":
		return a == b
	case "!=":
		return a != b
	case ">=":
		return a >= b
	case "<=":
		return a <= b
	case ">":
		return a > b
	case "<":
		return a < b
	}
	return false
}

// eval gives whether the condition holds and the value it looked at.
func (c cond) eval(st StatusInfo, mem uint32) (bool, string) {
	if c.Mem {
		want, _ := strconv.ParseUint(c.RHS, 0, 32)
		return compare(c.Op, uint64(mem), want), strconv.FormatUint(uint64(mem), 10)
	}
	n, str, isStr, _ := st.field(c.Name)
	if isStr {
		eq := str == c.RHS
		return (c.Op == "==") == eq, str
	}
	want, _ := strconv.ParseUint(c.RHS, 0, 32)
	return compare(c.Op, uint64(n), want), strconv.FormatUint(uint64(n), 10)
}

func init() {
	register(&Cmd{
		Name:    "wait",
		Short:   "wait until status fields or memory meet conditions",
		Summary: "wait until status fields or memory values meet conditions (map loaded, frame N, a flag set)",
		Usage:   "xbx --ticket N wait [--timeout D] COND...",
		Help: `
Polls the console at 20 Hz (data/timings.tsv wait_poll_ms) until every COND holds, or the
timeout passes. A COND is NAME OP VALUE as one argument, OP one of == != >= <= > <:
  status fields   presents ticks frame netup boot map rx tx replay badsum badreq txdrop arps hellos bc nosess
                  (map compares text: map==b30; the rest numbers: frame>=600, netup==1)
  memory          SPEC or SPEC:u8|u16|u32 (default u32), a raw address or a symbol of the console's own
                  build: cm_on:u8==1, 0x2e3594:u16>=1
Quote a condition that the shell would split ("frame>=600" is safe, "frame >= 600" needs quotes).
Each poll is a command with its own resend timer, so a console that goes silent during a load does
not end the wait: the wait ends when the conditions hold or the timeout (--timeout, default 20 s) passes.

Example:
  xbx --ticket 628 wait --timeout 90s "map==b30" frame>=300

Exit codes: 0 every condition held (the values are printed); 1 timeout with the console answering
(the last values are printed); 2 refused (bad condition, no seat, no symbols); 3 the console was
silent at the end of the timeout (or never answered).`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			bind := fs.String("bind", "", "PC adapter address")
			return func(c *Ctx, pos []string) int {
				if len(pos) == 0 {
					return c.Refuse("no-condition", "give at least one condition, for example frame>=600 (see: xbx wait --help)", nil)
				}
				var conds []cond
				for _, p := range pos {
					cd, err := parseCond(p)
					if err != nil {
						return c.Refuse("bad-condition", err.Error(), nil)
					}
					conds = append(conds, cd)
				}
				s, rc := c.Open(*bind)
				if s == nil {
					return rc
				}
				defer s.Close()
				poll, err := s.Timings.Millis("wait_poll_ms")
				if err != nil {
					return c.Fail(err.Error())
				}
				var specs []string
				for _, cd := range conds {
					if cd.Mem {
						specs = append(specs, cd.Spec)
					}
				}
				sym, err := s.symsFor(specs...)
				if err != nil {
					return c.Refuse("no-symbols", err.Error(), nil)
				}
				var reqs []PeekReq
				var memIdx []int
				for i, cd := range conds {
					if !cd.Mem {
						continue
					}
					a, err := parseAddr(cd.Spec, sym)
					if err != nil {
						return c.Refuse("bad-condition", err.Error(), nil)
					}
					reqs = append(reqs, PeekReq{Addr: a, Len: cd.Width})
					memIdx = append(memIdx, i)
				}
				start := time.Now()
				end := start.Add(s.Timeout)
				answered, silent := false, false
				var vals []string
				var holds []bool
				for {
					st, _, err := s.X.Status(end)
					var pk []PeekRes
					if err == nil && len(reqs) > 0 {
						pk, err = s.X.Peek(reqs, end)
					}
					if err != nil {
						if !errors.Is(err, errTimeout) {
							return c.Fail(err.Error())
						}
						silent = true
						break
					}
					answered = true
					all := true
					vals, holds = vals[:0], holds[:0]
					mem := map[int]uint32{}
					unread := ""
					for k, i := range memIdx {
						if pk[k].Status != 0 {
							unread = conds[i].Spec
						}
						mem[i], _ = leValue(pk[k].Data)
					}
					for i, cd := range conds {
						ok, v := cd.eval(st, mem[i])
						if unread != "" && cd.Mem && cd.Spec == unread {
							ok, v = false, "unreadable"
						}
						vals, holds = append(vals, v), append(holds, ok)
						all = all && ok
					}
					if all {
						return c.waitDone(conds, vals, holds, time.Since(start), true, s)
					}
					if time.Now().Add(poll).After(end) {
						break
					}
					time.Sleep(poll)
				}
				if !answered {
					return c.Down(s, "unicast "+s.Plan.Conf.ConsoleIP)
				}
				if silent {
					c.Errorf("xbx: the console went silent before the timeout\n")
				}
				code := c.waitDone(conds, vals, holds, time.Since(start), false, s)
				if silent {
					return ExitDown
				}
				return code
			}
		},
	})
}

func (c *Ctx) waitDone(conds []cond, vals []string, holds []bool, took time.Duration, ok bool, s *Session) int {
	var b strings.Builder
	var rows []map[string]any
	for i, cd := range conds {
		v, h := "", false
		if i < len(vals) {
			v, h = vals[i], holds[i]
		}
		fmt.Fprintf(&b, "%-24s now %-12s %v\n", cd.Text, v, map[bool]string{true: "holds", false: "does not hold"}[h])
		rows = append(rows, map[string]any{"cond": cd.Text, "value": v, "holds": h})
	}
	c.Detail = fmt.Sprintf("took=%.2fs ok=%v", took.Seconds(), ok)
	if ok {
		fmt.Fprintf(&b, "all conditions held after %.2f s\n", took.Seconds())
		c.Emit(map[string]any{"ok": true, "waited_s": took.Seconds(), "conditions": rows}, b.String())
		return ExitOK
	}
	fmt.Fprintf(&b, "timed out after %.1f s\n", took.Seconds())
	if c.JSON {
		c.Emit(map[string]any{"ok": false, "timed_out": true, "waited_s": took.Seconds(), "conditions": rows}, "")
	} else {
		c.Errorf("%s", b.String())
	}
	return ExitFailed
}
