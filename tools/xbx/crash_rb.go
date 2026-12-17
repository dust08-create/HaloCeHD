package main

import (
	"fmt"
	"strings"
)

// crash_rb: decode of the #763 recovery block (H7RB) and recovery-shell cells, for #987 S1
// (`xbx crash status`, cmd_crash.go). Pure: the caller peeks the cells by symbol and passes the
// words in. Layout as on main (kern.c, dev/rl.c): the RB is 16 bytes in the kernel's STICKY
// slack, words 'H7RB', fails, cause | stage<<16, healthy (1). rl_stk_in[4] is the copy rl_boot
// read at kernel_init (the previous boot's history); a wrong magic leaves it zero. The constants
// mirror kern.c: change both together.

const (
	rbMagic   = 0x42523748 // 'H7RB' (RL_RBMAGIC)
	rbL5Fails = 3          // RL_L5_MAX_FAILS: fails >= 3 parks the dev flavour in the recovery shell
	rbWords   = 4
)

// RBInfo is one decoded recovery block.
type RBInfo struct {
	Valid   bool   `json:"valid"` // magic present (else: no history, all zero)
	Fails   uint32 `json:"fails"`
	Cause   uint32 `json:"cause"`
	Stage   uint32 `json:"stage"`
	Healthy bool   `json:"healthy"`
	L5      string `json:"next_boot"` // what a dev boot does with it: normal or shell
}

// CrashReport is the decoded summary.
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

// crashName looks v up in a |-separated name table; an empty entry is a value the console
// never writes, and reads as unknown like an out-of-range one.
func crashName(table string, v uint32) string {
	if n := strings.Split(table, "|"); int(v) < len(n) && n[v] != "" {
		return n[v]
	}
	return fmt.Sprintf("unknown (%d)", v)
}

// decodeCrash decodes the peeked words: rl_stk_in[4], then rl_stk_st, rl_stk_adr, rl_stk_room,
// rl_shell_mode, rl_shell_ticks, kern_rb_settled, rl_st, rl_err (crashSyms order). live is the
// RB cell now (peeked at rl_stk_adr), nil if not read.
func decodeCrash(w []uint32, live *[rbWords]uint32) CrashReport {
	// Positional: Carrier, CellAddr, CellRoom, Boot, Live, Shell, ShellTicks, Settled, Request.
	r := CrashReport{
		crashName("not read yet|no STICKY section|bad section or no room|cell refused by MmIsAddressValid|ok", w[4]),
		"", 0, decodeRB([rbWords]uint32(w[:rbWords])), nil,
		crashName("normal|armed at boot (waiting for the network)|parked in the recovery shell", w[7]),
		w[8], w[9] != 0,
		crashName("idle|asked|refused||relaunching|snapshot done||RB written|L4 recovering", w[10]),
	}
	if w[5] != 0 {
		r.CellAddr, r.CellRoom = fmt.Sprintf("0x%08x", w[5]), w[6]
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
	return fmt.Sprintf("fails %d, cause %d, stage %d, healthy %t, next dev boot: %s", i.Fails, i.Cause, i.Stage, i.Healthy, i.L5)
}

func (r CrashReport) text() string {
	cell, now := "", ""
	if r.CellAddr != "" {
		cell = fmt.Sprintf(" (cell %s, %d bytes of slack)", r.CellAddr, r.CellRoom)
	}
	if r.Live != nil {
		now = "now:     " + r.Live.text() + "\n"
	}
	return fmt.Sprintf("recovery block carrier: %s%s\nat boot: %s\n%sshell: %s (%d ticks); settled %t; last rl request: %s\n",
		r.Carrier, cell, r.Boot.text(), now, r.Shell, r.ShellTicks, r.Settled, r.Request)
}
