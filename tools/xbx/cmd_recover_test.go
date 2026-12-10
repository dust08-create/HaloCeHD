package main

import (
	"encoding/binary"
	"strings"
	"testing"
)

// #678: the recover commands run the real client against the fake console; the fake's memory plays the part of dw_hold_w, and a poke of the command word makes it "reboot".

func (e *cmdEnv) holdMem(st, left, lim, armed uint32) {
	e.f.mu.Lock()
	defer e.f.mu.Unlock()
	binary.LittleEndian.PutUint32(e.f.mem[0x200:], st)
	binary.LittleEndian.PutUint32(e.f.mem[0x20C:], left)
	binary.LittleEndian.PutUint32(e.f.mem[0x208:], lim)
	binary.LittleEndian.PutUint32(e.f.mem[0x220:], armed)
	binary.LittleEndian.PutUint32(e.f.mem[0x214:], 0x1234)
}

func TestCmdRecover(t *testing.T) {
	e := newCmdEnv(t)
	e.nm("tfake", map[string]uint32{"dw_hold_w": fakeBase + 0x200, "dw_hold_s": fakeBase + 0x220})
	e.holdMem(holdIdle, 0, 0, 60)
	if code, out, errs := e.run("recover", "status"); code != 0 || !strings.Contains(out, "idle") || !strings.Contains(out, "armed for 60 s") {
		t.Fatalf("idle status: %d %q %q", code, out, errs)
	}
	// not holding: resume is refused and nothing is written
	if code, _, errs := e.run("recover", "resume"); code != 2 || !strings.Contains(errs, "not holding") || e.f.pokes.Load() != 0 {
		t.Fatalf("resume when idle: %d %q (%d pokes)", code, errs, e.f.pokes.Load())
	}
	e.holdMem(holdHolding, 42, 60, 60)
	if code, out, errs := e.run("recover", "status"); code != 0 || !strings.Contains(out, "HOLDING") || !strings.Contains(out, "42 s of 60") || !strings.Contains(out, "0x00001234") {
		t.Fatalf("holding status: %d %q %q", code, out, errs)
	}
	// the console takes the command word: the game relaunches with a new boot id
	var got uint32
	e.f.onPoke = func(a uint32, d []byte) {
		if a == fakeBase+0x204 {
			got = binary.LittleEndian.Uint32(d)
			e.f.boot = 0xB008
		}
	}
	code, out, errs := e.run("recover", "dump")
	if code != 0 || got != 2 || !strings.Contains(out, "relaunched") || !strings.Contains(out, "0000b008") {
		t.Fatalf("dump: %d %q %q cmd=%d", code, out, errs, got)
	}
	// a hold that never ends in a boot: resume fails (exit 1) after the wait
	e.holdMem(holdHolding, 42, 60, 60)
	e.f.onPoke = nil
	if code, _, errs := e.run("recover", "resume", "--wait", "1s"); code != 1 || !strings.Contains(errs, "no new boot") {
		t.Fatalf("resume without a boot: %d %q", code, errs)
	}
}

// A refused hold (state 5) reads with its reason; a command word the console refuses to take fails (exit 1) instead of waiting for a boot.
func TestCmdRecoverRefusedAndPokeStatus(t *testing.T) {
	e := newCmdEnv(t)
	e.nm("tfake", map[string]uint32{"dw_hold_w": fakeBase + 0x200, "dw_hold_s": fakeBase + 0x220})
	e.holdMem(holdRefused, 0, 0, 60)
	binary.LittleEndian.PutUint32(e.f.mem[0x21C:], 4)
	if code, out, errs := e.run("recover", "status"); code != 0 || !strings.Contains(out, "refused (not Tier A)") || !strings.Contains(out, "no relaunch available") {
		t.Fatalf("refused status: %d %q %q", code, out, errs)
	}
	// holding, but the console answers the poke of the command word with a refusal (read-only range)
	e.nm("tfake", map[string]uint32{"dw_hold_w": fakeBase + 0x7FC, "dw_hold_s": fakeBase + 0x220})
	e.f.mu.Lock()
	binary.LittleEndian.PutUint32(e.f.mem[0x7FC:], holdHolding)
	e.f.mu.Unlock()
	if code, _, errs := e.run("recover", "resume", "--wait", "1s"); code != 1 || !strings.Contains(errs, "not accepted") {
		t.Fatalf("a refused command word: %d %q", code, errs)
	}
}
