package main

import (
	"encoding/binary"
	"encoding/json"
	"hash/crc32"
	"strings"
	"testing"
)

func TestDecodeRB(t *testing.T) {
	cases := []struct {
		w    [rbWords]uint32
		want RBInfo
	}{
		{[rbWords]uint32{}, RBInfo{L5: "normal"}},
		{[rbWords]uint32{0x12345678, 9, 9, 1}, RBInfo{L5: "normal"}}, // a wrong magic reads as no history
		{[rbWords]uint32{rbMagic, 2, 0x00030007, 0}, RBInfo{Valid: true, Fails: 2, Cause: 7, Stage: 3, L5: "normal"}},
		{[rbWords]uint32{rbMagic, 3, 0, 0}, RBInfo{Valid: true, Fails: 3, L5: "shell"}},
		{[rbWords]uint32{rbMagic, 0, 0, 1}, RBInfo{Valid: true, Healthy: true, L5: "normal"}},
		{[rbWords]uint32{rbMagic, 1, 0, 2}, RBInfo{Valid: true, Fails: 1, L5: "normal"}}, // healthy means exactly 1
	}
	for i, c := range cases {
		if got := decodeRB(c.w); got != c.want {
			t.Errorf("case %d: got %+v, want %+v", i, got, c.want)
		}
	}
}

func TestDecodeCrash(t *testing.T) {
	live := [rbWords]uint32{rbMagic, 0, 0, 1}
	// rl_stk_in[4], stk_st, stk_adr, stk_room, shell_mode, shell_ticks, settled, rl_st, rl_err
	w := []uint32{rbMagic, 4, 0x00010002, 0, 4, 0x80048dc4, 28, 2, 50, 0, 2, 3}
	r := decodeCrash(w, &live)
	if r.Carrier != "ok" || r.CellAddr != "0x80048dc4" || r.CellRoom != 28 || r.Boot.L5 != "shell" || r.Live == nil || !r.Live.Healthy {
		t.Fatalf("bad report %+v", r)
	}
	if r.Request != "refused: profiler hook installed" || r.Shell != "parked in the recovery shell" {
		t.Fatalf("bad names %q / %q", r.Request, r.Shell)
	}
	txt := r.text()
	for _, s := range []string{"cell 0x80048dc4", "fails 4, cause 2, stage 1", "next dev boot: shell", "now:     fails 0", "(50 ticks)"} {
		if !strings.Contains(txt, s) {
			t.Errorf("text lacks %q:\n%s", s, txt)
		}
	}
	if r := decodeCrash(make([]uint32, 12), nil); r.Carrier != "not read yet" || r.Request != "idle" || r.CellAddr != "" || r.Live != nil {
		t.Fatalf("zero words: %+v", r)
	}
	w[4], w[10] = 9, 6
	if r := decodeCrash(w, nil); r.Carrier != "unknown (9)" || r.Request != "unknown (6)" {
		t.Fatalf("unknown values: %+v", r)
	}
	if !strings.Contains(decodeCrash(make([]uint32, 12), nil).text(), "no history") {
		t.Fatal("empty block must read as no history")
	}
}

// crashRecord builds a valid H7CR record (layout mirrors decodeCrashDump) with
// distinct values in every field, 3 crumbs, and stack words 0, 2, and 63 valid.
func crashRecord() []byte {
	b := make([]byte, crashSize)
	put32 := func(o int, v uint32) { binary.LittleEndian.PutUint32(b[o:], v) }
	put16 := func(o int, v uint16) { binary.LittleEndian.PutUint16(b[o:], v) }
	put32(0, crashMagic)
	put16(4, crashVersion)
	put16(6, crashSize)
	put32(0xC, 0xA5)    // flags
	put32(0x10, 7)      // trigger
	put32(0x14, 14)     // vector
	put32(0x18, 0x2)    // err code
	put32(0x1C, 42)     // boot id
	put32(0x20, 123456) // uptime ms
	copy(b[0x24:0x34], "gate-140")
	for i := range 10 {
		put32(0x34+4*i, uint32(0x100+i)) // regs, eip = Regs[8] = 0x108
	}
	for i := range 3 {
		put32(0x5C+4*i, uint32(0x200+i)) // cr0/cr2/cr3
		put32(0x2D0+4*i, uint32(300+i))  // watchdog
	}
	for i := range 6 {
		put16(0x68+2*i, uint16(0x10+i)) // segs
	}
	for i := range 8 {
		put32(0x74+4*i, uint32(400+i)) // telem; [6] overwritten below
	}
	put32(0x74+4*6, 3) // crumb head: 3 valid crumbs
	for i := range 12 {
		put32(0x94+4*i, uint32(0x500+i)) // nv2a
	}
	for i := range 3 {
		o := 0xD0 + 16*i
		put32(o, uint32(1000+i))
		put16(o+4, uint16(20+i))
		put16(o+6, uint16(i))
		put32(o+8, uint32(0xA00+i))
		put32(o+12, uint32(0xB00+i))
	}
	put32(0xC8, 1|1<<2) // stack mask low: words 0 and 2
	put32(0xCC, 1<<31)  // stack mask high: word 63
	put32(0x1D0, 0xC00)
	put32(0x1D0+8, 0xC02)
	put32(0x1D0+4*63, 0xC3F)
	put32(8, crc32.ChecksumIEEE(b[0x10:]))
	return b
}

func fixCrashCRC(b []byte) {
	binary.LittleEndian.PutUint32(b[8:], crc32.ChecksumIEEE(b[0x10:]))
}

func TestDecodeCrashDumpValid(t *testing.T) {
	d, err := decodeCrashDump(crashRecord())
	if err != nil {
		t.Fatal(err)
	}
	if d.Flags != 0xA5 || d.Trigger != 7 || d.Vector != 14 || d.ErrCode != 2 || d.BootID != 42 || d.UptimeMS != 123456 {
		t.Fatalf("header %+v", d)
	}
	if d.BuildTag != "gate-140" {
		t.Fatalf("tag %q", d.BuildTag)
	}
	if d.Regs[0] != 0x100 || d.Regs[8] != 0x108 || d.Regs[9] != 0x109 {
		t.Fatalf("regs %x", d.Regs)
	}
	if d.CR != [3]uint32{0x200, 0x201, 0x202} || d.Segs != [6]uint16{0x10, 0x11, 0x12, 0x13, 0x14, 0x15} {
		t.Fatalf("cr/segs %x %x", d.CR, d.Segs)
	}
	if d.Telem[0] != 400 || d.Telem[6] != 3 || d.Telem[7] != 407 || d.NV2A[0] != 0x500 || d.NV2A[11] != 0x50B {
		t.Fatalf("telem/nv2a %v %x", d.Telem, d.NV2A)
	}
	if d.Watchdog != [3]uint32{300, 301, 302} {
		t.Fatalf("watchdog %v", d.Watchdog)
	}
	if len(d.Crumbs) != 3 || d.Crumbs[0] != (Crumb{1000, 20, 0, 0xA00, 0xB00}) || d.Crumbs[2].MS != 1002 || d.Crumbs[2].Stage != 22 {
		t.Fatalf("crumbs %+v", d.Crumbs)
	}
	if len(d.Stack) != 3 || d.Stack[0] != 0xC00 || d.Stack[1] != 0xC02 || d.Stack[2] != 0xC3F {
		t.Fatalf("stack %x", d.Stack)
	}
	// Trailing bytes past the 1024-byte record are ignored.
	if d2, err := decodeCrashDump(append(crashRecord(), 0xFF, 0xFF)); err != nil || d2.Trigger != 7 {
		t.Fatalf("trailing bytes: %+v %v", d2, err)
	}
}

func TestDecodeCrashDumpTextAndJSON(t *testing.T) {
	d, err := decodeCrashDump(crashRecord())
	if err != nil {
		t.Fatal(err)
	}
	txt := d.text()
	for _, s := range []string{
		"H7CR crash record: trigger 7 vector 14 err 0x2 boot 42 uptime 123456 ms tag \"gate-140\" flags 0xa5\n",
		"eax 00000100 ebx 00000101 ecx 00000102 edx 00000103 esi 00000104 edi 00000105 ebp 00000106 esp 00000107 eip 00000108 eflags 00000109\n",
		"cr0 00000200 cr2 00000201 cr3 00000202 cs 0010 ss 0011 ds 0012 es 0013 fs 0014 gs 0015\n",
		"telem frame=400 where=401 seq=402 dv_mem=403 gpu_wait=404 tsc_lo=00000195 crumb_head=3 refused=407\n",
		"nv2a 00000500 00000501 00000502 00000503 00000504 00000505 00000506 00000507 00000508 00000509 0000050a 0000050b\n",
		"watchdog last_kick=300 deadline=301 period=302 ms\n",
		"crumb 0: 1000 ms stage 20 flags 0x0 arg0 0xa00 arg1 0xb00\n",
		"crumb 2: 1002 ms stage 22 flags 0x2 arg0 0xa02 arg1 0xb02\n",
		"stack[0] 00000c00\n", "stack[2] 00000c3f\n",
	} {
		if !strings.Contains(txt, s) {
			t.Errorf("text lacks %q:\n%s", s, txt)
		}
	}
	raw, err := json.Marshal(d)
	if err != nil {
		t.Fatal(err)
	}
	var m map[string]any
	if err := json.Unmarshal(raw, &m); err != nil {
		t.Fatal(err)
	}
	if m["build_tag"] != "gate-140" || m["trigger"] != float64(7) {
		t.Fatalf("json header %v", m)
	}
	for _, k := range []string{"regs_eax_ebx_ecx_edx_esi_edi_ebp_esp_eip_eflags", "cr0_cr2_cr3",
		"cs_ss_ds_es_fs_gs", "telem_frame_where_seq_dv_mem_gpu_wait_tsc_lo_crumb_head_refused",
		"nv2a", "crumbs", "stack_valid_words", "wd_last_kick_deadline_period_ms"} {
		if _, ok := m[k]; !ok {
			t.Errorf("json lacks key %q: %s", k, raw)
		}
	}
	if crumbs, ok := m["crumbs"].([]any); !ok || len(crumbs) != 3 {
		t.Fatalf("json crumbs %v", m["crumbs"])
	}
	if stack, ok := m["stack_valid_words"].([]any); !ok || len(stack) != 3 || stack[2] != float64(0xC3F) {
		t.Fatalf("json stack %v", m["stack_valid_words"])
	}
}

func TestDecodeCrashDumpInvalid(t *testing.T) {
	cases := []struct {
		name   string
		mutate func([]byte) []byte
		want   string
	}{
		{"short", func(b []byte) []byte { return b[:100] }, "100 bytes, want at least 1024"},
		{"empty", func(b []byte) []byte { return nil }, "0 bytes, want at least 1024"},
		{"magic", func(b []byte) []byte { b[0] ^= 0xFF; return b }, "bad magic"},
		{"version", func(b []byte) []byte { binary.LittleEndian.PutUint16(b[4:], 2); return b }, "version 2 size 1024"},
		{"size", func(b []byte) []byte { binary.LittleEndian.PutUint16(b[6:], 512); return b }, "version 1 size 512"},
		{"crc", func(b []byte) []byte { b[0x40] ^= 0xFF; return b }, "crc32"},
	}
	for _, c := range cases {
		if _, err := decodeCrashDump(c.mutate(crashRecord())); err == nil || !strings.Contains(err.Error(), c.want) {
			t.Errorf("%s: err %v, want containing %q", c.name, err, c.want)
		}
	}
}

func TestDecodeCrashDumpCrumbCapAndEmpty(t *testing.T) {
	b := crashRecord()
	// Head past the 16-slot ring caps at 16 crumbs.
	binary.LittleEndian.PutUint32(b[0x74+4*6:], 99)
	for i := range 16 {
		binary.LittleEndian.PutUint32(b[0xD0+16*i:], uint32(2000+i))
	}
	fixCrashCRC(b)
	d, err := decodeCrashDump(b)
	if err != nil || len(d.Crumbs) != 16 || d.Crumbs[15].MS != 2015 {
		t.Fatalf("crumb cap: %d crumbs, err %v", len(d.Crumbs), err)
	}
	// No crumbs and no valid stack words decode as empty, not garbage.
	b = crashRecord()
	binary.LittleEndian.PutUint32(b[0x74+4*6:], 0)
	binary.LittleEndian.PutUint32(b[0xC8:], 0)
	binary.LittleEndian.PutUint32(b[0xCC:], 0)
	copy(b[0x24:0x34], "0123456789abcdef") // full-width tag, no NUL padding
	fixCrashCRC(b)
	d, err = decodeCrashDump(b)
	if err != nil || len(d.Crumbs) != 0 || len(d.Stack) != 0 || d.BuildTag != "0123456789abcdef" {
		t.Fatalf("empty crumbs/stack: %+v err %v", d, err)
	}
	if txt := d.text(); strings.Contains(txt, "crumb 0:") || strings.Contains(txt, "stack[0]") {
		t.Fatalf("empty text has crumb/stack lines:\n%s", txt)
	}
}

func TestDecodeCrashDumpEipBytes(t *testing.T) {
	// Partial cross-page capture (4 bytes)
	b := crashRecord()
	copy(b[0x2DC:0x2E0], []byte{0x8b, 0x15, 0xac, 0xc6})
	b[0x2EC] = 4
	fixCrashCRC(b)
	d, err := decodeCrashDump(b)
	if err != nil || len(d.EipBytes) != 4 || d.EipBytes[0] != 0x8b || d.EipBytes[3] != 0xc6 {
		t.Fatalf("partial eip_bytes: %x err %v", d.EipBytes, err)
	}
	if txt := d.text(); !strings.Contains(txt, "eip_bytes[4] 8b 15 ac c6\n") {
		t.Fatalf("missing eip_bytes line:\n%s", txt)
	}
	// Oversized length clamps cleanly to 16 bytes.
	b = crashRecord()
	for i := range 16 {
		b[0x2DC+i] = byte(0xA0 + i)
	}
	b[0x2EC] = 99
	fixCrashCRC(b)
	d, err = decodeCrashDump(b)
	if err != nil || len(d.EipBytes) != 16 || d.EipBytes[15] != 0xAF {
		t.Fatalf("clamped eip_bytes: %x err %v", d.EipBytes, err)
	}
}
