package main

import (
	"encoding/binary"
	"strings"
	"testing"
)

func makeThermalBytes(flags uint32, mode, smart byte) []byte {
	b := make([]byte, thermalSize)
	binary.LittleEndian.PutUint32(b[0x00:], thermalMagic)
	binary.LittleEndian.PutUint32(b[0x04:], thermalSize)
	b[0x08], b[0x09], b[0x0A] = 62, 46, 45
	b[0x0B], b[0x0C] = 38, 39
	b[0x0D], b[0x0E], b[0x0F] = 60, 55, 50
	b[0x10], b[0x11], b[0x12], b[0x13] = 20, mode, smart, 1
	b[0x14], b[0x15], b[0x16], b[0x17] = 71, 50, 48, 42
	binary.LittleEndian.PutUint32(b[0x18:], 120)
	binary.LittleEndian.PutUint32(b[0x1C:], 12)
	binary.LittleEndian.PutUint32(b[0x20:], 2)
	binary.LittleEndian.PutUint32(b[0x24:], 3)
	binary.LittleEndian.PutUint32(b[0x28:], 4)
	binary.LittleEndian.PutUint32(b[0x2C:], flags)
	return b
}

func TestParseThermalBlock(t *testing.T) {
	adm, ok := parseThermalBlock(makeThermalBytes(0x0B, 1, 1))
	if !ok || adm["available"] != true || adm["source"] != "adm1032" || adm["mode"] != "curve" || adm["smart_state"] != "ok" {
		t.Fatalf("unexpected ADM1032 parse: %+v ok=%v", adm, ok)
	}
	if adm["cpu_c"] != 62 || adm["board_c"] != 46 || adm["hdd_c"] != 45 || adm["fan_pct"] != 76 || adm["fan_cmd_pct"] != 78 || adm["floor_pct"] != 40 || adm["peak_fan_pct"] != 84 {
		t.Fatalf("unexpected ADM1032 values: %+v", adm)
	}
	if adm["samples"] != uint32(120) || adm["smart_samples"] != uint32(12) || adm["smart_fails"] != uint32(2) || adm["smb_errors"] != uint32(3) || adm["busy_skips"] != uint32(4) {
		t.Fatalf("unexpected ADM1032 counters: %+v", adm)
	}
	s := thermalText(adm)
	if !strings.Contains(s, "cpu=62C") || !strings.Contains(s, "src=adm1032") || !strings.Contains(s, "smart=ok") || !strings.Contains(s, "mode=curve") {
		t.Fatalf("unexpected text format: %s", s)
	}

	smc, ok := parseThermalBlock(makeThermalBytes(0x03, 2, 4))
	if !ok || smc["source"] != "smc" || smc["mode"] != "failsafe" || smc["smart_state"] != "busy_skip" {
		t.Fatalf("unexpected SMC parse: %+v ok=%v", smc, ok)
	}
	for _, st := range []struct {
		code byte
		want string
	}{{0, "pending"}, {1, "ok"}, {2, "unsupported"}, {3, "disabled_err"}, {4, "busy_skip"}, {9, "unknown"}} {
		got, _ := parseThermalBlock(makeThermalBytes(1, 0, st.code))
		if got["smart_state"] != st.want {
			t.Fatalf("smart %d: got %q want %q", st.code, got["smart_state"], st.want)
		}
	}

	if _, ok := parseThermalBlock(nil); ok {
		t.Fatal("nil block must fail")
	}
	badMagic := makeThermalBytes(1, 0, 0)
	badMagic[0] ^= 0xFF
	if th, ok := parseThermalBlock(badMagic); ok || th["available"] != false || !strings.Contains(thermalText(th), "unavailable") {
		t.Fatalf("bad magic must return unavailable: %+v ok=%v", th, ok)
	}
	badSize := makeThermalBytes(1, 0, 0)
	binary.LittleEndian.PutUint32(badSize[0x04:], 0x20)
	if _, ok := parseThermalBlock(badSize); ok {
		t.Fatal("undersized block must fail")
	}
}
