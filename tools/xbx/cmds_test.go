package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func fakeSyms(m map[string]uint32) symLookup {
	return func(n string) (uint32, error) {
		if a, ok := m[n]; ok {
			return a, nil
		}
		return 0, fmt.Errorf("no symbol %q", n)
	}
}

func TestParseTargets(t *testing.T) {
	sym := fakeSyms(map[string]uint32{"cm_on": 0x438cc8})
	if a, err := parseAddr("cm_on+0x4", sym); err != nil || a != 0x438ccc {
		t.Fatalf("%#x %v", a, err)
	}
	if a, err := parseAddr("0x1B2A40", nil); err != nil || a != 0x1b2a40 {
		t.Fatalf("%#x %v", a, err)
	}
	if _, err := parseAddr("cm_on", nil); err == nil {
		t.Fatal("a symbol without a table must fail")
	}
	if _, err := parseAddr("0xFFFFFFFF+0x2", nil); err == nil {
		t.Fatal("overflow must fail")
	}
	r, err := parsePeekSpec("cm_on:16", sym, 100)
	if err != nil || r.Len != 16 || r.Addr != 0x438cc8 {
		t.Fatalf("%+v %v", r, err)
	}
	if _, err := parsePeekSpec("cm_on:200", sym, 100); err == nil {
		t.Fatal("over max-len must fail")
	}
	p, err := parsePokeSpec("cm_on=u32:1", sym)
	if err != nil || !bytes.Equal(p.Data, []byte{1, 0, 0, 0}) {
		t.Fatalf("%+v %v", p, err)
	}
	for in, want := range map[string]string{"u8:255": "ff", "u16:0x102": "0201", "i32:-1": "ffffffff", "f32:1": "0000803f", "hex:9090": "9090"} {
		b, err := parseValue(in)
		if err != nil || fmt.Sprintf("%x", b) != want {
			t.Fatalf("%s -> %x %v, want %s", in, b, err, want)
		}
	}
	for _, bad := range []string{"u8:256", "7", "hex:9", "q:1", "u32:x"} {
		if _, err := parseValue(bad); err == nil {
			t.Fatalf("%q must fail", bad)
		}
	}
}

func TestParseCond(t *testing.T) {
	c, err := parseCond("frame>=600")
	if err != nil || c.Mem || c.Op != ">=" {
		t.Fatalf("%+v %v", c, err)
	}
	ok, v := c.eval(StatusInfo{Frame: 700}, 0)
	if !ok || v != "700" {
		t.Fatal(ok, v)
	}
	c, _ = parseCond("map==b30")
	if ok, _ := c.eval(StatusInfo{Map: "b30"}, 0); !ok {
		t.Fatal("map==b30")
	}
	if ok, _ := c.eval(StatusInfo{Map: "a10"}, 0); ok {
		t.Fatal("map==b30 on a10")
	}
	c, err = parseCond("cm_on:u8==1")
	if err != nil || !c.Mem || c.Spec != "cm_on" || c.Width != 1 {
		t.Fatalf("%+v %v", c, err)
	}
	if ok, _ := c.eval(StatusInfo{}, 1); !ok {
		t.Fatal("mem == 1")
	}
	for _, bad := range []string{"frame", "map>=3", "frame>=x", "cm_on:u64==1"} {
		if _, err := parseCond(bad); err == nil {
			t.Fatalf("%q must fail", bad)
		}
	}
}

func TestTogglesData(t *testing.T) {
	ts, err := loadToggles()
	if err != nil {
		t.Fatal(err)
	}
	c, err := findToggle(ts, "camo")
	if err != nil || c.Symbol != "cm_req" || c.State != "cm_on" || c.Mode != "edge" {
		t.Fatalf("%+v %v", c, err)
	}
	if c.stateOf([]byte{1, 0, 0, 0}) != "on" || c.stateOf([]byte{0, 0, 0, 0}) != "off" {
		t.Fatal("edge state")
	}
	lv := Toggle{Type: "u8", StateType: "u8", Mode: "level", On: []byte{2}, Off: []byte{0}}
	if lv.stateOf([]byte{2}) != "on" || lv.stateOf([]byte{0}) != "off" || lv.stateOf([]byte{1}) != "other" {
		t.Fatal("level state")
	}
	if _, err := findToggle(ts, "nope"); err == nil || !strings.Contains(err.Error(), "camo") {
		t.Fatalf("unknown toggle error should list the known ones: %v", err)
	}
	if _, err := parseToggles([]map[string]string{{"name": "x", "symbol": "s", "type": "u32", "on": "1", "off": "0", "mode": "sideways"}}); err == nil {
		t.Fatal("bad mode must fail")
	}
}

// RequireSeat: free seat, other ticket's seat, stale seat and our own seat.
func TestRequireSeat(t *testing.T) {
	dir := t.TempDir()
	t.Setenv("XBX_AGENT", dir)
	run := func(ticket string) (int, bool, string) {
		var out, errb bytes.Buffer
		c := &Ctx{Ticket: ticket, Out: &out, Err: &errb}
		code, ok := c.RequireSeat()
		return code, ok, errb.String()
	}
	if code, ok, msg := run("628"); ok || code != ExitRefused || !strings.Contains(msg, "seat take") {
		t.Fatalf("free seat: %d %v %q", code, ok, msg)
	}
	if code, ok, _ := run(""); ok || code != ExitRefused {
		t.Fatal("no ticket must refuse")
	}
	write := func(l Lock) {
		b, _ := json.Marshal(l)
		if err := os.WriteFile(filepath.Join(dir, seatFile), b, 0o644); err != nil {
			t.Fatal(err)
		}
	}
	now := time.Now().Unix()
	write(Lock{Holder: "other", Ticket: "999", Taken: now, Expires: now + 600})
	if code, ok, msg := run("628"); ok || code != ExitRefused || !strings.Contains(msg, "999") {
		t.Fatalf("other's seat: %d %v %q", code, ok, msg)
	}
	write(Lock{Holder: "me", Ticket: "628", Taken: now - 100, Expires: now - 10})
	if code, ok, msg := run("628"); ok || code != ExitRefused || !strings.Contains(msg, "stale") {
		t.Fatalf("stale seat: %d %v %q", code, ok, msg)
	}
	write(Lock{Holder: "me", Ticket: "628", Taken: now, Expires: now + 600})
	if code, ok, msg := run("628"); !ok || code != 0 {
		t.Fatalf("own seat: %d %v %q", code, ok, msg)
	}
}

func TestTimingsHaveXLKeys(t *testing.T) {
	tm, err := loadTimings()
	if err != nil {
		t.Fatal(err)
	}
	if p, err := tm.Int("xl_port"); err != nil || p != 7721 {
		t.Fatalf("xl_port %d %v", p, err)
	}
	if c, err := loadRTOCfg(tm); err != nil || c.Min != 30*time.Millisecond || c.Max != 500*time.Millisecond || c.K != 4 {
		t.Fatalf("%+v %v", c, err)
	}
}
