package main

import (
	"hash/crc32"
	"strings"
)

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
		r.CellAddr, r.CellRoom = xsp("0x%08x", w[5]), w[6]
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
	Stack    []uint32   `json:"stack_valid_words"`
	Watchdog [3]uint32  `json:"wd_last_kick_deadline_period_ms"`
}

func decodeCrashDump(b []byte) (CrashDump, error) {
	var d CrashDump
	if len(b) < crashSize {
		return d, xef("crash dump: %d bytes, want at least %d", len(b), crashSize)
	}
	b = b[:crashSize]
	w16 := func(o int) uint16 { return uint16(b[o]) | uint16(b[o+1])<<8 }
	if m := le32(b, 0); m != crashMagic {
		return d, xef("crash dump: bad magic 0x%08x, want H7CR (0x%08x)", m, crashMagic)
	}
	if v, sz := w16(4), w16(6); v != crashVersion || sz != crashSize {
		return d, xef("crash dump: version %d size %d, want version %d size %d", v, sz, crashVersion, crashSize)
	}
	if got, want := crc32.ChecksumIEEE(b[0x10:]), le32(b, 8); got != want {
		return d, xef("crash dump: crc32 0x%08x, record says 0x%08x (torn or corrupt record)", got, want)
	}
	d.Flags, d.Trigger, d.Vector, d.ErrCode = le32(b, 0xC), le32(b, 0x10), le32(b, 0x14), le32(b, 0x18)
	d.BootID, d.UptimeMS = le32(b, 0x1C), le32(b, 0x20)
	d.BuildTag = strings.TrimRight(string(b[0x24:0x34]), "\x00")
	for i := range d.Regs {
		d.Regs[i] = le32(b, 0x34+4*i)
	}
	for i := range d.CR {
		d.CR[i] = le32(b, 0x5C+4*i)
	}
	for i := range d.Segs {
		d.Segs[i] = w16(0x68 + 2*i)
	}
	for i := range d.Telem {
		d.Telem[i] = le32(b, 0x74+4*i)
	}
	for i := range d.NV2A {
		d.NV2A[i] = le32(b, 0x94+4*i)
	}
	n := min(int(d.Telem[6]), 16)
	for i := range n {
		o := 0xD0 + 16*i
		d.Crumbs = append(d.Crumbs, Crumb{le32(b, o), w16(o + 4), w16(o + 6), le32(b, o+8), le32(b, o+12)})
	}
	mask := uint64(le32(b, 0xC8)) | uint64(le32(b, 0xCC))<<32
	for i := range 64 {
		if mask>>i&1 != 0 {
			d.Stack = append(d.Stack, le32(b, 0x1D0+4*i))
		}
	}
	for i := range d.Watchdog {
		d.Watchdog[i] = le32(b, 0x2D0+4*i)
	}
	return d, nil
}

func (d CrashDump) text() string {
	var sb strings.Builder
	xfp(&sb, "H7CR crash record: trigger %d vector %d err 0x%x boot %d uptime %d ms tag %q flags 0x%x\n",
		d.Trigger, d.Vector, d.ErrCode, d.BootID, d.UptimeMS, d.BuildTag, d.Flags)
	xfp(&sb, "eax %08x ebx %08x ecx %08x edx %08x esi %08x edi %08x ebp %08x esp %08x eip %08x eflags %08x\n",
		d.Regs[0], d.Regs[1], d.Regs[2], d.Regs[3], d.Regs[4], d.Regs[5], d.Regs[6], d.Regs[7], d.Regs[8], d.Regs[9])
	xfp(&sb, "cr0 %08x cr2 %08x cr3 %08x cs %04x ss %04x ds %04x es %04x fs %04x gs %04x\n",
		d.CR[0], d.CR[1], d.CR[2], d.Segs[0], d.Segs[1], d.Segs[2], d.Segs[3], d.Segs[4], d.Segs[5])
	xfp(&sb, "telem frame=%d where=%d seq=%d dv_mem=%d gpu_wait=%d tsc_lo=%08x crumb_head=%d refused=%d\n",
		d.Telem[0], d.Telem[1], d.Telem[2], d.Telem[3], d.Telem[4], d.Telem[5], d.Telem[6], d.Telem[7])
	xfp(&sb, "nv2a %08x %08x %08x %08x %08x %08x %08x %08x %08x %08x %08x %08x\n",
		d.NV2A[0], d.NV2A[1], d.NV2A[2], d.NV2A[3], d.NV2A[4], d.NV2A[5],
		d.NV2A[6], d.NV2A[7], d.NV2A[8], d.NV2A[9], d.NV2A[10], d.NV2A[11])
	xfp(&sb, "watchdog last_kick=%d deadline=%d period=%d ms\n", d.Watchdog[0], d.Watchdog[1], d.Watchdog[2])
	for i, c := range d.Crumbs {
		xfp(&sb, "crumb %d: %d ms stage %d flags 0x%x arg0 0x%x arg1 0x%x\n", i, c.MS, c.Stage, c.Flags, c.Arg0, c.Arg1)
	}
	for i, w := range d.Stack {
		xfp(&sb, "stack[%d] %08x\n", i, w)
	}
	return sb.String()
}
