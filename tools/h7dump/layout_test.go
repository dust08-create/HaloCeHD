package h7dump

import (
	"os"
	"regexp"
	"strconv"
	"strings"
	"testing"
)

// headerDefs resolves every `#define DW_NAME value` of src/dw/dw.h: numbers (0x..u), other DW_ names and + sums in parentheses.
func headerDefs(t *testing.T) map[string]uint32 {
	t.Helper()
	src, err := os.ReadFile("../../src/dw/dw.h")
	if err != nil {
		t.Fatal(err)
	}
	re := regexp.MustCompile(`(?m)^#define\s+(DW_[A-Z0-9_]+)\s+(\(?[A-Za-z0-9_x+ ]+\)?)`)
	raw := map[string]string{}
	for _, m := range re.FindAllStringSubmatch(string(src), -1) {
		raw[m[1]] = strings.Trim(strings.TrimSpace(m[2]), "()")
	}
	out := map[string]uint32{}
	var eval func(name string, depth int) (uint32, bool)
	evalExpr := func(e string, depth int) (uint32, bool) {
		var sum uint32
		for _, tok := range strings.Split(e, "+") {
			tok = strings.TrimSpace(tok)
			if strings.HasPrefix(tok, "DW_") {
				v, ok := eval(tok, depth+1)
				if !ok {
					return 0, false
				}
				sum += v
				continue
			}
			v, err := strconv.ParseUint(strings.TrimSuffix(tok, "u"), 0, 32)
			if err != nil {
				return 0, false
			}
			sum += uint32(v)
		}
		return sum, true
	}
	eval = func(name string, depth int) (uint32, bool) {
		if depth > 8 {
			return 0, false
		}
		e, ok := raw[name]
		if !ok {
			return 0, false
		}
		return evalExpr(e, depth)
	}
	for name := range raw {
		if v, ok := eval(name, 0); ok {
			out[name] = v
		}
	}
	return out
}

// TestLayoutMatchesHeader: the Go constants are the header's macros (one layout, two readers).
func TestLayoutMatchesHeader(t *testing.T) {
	h := headerDefs(t)
	want := map[string]uint32{
		"DW_ARENA_PHYS": ArenaPhys, "DW_ARENA_SIZE": ArenaSize, "DW_MAGIC": Magic, "DW_VERSION": Version, "DW_CTL_SIZE": CtlSize,
		"DW_OFF_RINGS": OffRings, "DW_CLEAR_SIZE": ClearSize,
		"DW_C_MAGIC": CMagic, "DW_C_VERSION": CVersion, "DW_C_SIZE": CSize, "DW_C_PHYS": CPhys, "DW_C_BOOTSEQ": CBootSeq, "DW_C_SURVIVED": CSurvived,
		"DW_C_FLAGS": CFlags, "DW_C_HDRCRC": CHdrCRC, "DW_C_STAGE": CStage, "DW_C_STATE": CState, "DW_C_HB_ISR": CHBISR, "DW_C_HB_PRESENT": CHBPresent,
		"DW_C_WAIT_CUR": CWaitCur, "DW_C_WAIT_T0": CWaitT0, "DW_C_BOOT_TSC": CBootTSC, "DW_C_BOOT_TICK": CBootTick, "DW_C_COST": CCost,
		"DW_C_COST_N": CCostN, "DW_C_COST_BASE": CCostBase, "DW_C_ARENA_VA": CArenaVA, "DW_C_BOOT_HEADS": CBootHeads, "DW_C_COST_RAW": CCostRaw,
		"DW_C_RING_TAB": CRingTab, "DW_RING_DESC": RingDesc, "DW_NRING": NRing, "DW_NRING_MAX": NRingMax,
		"DW_R_SCOPE": RScope, "DW_R_GPU": RGPU, "DW_R_WAIT": RWait, "DW_R_CRUMB": RCrumb, "DW_R_FRAME": RFrame, "DW_R_FOP": RFop,
	}
	for n, g := range want {
		hv, ok := h[n]
		if !ok {
			t.Errorf("%s: not in src/dw/dw.h", n)
		} else if hv != g {
			t.Errorf("%s: header %#x, Go %#x", n, hv, g)
		}
	}
	// the six rings: the header's record counts and sizes are what the ring table of a fresh arena must carry (SyntheticArena below uses them)
	for i, n := range []string{"SCOPE", "GPU", "WAIT", "CRUMB", "FRAME", "FOP"} {
		for _, c := range []struct {
			suf string
			go_ uint32
		}{{"_N", RingN[i]}, {"_E", RingE[i]}, {"_OFF", RingOff[i]}} {
			v, ok := h["DW_"+n+c.suf]
			if !ok {
				t.Errorf("ring %d: DW_%s%s missing in the header", i, n, c.suf)
			} else if v != c.go_ {
				t.Errorf("ring %d: DW_%s%s header %#x, Go %#x", i, n, c.suf, v, c.go_)
			}
		}
	}
	// every ring fits in the cleared range and no two rings overlap
	type span struct{ lo, hi uint32 }
	var sp []span
	for _, n := range []string{"SCOPE", "GPU", "WAIT", "CRUMB", "FRAME", "FOP"} {
		lo := h["DW_"+n+"_OFF"]
		hi := lo + h["DW_"+n+"_N"]*h["DW_"+n+"_E"]
		if hi > h["DW_CLEAR_SIZE"] {
			t.Errorf("ring %s ends at %#x, past the cleared range %#x", n, hi, h["DW_CLEAR_SIZE"])
		}
		for _, o := range sp {
			if lo < o.hi && o.lo < hi {
				t.Errorf("ring %s [%#x,%#x) overlaps [%#x,%#x)", n, lo, hi, o.lo, o.hi)
			}
		}
		sp = append(sp, span{lo, hi})
	}
}
