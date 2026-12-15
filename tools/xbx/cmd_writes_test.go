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
	for _, c := range []struct {
		args, want string
		level      byte
		pokes      int64
	}{
		{"writes", "write level 1", 1, 0},
		{"writes 2", "1 -> 2", 2, 1},
		{"writes 2", "", 2, 1}, // the same level writes nothing
		{"writes 1", "2 -> 1", 1, 2},
	} {
		e.prints(0, c.want, strings.Fields(c.args)...)
		if l, n := e.f.mem[wByte], e.f.pokes.Load(); l != c.level || n != c.pokes {
			t.Fatalf("%s: level %d, %d pokes, want %+v", c.args, l, n, c)
		}
	}
	e.warns(2, "", "writes", "3")
}

func TestWritesRefusals(t *testing.T) {
	for _, c := range []struct {
		want     string
		level    byte
		off, val uint32
		sym      string
	}{
		{"no stats block", 1, wKS, 0, "ks_stats"},
		{"stats magic", 1, wBlk, 0xdeadbeef, "ks_stats"}, // a stale address: the header is not the magic, so not one byte is written
		{"", 1, wBlk + 4, 0x100, "ks_stats"},             // too short a block
		{"only 1 and 2", 0, wBlk + 4, 0x2F4, "ks_stats"},
		{"", 1, wBlk + 4, 0x2F4, "other"}, // no symbols for the build
	} {
		e := writesEnv(t, c.level)
		e.nm("tfake", map[string]uint32{c.sym: fakeBase + wKS})
		binary.LittleEndian.PutUint32(e.f.mem[c.off:], c.val)
		e.warns(2, c.want, "writes", "2")
		if n := e.f.pokes.Load(); n != 0 {
			t.Fatalf("%+v: %d pokes", c, n)
		}
	}
}

func TestWritesReadBackMismatch(t *testing.T) {
	e := writesEnv(t, 1)
	// the console ignores the write: the byte reads back unchanged, exit 1
	e.f.onPoke = func(a uint32, d []byte) { e.f.mem[wByte] = 1 }
	e.warns(1, "reads back 1", "writes", "2")
}

func TestWritesFor(t *testing.T) {
	e := writesEnv(t, 1)
	// the inner command is a real one (peek); the level pokes are recorded in order
	seen := recordLevelPokes(e)
	e.prints(0, "restored", "writes", "2", "--for", "peek ks_stats")
	// an inner command that fails: the level is still lowered
	code, _, _ := e.run("writes", "2", "--for", "peek 0x1:4")
	if code == 0 || e.f.mem[wByte] != 1 || string(*seen) != "\x02\x01\x02\x01" {
		t.Fatalf("failing inner: %d mem %d seen %v", code, e.f.mem[wByte], *seen)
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
