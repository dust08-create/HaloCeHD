package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"os"
	"strconv"
	"sync"
	"sync/atomic"
	"time"
)

func init() {
	register(&Cmd{
		Name:    "ram",
		Short:   "capture console memory to a file",
		Summary: "capture console memory to a file with pipelined peeks (ADDR LEN)",
		Usage:   "xbx --ticket N ram [--out FILE] ADDR LEN",
		Help: `
Copies LEN bytes of console memory from ADDR to a file by many peeks in flight at once (up to
data/timings.tsv ram_inflight, each ram_piece bytes). A peek is answered in the console's receive
handler without stopping the game, so the capture is live, not a snapshot: a value the game
thread writes meanwhile can be torn between pieces. (There is no freeze: the console has no op
that stops the game thread.) A page the console cannot read is a hole, filled with zero bytes and
listed in the report (exit 1: the file is complete only where there is no hole).

ADDR and LEN are numbers (0x hex or decimal); LEN accepts a K or M suffix (64M = 64 MiB).
Default file: ram_<ADDR>_<LEN>.bin in the current folder.

Arguments:
  --out FILE   the file to write

Example:
  xbx --ticket 630 ram --out hud.bin 0x2f0000 64K

Exit codes: 0 captured; 1 some range unreadable (holes) or failed; 2 refused (bad ADDR or LEN, no seat); 3 console down.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			out := fs.String("out", "", "output file")
			bind := fs.String("bind", "", "PC adapter address")
			return func(c *Ctx, pos []string) int {
				if len(pos) != 2 {
					return c.Refuse("usage", "want ADDR LEN (see: xbx ram --help)", nil)
				}
				addr, err := strconv.ParseUint(pos[0], 0, 32)
				if err != nil {
					return c.Refuse("bad-addr", fmt.Sprintf("ADDR %q: want a 32-bit number", pos[0]), nil)
				}
				n, err := parseSize(pos[1])
				if err != nil || n == 0 || addr+n > 1<<32 {
					return c.Refuse("bad-len", fmt.Sprintf("LEN %q: want 1 byte up to the end of the 32-bit address space (K and M suffixes allowed)", pos[1]), nil)
				}
				file := *out
				if file == "" {
					file = ramDefaultFile(fmt.Sprintf("ram_%08x_%x.bin", addr, n))
				}
				s, rc := c.Open(*bind)
				if s == nil {
					return rc
				}
				defer s.Close()
				f, err := os.Create(file)
				if err != nil {
					return c.Refuse("bad-file", err.Error(), nil)
				}
				defer f.Close()
				rep, err := s.X.capture(uint32(addr), int(n), s.Bulk, f, s.Timeout)
				if err != nil {
					return c.Fatal(s, err)
				}
				code := ExitOK
				if len(rep.Holes) > 0 {
					code = ExitFailed
				}
				text := fmt.Sprintf("captured %d bytes from %#x to %s in %.2f s = %.2f MB/s (%d datagrams re-sent)\n", n, addr, file, rep.Dur.Seconds(), float64(n)/rep.Dur.Seconds()/1e6, rep.Resent)
				var hs []map[string]any
				for _, h := range rep.Holes {
					text += fmt.Sprintf("hole: %#x..%#x is not readable on the console (zero bytes in the file)\n", h.Lo, h.Hi)
					hs = append(hs, map[string]any{"lo": h.Lo, "hi": h.Hi})
				}
				c.Detail = fmt.Sprintf("%d bytes %.2fMB/s holes=%d", n, float64(n)/rep.Dur.Seconds()/1e6, len(rep.Holes))
				c.Emit(map[string]any{"ok": code == ExitOK, "file": file, "bytes": n, "seconds": rep.Dur.Seconds(), "mb_per_s": float64(n) / rep.Dur.Seconds() / 1e6, "resent": rep.Resent, "holes": hs}, text)
				return code
			}
		},
	})
}

// parseSize reads 123, 0x1000, 64K, 16M.
func parseSize(s string) (uint64, error) {
	mul := uint64(1)
	if l := len(s); l > 1 {
		switch s[l-1] {
		case 'k', 'K':
			mul, s = 1<<10, s[:l-1]
		case 'm', 'M':
			mul, s = 1<<20, s[:l-1]
		}
	}
	v, err := strconv.ParseUint(s, 0, 32)
	return v * mul, err
}

// CaptureReport is what a ram capture found.
type CaptureReport struct {
	Dur    time.Duration
	Resent int64
	Holes  []Range
}

// capture reads [addr, addr+n) with up to cfg.RamInfl peeks of cfg.RamPiece bytes in flight and
// writes the bytes at their offsets into w. A piece the console cannot read is retried page by
// page; the pages that still fail are holes (zero bytes).
func (x *XL) capture(addr uint32, n int, cfg bulkCfg, w *os.File, per time.Duration) (*CaptureReport, error) {
	t0, resent0 := time.Now(), x.Resent.Load()
	var next atomic.Int64
	var mu sync.Mutex
	var holes []Range
	var firstErr error
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	var wg sync.WaitGroup
	one := func(a uint32, l int) ([]byte, bool, error) {
		r, err := x.Peek([]PeekReq{{Addr: a, Len: l}}, time.Now().Add(per))
		if err != nil {
			return nil, false, err
		}
		return r[0].Data, r[0].Status == 0, nil
	}
	for i := 0; i < cfg.RamInfl; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for ctx.Err() == nil {
				off := int(next.Add(int64(cfg.RamPiece))) - cfg.RamPiece
				if off >= n {
					return
				}
				l := min(cfg.RamPiece, n-off)
				fail := func(err error) {
					mu.Lock()
					if firstErr == nil {
						firstErr = err
					}
					mu.Unlock()
					cancel()
				}
				data, ok, err := one(addr+uint32(off), l)
				if err != nil {
					fail(err)
					return
				}
				if ok {
					if _, err := w.WriteAt(data, int64(off)); err != nil {
						fail(err)
						return
					}
					continue
				}
				// some page of the piece is unreadable: ask page by page
				for p := off; p < off+l; {
					a := addr + uint32(p)
					e := min(off+l, p+(0x1000-int(a&0xFFF)))
					d, ok, err := one(a, e-p)
					if err != nil {
						fail(err)
						return
					}
					if ok {
						if _, err := w.WriteAt(d, int64(p)); err != nil {
							fail(err)
							return
						}
					} else {
						mu.Lock()
						holes = append(holes, Range{a, a + uint32(e-p)})
						mu.Unlock()
					}
					p = e
				}
			}
		}()
	}
	wg.Wait()
	if firstErr != nil {
		return nil, firstErr
	}
	if err := ctx.Err(); err != nil && !errors.Is(err, context.Canceled) {
		return nil, err
	}
	if err := w.Truncate(int64(n)); err != nil { // a hole at the end leaves no bytes written: the file is still LEN long
		return nil, err
	}
	return &CaptureReport{Dur: time.Since(t0), Resent: x.Resent.Load() - resent0, Holes: mergeHoles(holes)}, nil
}

// mergeHoles sorts the holes and joins touching ones.
func mergeHoles(h []Range) []Range {
	for i := 1; i < len(h); i++ { // insertion sort: few holes
		for j := i; j > 0 && h[j].Lo < h[j-1].Lo; j-- {
			h[j], h[j-1] = h[j-1], h[j]
		}
	}
	var out []Range
	for _, r := range h {
		if k := len(out) - 1; k >= 0 && out[k].Hi == r.Lo {
			out[k].Hi = r.Hi
		} else {
			out = append(out, r)
		}
	}
	return out
}
