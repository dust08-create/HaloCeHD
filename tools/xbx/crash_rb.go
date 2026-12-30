package main

import "hash/crc32"

// crash_rb: pure decode of the #763 recovery block (H7RB) and shell cells (#987 S1). RB is
// 16 B in the kernel's STICKY slack: 'H7RB', fails, cause|stage<<16, healthy (1). rl_stk_in[4]
// is rl_boot's kernel_init copy (previous boot); wrong magic = zero. Constants mirror kern.c.

const (
	rbMagic   = 0x42523748 // 'H7RB' (RL_RBMAGIC)
	rbL5Fails = 3          // RL_L5_MAX_FAILS: fails >= 3 parks the dev flavour in the recovery shell
	rbWords   = 4
)

type RBInfo struct {
	Valid   bool   `json:"valid"` // magic present (else: no history, all zero)
	Fails   uint32 `json:"fails"`
	Cause   uint32 `json:"cause"`
	Stage   uint32 `json:"stage"`
	Healthy bool   `json:"healthy"`
	L5      string `json:"next_boot"` // what a dev boot does with it: normal or shell
}

type CrashReport struct {
	Carrier    string  `json:"carrier"`
	CellAddr   string  `json:"cell_addr,omitempty"`
	CellRoom   uint32  `json:"cell_room,omitempty"`
	Boot       RBInfo  `json:"boot_rb"`
	Live       *RBInfo `json:"live_rb,omitempty"`
	Shell      string  `json:"shell"`
	ShellTicks uint32  `json:"shell_ticks"`
	Settled    bool    `json:"settled"`
	Request    string  `json:"last_request"`
}

func decodeRB(w [rbWords]uint32) RBInfo {
	if w[0] != rbMagic {
		return RBInfo{L5: "normal"}
	}
	r := RBInfo{true, w[1], w[2] & 0xFFFF, w[2] >> 16, w[3] == 1, "normal"}
	if r.Fails >= rbL5Fails {
		r.L5 = "shell"
	}
	return r
}

// crashName: |-table lookup; empty/out-of-range reads as unknown.
func crashName(table string, v uint32) string {
	if n := xsplit(table, "|"); int(v) < len(n) && n[v] != "" {
		return n[v]
	}
	return xsp("unknown (%d)", v)
}

// decodeCrash: words in crashSyms order (rl_stk_in[4] first); live = RB cell now, nil if unread.
func decodeCrash(w xus, live *[rbWords]uint32) CrashReport {
	// Positional: Carrier, CellAddr, CellRoom, Boot, Live, Shell, ShellTicks, Settled, Request.
	r := CrashReport{
		crashName("not read yet|no STICKY section|bad section or no room|cell refused by MmIsAddressValid|ok", w[4]),
		"", 0, decodeRB([rbWords]uint32(w[:rbWords])), nil,
		crashName("normal|armed at boot (waiting for the network)|parked in the recovery shell", w[7]),
		w[8], w[9] != 0,
		crashName("idle|asked|refused||relaunching|snapshot done||RB written|L4 recovering", w[10]),
	}
	if w[5] != 0 {
		r.CellAddr = xsp("0x%08x", w[5])
		r.CellRoom = w[6]
	}
	if live != nil {
		l := decodeRB(*live)
		r.Live = &l
	}
	if w[10] == 2 {
		r.Request += ": " + crashName("|unknown request|trap bytes not saved|profiler hook installed|slow-disk hook installed|no image name|no launch page|no RB carrier|D: link unreadable|image not under the game root|empty or bad name|path too long", w[11])
	}
	return r
}

func (i RBInfo) text() string {
	if !i.Valid {
		return "no history (no H7RB magic)"
	}
	return xsp("fails %d, cause %d, stage %d, healthy %t, next dev boot: %s", i.Fails, i.Cause, i.Stage, i.Healthy, i.L5)
}

func (r CrashReport) text() string {
	var cell, now string
	if r.CellAddr != "" {
		cell = xsp(" (cell %s, %d bytes of slack)", r.CellAddr, r.CellRoom)
	}
	if r.Live != nil {
		now = "now:     " + r.Live.text() + "\n"
	}
	return xsp("recovery block carrier: %s%s\nat boot: %s\n%sshell: %s (%d ticks); settled %t; last rl request: %s\n",
		r.Carrier, cell, r.Boot.text(), now, r.Shell, r.ShellTicks, r.Settled, r.Request)
}

// #987 S4: offline H7CR crash-record reader (layout mirrors src/dev/crash_rec.h;
// telem[6] is the crumb head, so valid crumbs = min(head, 16), oldest first).
const (
	crashMagic   = 0x52433748 // 'H7CR'
	crashVersion = 1
	crashSize    = 1024
)

type Crumb struct {
	MS    uint32 `json:"ms"`
	Stage uint16 `json:"stage"`
	Flags uint16 `json:"flags"`
	Arg0  uint32 `json:"arg0"`
	Arg1  uint32 `json:"arg1"`
}

type CrashDump struct {
	Flags    uint32     `json:"flags"`
	Trigger  uint32     `json:"trigger"`
	Vector   uint32     `json:"vector"`
	ErrCode  uint32     `json:"err_code"`
	BootID   uint32     `json:"boot_id"`
	UptimeMS uint32     `json:"uptime_ms"`
	BuildTag string     `json:"build_tag"`
	Regs     [10]uint32 `json:"regs_eax_ebx_ecx_edx_esi_edi_ebp_esp_eip_eflags"`
	CR       [3]uint32  `json:"cr0_cr2_cr3"`
	Segs     [6]uint16  `json:"cs_ss_ds_es_fs_gs"`
	Telem    [8]uint32  `json:"telem_frame_where_seq_dv_mem_gpu_wait_tsc_lo_crumb_head_refused"`
	NV2A     [12]uint32 `json:"nv2a"`
	Crumbs   []Crumb    `json:"crumbs"`
	Stack    xus        `json:"stack_valid_words"`
	Watchdog [3]uint32  `json:"wd_last_kick_deadline_period_ms"`
	EipBytes []byte     `json:"eip_bytes,omitempty"`
}

var regNames = xsplit("eax|ebx|ecx|edx|esi|edi|ebp|esp|eip|eflags", "|")

func decodeCrashDump(b xbs) (d CrashDump, err error) {
	defer catch(&err)
	if len(b) < crashSize {
		bail("crash dump: %d bytes, want at least %d", len(b), crashSize)
	}
	b = b[:crashSize]
	if m := le32(b, 0); m != crashMagic {
		bail("crash dump: bad magic 0x%08x, want H7CR (0x%08x)", m, crashMagic)
	}
	if v, sz := le16(b, 4), le16(b, 6); v != crashVersion || sz != crashSize {
		bail("crash dump: version %d size %d, want version %d size %d", v, sz, crashVersion, crashSize)
	}
	if got, want := crc32.ChecksumIEEE(b[0x10:]), le32(b, 8); got != want {
		bail("crash dump: crc32 0x%08x, record says 0x%08x (torn or corrupt record)", got, want)
	}
	d.Flags, d.Trigger, d.Vector, d.ErrCode, d.BootID, d.UptimeMS = le32(b, 0xC), le32(b, 0x10), le32(b, 0x14), le32(b, 0x18), le32(b, 0x1C), le32(b, 0x20)
	d.BuildTag = xtrr(string(b[0x24:0x34]), "\x00")
	fill := func(dst xus, o int) {
		for i := range dst {
			dst[i] = le32(b, o+4*i)
		}
	}
	fill(d.Regs[:], 0x34)
	fill(d.CR[:], 0x5C)
	fill(d.Telem[:], 0x74)
	fill(d.NV2A[:], 0x94)
	fill(d.Watchdog[:], 0x2D0)
	for i := range d.Segs {
		d.Segs[i] = le16(b, 0x68+2*i)
	}
	for i := range min(int(d.Telem[6]), 16) {
		o := 0xD0 + 16*i
		d.Crumbs = append(d.Crumbs, Crumb{le32(b, o), le16(b, o+4), le16(b, o+6), le32(b, o+8), le32(b, o+12)})
	}
	mask := uint64(le32(b, 0xC8)) | uint64(le32(b, 0xCC))<<32
	for i := range 64 {
		if mask>>i&1 != 0 {
			d.Stack = append(d.Stack, le32(b, 0x1D0+4*i))
		}
	}
	if n := int(b[0x2EC]); n > 0 {
		if n > 16 {
			n = 16
		}
		d.EipBytes = append([]byte(nil), b[0x2DC:0x2DC+n]...)
	}
	return
}

func (d CrashDump) text() string {
	s := xsp("H7CR crash record: trigger %d vector %d err 0x%x boot %d uptime %d ms tag %q flags 0x%x\n",
		d.Trigger, d.Vector, d.ErrCode, d.BootID, d.UptimeMS, d.BuildTag, d.Flags)
	for i, v := range d.Regs {
		if i > 0 {
			s += " "
		}
		s += xsp("%s %08x", regNames[i], v)
	}
	c := d.CR
	g := d.Segs
	s += xsp("\ncr0 %08x cr2 %08x cr3 %08x cs %04x ss %04x ds %04x es %04x fs %04x gs %04x\n",
		c[0], c[1], c[2], g[0], g[1], g[2], g[3], g[4], g[5])
	t := d.Telem
	s += xsp("telem frame=%d where=%d seq=%d dv_mem=%d gpu_wait=%d tsc_lo=%08x crumb_head=%d refused=%d\n",
		t[0], t[1], t[2], t[3], t[4], t[5], t[6], t[7])
	s += "nv2a"
	for _, v := range d.NV2A {
		s += xsp(" %08x", v)
	}
	w := d.Watchdog
	s += xsp("\nwatchdog last_kick=%d deadline=%d period=%d ms\n", w[0], w[1], w[2])
	if len(d.EipBytes) > 0 {
		s += xsp("eip_bytes[%d]", len(d.EipBytes))
		for _, v := range d.EipBytes {
			s += xsp(" %02x", v)
		}
		s += "\n"
	}
	for i, cr := range d.Crumbs {
		s += xsp("crumb %d: %d ms stage %d flags 0x%x arg0 0x%x arg1 0x%x\n", i, cr.MS, cr.Stage, cr.Flags, cr.Arg0, cr.Arg1)
	}
	for i, v := range d.Stack {
		s += xsp("stack[%d] %08x\n", i, v)
	}
	return s
}
