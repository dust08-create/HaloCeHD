package main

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
