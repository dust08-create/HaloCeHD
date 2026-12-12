package main

import (
	"context"
	"fmt"
	"sort"
	"strings"
	"time"
)

// dpath (#257, D-arch-64 and its 12-01 addendum, D-arch-74; port of git:archive/gate-pre-h7:gate/crates/checks/src/dpath.rs for #749): the built
// release image holds no `\??\D:` path but the ones the release writes. The check reads the image's bytes (ASCII and
// UTF-16LE, the two ways a path literal sits in a binary), so a path built by a macro or an included file is seen as the
// compiler left it. Limit: a path assembled at run time from pieces is not detectable; the source guards by flavour remain
// the rule for those. The allowlist changes only with an owner line on #238.

const dpathPrefix = `\??\D:`

// dpathAllowed: the ini, the screenshots folder, the two literals of the direct-boot D: remap fx_dmap (src/fsx.c).
// Anything inside `\??\D:\screenshots\` is allowed too (see dpathOK).
var dpathAllowed = []string{`\??\D:\screenshots`, `\??\D:\halo_hd.ini`, `\??\D:\`, `\??\D:`}

// dpathOK: a listed string, or a path inside the screenshots folder (after a separator, so `\??\D:\screenshotsX` is not)
// whose components are all non-empty and none is `.` or `..`.
func dpathOK(path string) bool {
	for _, a := range dpathAllowed {
		if path == a {
			return true
		}
	}
	rest, ok := strings.CutPrefix(path, dpathAllowed[0])
	if !ok {
		return false
	}
	inside, ok := strings.CutPrefix(rest, `\`)
	if !ok {
		return false
	}
	for _, c := range strings.Split(inside, `\`) {
		if c == "" || c == "." || c == ".." {
			return false
		}
	}
	return true
}

const dpathMax = 128 // a path literal is a C string; a longer run is cut and is a violation

type dpathHit struct {
	off   int
	wide  bool
	path  string
	dirty bool // not ended by NUL (or the end of the image) after printable characters only
}

func dpathPrefixAt(img []byte, i, step int) bool {
	for k := 0; k < len(dpathPrefix); k++ {
		p := i + k*step
		if p >= len(img) {
			return false
		}
		want := dpathPrefix[k]
		b := img[p]
		if !(b == want || (k == 4 && b == want+('a'-'A'))) { // the drive letter, either case
			return false
		}
		if step == 2 && (p+1 >= len(img) || img[p+1] != 0) {
			return false
		}
	}
	return true
}

func dpathRead(img []byte, i, step int) (string, bool) {
	var s strings.Builder
	dirty := false
	for k := 0; k <= dpathMax; k++ {
		p := i + k*step
		if p >= len(img) {
			break
		}
		b := img[p]
		var hi byte
		if step == 2 && p+1 < len(img) {
			hi = img[p+1]
		}
		if b == 0 && hi == 0 {
			break
		}
		if k == dpathMax {
			dirty = true
			break
		}
		if b >= 0x20 && b < 0x7f && hi == 0 {
			s.WriteByte(b)
		} else {
			dirty = true
			fmt.Fprintf(&s, `\x%02x`, b)
			if hi != 0 {
				fmt.Fprintf(&s, `\x%02x`, hi)
			}
		}
	}
	return s.String(), dirty
}

// dpathScan is every `\??\D:` literal of img, in offset order, ASCII and UTF-16LE.
func dpathScan(img []byte) []dpathHit {
	var hits []dpathHit
	for _, step := range []int{1, 2} {
		n := len(dpathPrefix) * step
		for i := 0; i+n <= len(img); i++ {
			if dpathPrefixAt(img, i, step) {
				p, d := dpathRead(img, i, step)
				hits = append(hits, dpathHit{i, step == 2, p, d})
			}
		}
	}
	sort.SliceStable(hits, func(i, j int) bool { return hits[i].off < hits[j].off })
	return hits
}

// dpathViolations are the literals that are not on the allowlist and are not the stock image's own (the same literal at
// the same offset: Halo's own link name is not ours to remove).
func dpathViolations(img, stock []byte) []dpathHit {
	own := dpathScan(stock)
	var bad []dpathHit
	for _, h := range dpathScan(img) {
		if !(h.dirty || !dpathOK(h.path)) {
			continue
		}
		stockOwn := false
		for _, o := range own {
			if o == h {
				stockOwn = true
			}
		}
		if !stockOwn {
			bad = append(bad, h)
		}
	}
	return bad
}

func init() {
	registerCheck(&Check{
		ID:     "dpath",
		Short:  "the release image holds no D: path literal but the ones the release writes",
		Rule:   "D-arch-64, D-arch-74 (#257)",
		Inputs: buildInputs,
		Needs:  "build",
		Budget: 15 * time.Second,
		Run:    checkDpath,
	})
}

func checkDpath(ctx context.Context, e *Env) ([]Finding, error) {
	st, err := needStage(e)
	if err != nil {
		return nil, err
	}
	fb := st.head("release")
	if fb == nil || fb.A == nil {
		return nil, nil // the release did not build: the build check says so
	}
	all := dpathScan(fb.A.Xbe)
	bad := dpathViolations(fb.A.Xbe, st.Stock)
	e.Note("dpath", "dpath release: %d D: literal(s), %d not on the allowlist", len(all), len(bad))
	var out []Finding
	for _, h := range bad {
		enc := "ascii"
		if h.wide {
			enc = "utf16"
		}
		out = append(out, Finding{File: "release image", Rule: "dpath",
			Msg: fmt.Sprintf("D: literal not on the allowlist at %#08x %s %q", h.off, enc, h.path),
			Fix: "guard the path by flavour (PLAYTEST / TELEM) in the source; the allowlist (" + strings.Join(dpathAllowed, ", ") + ") changes only with an owner line on #238"})
	}
	return out, nil
}
