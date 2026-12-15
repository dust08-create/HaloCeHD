package main

import (
	"bytes"
	"encoding/binary"
	"io"
	"os"
	"os/signal"
	"strings"
	"syscall"
	"testing"
)

// #858: the real command against the fake console. Stats block at fakeBase+0x10 (blkOff 0x10), ks_stats at +0x08.
const (
	wBlk  = 0x10
	wKS   = 0x08
	wByte = wBlk + writesOnOff
)

func writesEnv(t *testing.T, level byte) *cmdEnv {
	e := newCmdEnv(t)
	e.nm("tfake", map[string]uint32{"ks_stats": fakeBase + wKS})
	binary.LittleEndian.PutUint32(e.f.mem[wKS:], fakeBase+wBlk)
	binary.LittleEndian.PutUint32(e.f.mem[wBlk:], statsMagic)
	binary.LittleEndian.PutUint32(e.f.mem[wBlk+4:], 0x2F4)
	e.f.mem[wByte] = level
	return e
}

func TestWritesShowAndSet(t *testing.T) {
	e := writesEnv(t, 1)
	if code, out, errs := e.run("writes"); code != 0 || !strings.Contains(out, "write level 1") || e.f.pokes.Load() != 0 {
		t.Fatalf("show: %d %q %q", code, out, errs)
	}
	if code, out, errs := e.run("writes", "2"); code != 0 || !strings.Contains(out, "1 -> 2") || e.f.mem[wByte] != 2 {
		t.Fatalf("raise: %d %q %q mem=%d", code, out, errs, e.f.mem[wByte])
	}
	if code, out, _ := e.run("writes", "2"); code != 0 || e.f.pokes.Load() != 1 {
		t.Fatalf("same level must write nothing: %d %q pokes %d", code, out, e.f.pokes.Load())
	}
	if code, out, errs := e.run("writes", "1"); code != 0 || !strings.Contains(out, "2 -> 1") || e.f.mem[wByte] != 1 {
		t.Fatalf("lower: %d %q %q", code, out, errs)
	}
	if code, _, _ := e.run("writes", "3"); code != 2 {
		t.Fatalf("level 3 must be refused: %d", code)
	}
}

func TestWritesRefusals(t *testing.T) {
	// no stats block
	e := writesEnv(t, 1)
	binary.LittleEndian.PutUint32(e.f.mem[wKS:], 0)
	if code, _, errs := e.run("writes", "2"); code != 2 || !strings.Contains(errs, "no stats block") || e.f.pokes.Load() != 0 {
		t.Fatalf("ks_stats 0: %d %q", code, errs)
	}
	// a stale address: the header is not the magic, so not one byte is written
	e = writesEnv(t, 1)
	binary.LittleEndian.PutUint32(e.f.mem[wBlk:], 0xdeadbeef)
	if code, _, errs := e.run("writes", "2"); code != 2 || !strings.Contains(errs, "stats magic") || e.f.pokes.Load() != 0 {
		t.Fatalf("bad header: %d %q", code, errs)
	}
	// too short a block
	e = writesEnv(t, 1)
	binary.LittleEndian.PutUint32(e.f.mem[wBlk+4:], 0x100)
	if code, _, _ := e.run("writes", "2"); code != 2 || e.f.pokes.Load() != 0 {
		t.Fatalf("short block: %d", code)
	}
	// a level byte that is neither 1 nor 2
	e = writesEnv(t, 0)
	if code, _, errs := e.run("writes", "2"); code != 2 || !strings.Contains(errs, "only 1 and 2") || e.f.pokes.Load() != 0 {
		t.Fatalf("level 0: %d %q", code, errs)
	}
	// no symbols for the build
	e = writesEnv(t, 1)
	e.nm("tfake", map[string]uint32{"other": fakeBase})
	if code, _, _ := e.run("writes", "2"); code != 2 || e.f.pokes.Load() != 0 {
		t.Fatalf("no ks_stats symbol: %d", code)
	}
}

func TestWritesReadBackMismatch(t *testing.T) {
	e := writesEnv(t, 1)
	// the console ignores the write: the byte reads back unchanged, exit 1
	e.f.onPoke = func(a uint32, d []byte) { e.f.mem[wByte] = 1 }
	if code, _, errs := e.run("writes", "2"); code != 1 || !strings.Contains(errs, "reads back 1") {
		t.Fatalf("mismatch: %d %q", code, errs)
	}
}

func TestWritesFor(t *testing.T) {
	e := writesEnv(t, 1)
	// the inner command is a real one (peek); the level pokes are recorded in order
	var seen []byte
	e.f.onPoke = func(a uint32, d []byte) {
		if a == fakeBase+wByte {
			seen = append(seen, d[0])
		}
	}
	code, out, errs := e.run("writes", "2", "--for", "peek ks_stats")
	if code != 0 || e.f.mem[wByte] != 1 || len(seen) != 2 || seen[0] != 2 || seen[1] != 1 || !strings.Contains(out, "restored") {
		t.Fatalf("for: %d %q %q seen %v mem %d", code, out, errs, seen, e.f.mem[wByte])
	}
	// an inner command that fails: the level is still lowered
	seen = nil
	code, _, _ = e.run("writes", "2", "--for", "peek 0x1:4")
	if code == 0 || e.f.mem[wByte] != 1 || len(seen) != 2 {
		t.Fatalf("failing inner: %d mem %d seen %v", code, e.f.mem[wByte], seen)
	}
}

func TestPutHintOnWriteRefusal(t *testing.T) {
	for _, st := range []uint32{0x4A, 0xC0000022, 0xC00000A2} {
		var o, er bytes.Buffer
		c := &Ctx{Out: &o, Err: &er}
		if rc := c.TransferFail(nil, &JobError{Status: st}, "put"); rc != 1 || !strings.Contains(er.String(), "H720HostProof") {
			t.Fatalf("status %#x: %d %q", st, rc, er.String())
		}
	}
	var o, er bytes.Buffer
	c := &Ctx{Out: &o, Err: &er}
	if c.TransferFail(nil, &JobError{Status: 0x40}, "put"); strings.Contains(er.String(), "H720HostProof") {
		t.Fatalf("no hint for a full disk: %q", er.String())
	}
}

func TestSplitQuoted(t *testing.T) {
	got, err := splitQuoted(`put "my dir\a b.xbe" 'x y' h720dev/xbx/a.xbe ""`)
	want := []string{"put", `my dir\a b.xbe`, "x y", "h720dev/xbx/a.xbe", ""}
	if err != nil || strings.Join(got, "|") != strings.Join(want, "|") || len(got) != len(want) {
		t.Fatalf("%q %v", got, err)
	}
	if _, err := splitQuoted(`put "oops`); err == nil {
		t.Fatal("an unclosed quote must be refused")
	}
}

// the level pokes seen by the fake console, in order
func recordLevelPokes(e *cmdEnv) *[]byte {
	var seen []byte
	e.f.onPoke = func(a uint32, d []byte) {
		if a == fakeBase+wByte {
			seen = append(seen, d[0])
		}
	}
	return &seen
}

func TestWritesForRestoresOnPanic(t *testing.T) {
	e := writesEnv(t, 1)
	seen := recordLevelPokes(e)
	forRun = func([]string, io.Writer, io.Writer) int { panic("boom") }
	t.Cleanup(func() { forRun = func(a []string, o, er io.Writer) int { return realMain(a, o, er) } })
	func() {
		defer func() {
			if r := recover(); r != "boom" {
				t.Fatalf("the panic must go on after the restore: %v", r)
			}
		}()
		e.run("writes", "2", "--for", "peek ks_stats")
	}()
	if e.f.mem[wByte] != 1 || len(*seen) != 2 {
		t.Fatalf("level after panic %d, pokes %v", e.f.mem[wByte], *seen)
	}
}

func TestWritesForRestoresOnSignal(t *testing.T) {
	e := writesEnv(t, 1)
	seen := recordLevelPokes(e)
	ch := make(chan os.Signal, 1)
	forSignals = func() (chan os.Signal, func()) { return ch, func() {} }
	exited := make(chan int, 1)
	release := make(chan struct{})
	forExit = func(code int) { exited <- code; close(release) }
	forRun = func([]string, io.Writer, io.Writer) int { ch <- syscall.SIGTERM; <-release; return 0 }
	t.Cleanup(func() {
		forRun = func(a []string, o, er io.Writer) int { return realMain(a, o, er) }
		forExit = os.Exit
		forSignals = func() (chan os.Signal, func()) {
			c := make(chan os.Signal, 1)
			signal.Notify(c, os.Interrupt, syscall.SIGTERM)
			return c, func() { signal.Stop(c) }
		}
	})
	code, out, errs := e.run("writes", "2", "--for", "peek ks_stats")
	if c := <-exited; c != 130 {
		t.Fatalf("exit code %d", c)
	}
	if e.f.mem[wByte] != 1 || len(*seen) != 2 || (*seen)[1] != 1 {
		t.Fatalf("level after SIGTERM %d, pokes %v (%d %q %q)", e.f.mem[wByte], *seen, code, out, errs)
	}
}
