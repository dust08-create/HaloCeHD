package main

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

// #786 (DISK SPEED, D-arch-271 / D-arch-279). The rules of src/diskmode.h run here as the console's own code: the test compiles that very header with the PC's C
// compiler behind a driver that models the DRIVE (a selected mode, the modes it supports, a sample whose bytes change from a chosen mode up, a read that fails from a
// chosen mode up, a SET FEATURES that is refused or ignored) and feeds the header's functions through its struct ud_io, the same seam the console fills with IDENTIFY,
// SET FEATURES and the raw read. Nothing of the choice, the compare or the fall-back is re-implemented in Go or in the driver: the expected values are the table below.
// The driver gives the sample its bytes and the drive its behaviour; the sample is hashed by ud_hash from the header, the mode is chosen by ud_run / ud_plan_*.

const diskDriver = `
typedef unsigned u32;
typedef unsigned char u8;
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include "diskmode.h"

struct M {
    int mode;                 /* the drive's selected UDMA mode (2..5) */
    int corrupt, readfail;    /* the sample's bytes change / the read fails from this mode up (99 = never) */
    u32 setfail;              /* bit i: SET FEATURES for list index i is refused */
    int lie, zero, basefail, identfail;   /* lie: a set is accepted but the drive stays; zero: the sample is all zero; basefail: no read works at UDMA 2; identfail: IDENTIFY fails */
    u32 sets, reads;
};
static u32 m_ident(void *c) { return !((struct M *)c)->identfail; }
static int m_sel(void *c) { return ((struct M *)c)->mode; }
static u32 m_set(void *c, u32 idx)
{
    struct M *m = c;
    m->sets++;
    if (m->setfail >> idx & 1u) return 0;
    if (!m->lie) m->mode = 2 + (int)idx;
    return 1;
}
static u32 m_read(void *c, u32 *h)
{
    struct M *m = c;
    u32 i, seed = 12345u;
    static u8 buf[4][4096];
    m->reads++;
    if (m->zero) return 0;
    if (m->mode == 2 && m->basefail) return 0;
    if (m->mode >= m->readfail) return 0;
    for (i = 0; i < 4u * 4096u; i++) { seed = seed * 1103515245u + 12345u; buf[i / 4096u][i % 4096u] = (u8)(seed >> 16); }
    if (m->mode >= m->corrupt) buf[2][100] ^= 0x10;
    for (i = 0; i < 4; i++) *h = ud_hash(*h, buf[i], 4096u);
    return 1;
}
static const struct ud_io io = { m_ident, m_sel, m_set, m_read };
`

const diskMain = `
static u32 arg(char **kv, int n, const char *k, u32 d)
{
    int i; size_t l = strlen(k);
    for (i = 0; i < n; i++) if (!strncmp(kv[i], k, l) && kv[i][l] == '=') return (u32)strtoul(kv[i] + l + 1, 0, 0);
    return d;
}
int main(void)
{
    char line[512], *kv[32];
    while (fgets(line, sizeof line, stdin)) {
        int n = 0; char *t; struct M m; u32 w88, w93;
        for (t = strtok(line, " \r\n"); t && n < 32; t = strtok(0, " \r\n")) kv[n++] = t;
        if (!n) continue;
        memset(&m, 0, sizeof m);
        m.mode = (int)arg(kv, n, "mode", 2); m.corrupt = (int)arg(kv, n, "corrupt", 99); m.readfail = (int)arg(kv, n, "readfail", 99);
        m.setfail = arg(kv, n, "setfail", 0); m.lie = (int)arg(kv, n, "lie", 0); m.zero = (int)arg(kv, n, "zero", 0);
        m.basefail = (int)arg(kv, n, "basefail", 0); m.identfail = (int)arg(kv, n, "identfail", 0);
        w88 = arg(kv, n, "w88", 0); w93 = arg(kv, n, "w93", 0);
        if (!strcmp(kv[0], "offer")) printf("%u\n", ud_offer(w88, w93));
        else if (!strcmp(kv[0], "sel")) { int s = ud_selected(w88); printf("%d %u\n", s, ud_index(s)); }
        else if (!strcmp(kv[0], "pick")) printf("%u\n", ud_pick(arg(kv, n, "cur", 0), arg(kv, n, "prev", 255), arg(kv, n, "offer", 1)));
        else if (!strcmp(kv[0], "help")) printf("%u\n", ud_help(arg(kv, n, "v", 0), arg(kv, n, "state", 0)));
        else if (!strcmp(kv[0], "run")) {
            struct ud_res r = ud_run(&io, &m, arg(kv, n, "from", 0), arg(kv, n, "to", 0));
            printf("%u %u %d %u %u\n", r.code, r.why, m.mode, m.sets, m.reads);
        } else if (!strcmp(kv[0], "start") || !strcmp(kv[0], "menu")) {
            struct ud_plan p; u32 offer = ud_offer(w88, w93), ok = !m.identfail, menu = kv[0][0] == 'm';
            if (menu) ud_plan_menu(&p, arg(kv, n, "choice", 0), arg(kv, n, "saved", 0), arg(kv, n, "try", 0), ud_index(m.mode), arg(kv, n, "ours", 1), ok, offer);
            else ud_plan_start(&p, arg(kv, n, "saved", 0), arg(kv, n, "try", 0), arg(kv, n, "ours", 1), ok, offer);
            if (p.apply != UD_NONE) { struct ud_res r = ud_run(&io, &m, ud_index(m.mode), p.apply); ud_settle(&p, r, p.apply, menu); }
            printf("%u %u %u %u %d %u %u\n", p.saved, p.try, p.fell, p.dirty, m.mode, m.sets, m.reads);
        } else puts("bad");
    }
    return 0;
}
`

func buildDiskDriver(t *testing.T) string {
	t.Helper()
	src, err := filepath.Abs(filepath.Join("..", "..", "src"))
	if err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	c := filepath.Join(dir, "drv.c")
	if err := os.WriteFile(c, []byte(diskDriver+diskMain), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "drv")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	var tried strings.Builder
	for _, cc := range hostCCs() {
		cmd := exec.Command(cc, "-Wall", "-Werror", "-O1", "-I", src, "-o", exe, c)
		cmd.Env = append(os.Environ(), "PATH="+filepath.Dir(cc)+string(os.PathListSeparator)+os.Getenv("PATH"))
		out, err := cmd.CombinedOutput()
		if err == nil {
			return exe
		}
		fmt.Fprintf(&tried, "%s: %v\n%s\n", cc, err, out)
	}
	t.Fatalf("no host C compiler built src/diskmode.h with the test driver (set H7_HOST_CC to one that has the C library headers):\n%s", tried.String())
	return ""
}

func runDiskDriver(t *testing.T, exe string, lines []string) []string {
	t.Helper()
	cmd := exec.Command(exe)
	cmd.Stdin = strings.NewReader(strings.Join(lines, "\n") + "\n")
	out, err := cmd.Output()
	if err != nil {
		t.Fatal(err)
	}
	return strings.Split(strings.ReplaceAll(strings.TrimRight(string(out), "\r\n"), "\r", ""), "\n")
}

type diskCase struct{ name, in, want string }

func runDiskCases(t *testing.T, cases []diskCase) {
	exe := buildDiskDriver(t)
	in := make([]string, len(cases))
	for i, c := range cases {
		in[i] = c.in
	}
	got := runDiskDriver(t, exe, in)
	if len(got) != len(cases) {
		t.Fatalf("driver answered %d lines for %d cases:\n%s", len(got), len(cases), strings.Join(got, "\n"))
	}
	for i, c := range cases {
		if got[i] != c.want {
			t.Errorf("%s: %q gave %q, want %q", c.name, c.in, got[i], c.want)
		}
	}
}

// What is offered and what is shown as selected: IDENTIFY word 88 (low byte supported, high byte selected) and word 93 (cable, a hint).
func TestDiskOffer(t *testing.T) {
	runDiskCases(t, []diskCase{
		{"modes 0..5 supported, no cable word (a SATA bridge): all offered", "offer w88=0x203F w93=0", "15"},
		{"80-wire cable: all offered", "offer w88=0x203F w93=0x6000", "15"},
		{"valid cable word with 40-wire: only UDMA 2", "offer w88=0x203F w93=0x4000", "1"},
		{"cable bit 13 clear but the word is not valid (bit 14 clear): a hint that is not there", "offer w88=0x203F w93=0x2000", "15"},
		{"cable bit 13 clear and bit 15 set, bit 14 clear: not valid", "offer w88=0x203F w93=0x8000", "15"},
		{"drive lists up to UDMA 2", "offer w88=0x0407 w93=0", "1"},
		{"drive lists up to UDMA 4", "offer w88=0x101F w93=0", "7"},
		{"a gap: UDMA 3 not listed but 5 is", "offer w88=0x2037 w93=0", "13"},
		{"UDMA 6 is never offered", "offer w88=0x407F w93=0", "15"},
		{"word 88 empty", "offer w88=0 w93=0", "1"},
		{"selected 5", "sel w88=0x203F", "5 3"},
		{"selected 2", "sel w88=0x0407", "2 0"},
		{"selected 3", "sel w88=0x083F", "3 1"},
		{"selected 6 shows as UDMA 5", "sel w88=0x403F", "6 3"},
		{"selected UDMA 0 shows as UDMA 2", "sel w88=0x0103", "0 0"},
		{"nothing selected", "sel w88=0x003F", "-1 0"},
		{"help: the value's own string", "help v=2 state=0", "2"},
		{"help: a state replaces the value (UNAVAIL)", "help v=2 state=1", "4"},
		{"help: FELL_START", "help v=0 state=4", "7"},
	})
}

// The spinner: only what the drive offers, in the direction the player turned.
func TestDiskPick(t *testing.T) {
	runDiskCases(t, []diskCase{
		{"first look, shown mode is offered", "pick cur=3 prev=255 offer=0xF", "3"},
		{"first look, not offered: the next offered above (the console always offers the mode in use)", "pick cur=1 prev=255 offer=0x9", "3"},
		{"turned up onto a gap: the next offered above", "pick cur=1 prev=0 offer=0x9", "3"},
		{"turned down onto a gap: the next offered below", "pick cur=2 prev=3 offer=0x9", "0"},
		{"turned up past the last offered: wraps to the first", "pick cur=3 prev=2 offer=0x5", "0"},
		{"up from the last entry wraps to 0", "pick cur=0 prev=3 offer=0xF", "0"},
		{"down from 0 wraps to the last entry", "pick cur=3 prev=0 offer=0xF", "3"},
		{"down from 0 wraps and walks down to an offered one", "pick cur=3 prev=0 offer=0x3", "1"},
		{"only UDMA 2 offered", "pick cur=2 prev=1 offer=1", "0"},
	})
}

// The test of a raised mode: the same sample at UDMA 2 and at the new mode, compared; an error or a difference goes back to UDMA 2.
// Output: code why mode sets reads (code 0 OK, 1 NOTEST, 2 FELL; why 0 none, 1 set, 2 mode, 3 read, 4 diff).
func TestDiskRun(t *testing.T) {
	runDiskCases(t, []diskCase{
		{"raise 2 -> 5, healthy: kept; one baseline and one test read, one SET FEATURES", "run mode=2 from=0 to=3", "0 0 5 1 2"},
		{"raise 2 -> 3, healthy", "run mode=2 from=0 to=1", "0 0 3 1 2"},
		{"the bytes change at UDMA 5: fell back to UDMA 2 (two SET FEATURES: up, down)", "run mode=2 from=0 to=3 corrupt=5", "2 4 2 2 2"},
		{"the bytes change only at UDMA 5 and UDMA 4 was asked: kept", "run mode=2 from=0 to=2 corrupt=5", "0 0 4 1 2"},
		{"the read fails at UDMA 5: fell back", "run mode=2 from=0 to=3 readfail=5", "2 3 2 2 2"},
		{"the drive refuses the mode: back at UDMA 2 asked too", "run mode=2 from=0 to=3 setfail=8", "2 1 2 2 1"},
		{"the drive says it took the mode and stays: caught by the second IDENTIFY", "run mode=2 from=0 to=3 lie=1", "2 2 2 2 1"},
		{"no sample can be read at UDMA 2: not raised, nothing written", "run mode=2 from=0 to=3 basefail=1", "1 0 2 0 1"},
		{"an all-zero sample proves nothing: not raised", "run mode=2 from=0 to=3 zero=1", "1 0 2 0 1"},
		{"IDENTIFY fails: the mode cannot be confirmed, UDMA 2 is asked back and reported as not confirmed (reported as a failed test)", "run mode=2 from=0 to=3 identfail=1", "2 2 2 2 1"},
		{"lowering refused by the drive: a failure, the mode stays as it was", "run mode=5 from=3 to=0 setfail=1", "2 1 5 1 0"},
		{"the drive will not come back to UDMA 2", "run mode=2 from=0 to=3 setfail=9", "2 1 2 2 1"},
		{"lowering is not tested: one SET FEATURES, no read", "run mode=5 from=3 to=0", "0 0 2 1 0"},
		{"5 -> 4: UDMA 2 first, the baseline there, then the new mode", "run mode=5 from=3 to=2", "0 0 4 2 2"},
		{"5 -> 4 with the baseline unreadable: the drive is left at UDMA 2, said as a failed test", "run mode=5 from=3 to=2 basefail=1", "2 3 2 2 1"},
		{"the same mode: nothing done", "run mode=5 from=3 to=3", "0 0 5 0 0"},
		{"a target past the list: nothing done", "run mode=2 from=0 to=7", "0 0 2 0 0"},
	})
}

// The start and the menu: what is applied, what is saved. Output: saved try fell dirty mode sets reads (fell 0 none, 1 unavailable, 3 failed the test, 4 last start did not finish).
func TestDiskFlow(t *testing.T) {
	const full = "w88=0x203F w93=0"
	runDiskCases(t, []diskCase{
		// the start
		{"start: saved UDMA 5, proven (try 0): applied and tested, no ini write", "start saved=3 try=0 " + full, "3 0 0 0 5 1 2"},
		{"start: saved UDMA 2: nothing touched", "start saved=0 try=0 " + full, "0 0 0 0 2 0 0"},
		{"start: UDMA 5 saved but the last run never loaded a level (try 1): UDMA 2, saved, said", "start saved=3 try=1 " + full, "0 0 4 1 2 0 0"},
		{"start: the test fails: UDMA 2, saved, said", "start saved=3 try=0 corrupt=5 " + full, "0 0 3 1 2 2 2"},
		{"start: another kernel: nothing read as a change, nothing applied, ini kept", "start saved=3 try=0 ours=0 " + full, "3 0 0 0 2 0 0"},
		{"start: another kernel with a stale try: the ini is kept as it is", "start saved=3 try=1 ours=0 " + full, "3 1 0 0 2 0 0"},
		{"start: the drive lists only UDMA 2: ini kept, UDMA 2, said unavailable", "start saved=3 try=0 w88=0x0407 w93=0", "3 0 1 0 2 0 0"},
		{"start: cable says 40-wire: ini kept, UDMA 2", "start saved=3 try=0 w88=0x203F w93=0x4000", "3 0 1 0 2 0 0"},
		{"start: saved UDMA 5 and the cable word is unknown (0): applied", "start saved=3 try=0 w88=0x203F w93=0", "3 0 0 0 5 1 2"},
		{"start: IDENTIFY refused: nothing applied, ini kept", "start saved=3 try=0 identfail=1 " + full, "3 0 0 0 2 0 0"},
		{"start: no sample readable: stays at UDMA 2, ini kept, said unavailable", "start saved=3 try=0 basefail=1 " + full, "3 0 1 0 2 0 1"},
		{"start: a stale try with saved UDMA 2: cleared with one write", "start saved=0 try=1 " + full, "0 0 0 1 2 0 0"},
		// the menu
		{"menu: UDMA 5 chosen, passes: saved, try 1, one ini write", "menu choice=3 saved=0 try=0 " + full, "3 1 0 1 5 1 2"},
		{"menu: UDMA 5 chosen, fails: UDMA 2 saved, said", "menu choice=3 saved=0 try=0 corrupt=5 " + full, "0 0 3 1 2 2 2"},
		{"menu: back to UDMA 2: saved, try 0", "menu choice=0 saved=3 try=0 mode=5 " + full, "0 0 0 1 2 1 0"},
		{"menu: another kernel: the row is locked, a save changes nothing", "menu choice=3 saved=0 try=0 ours=0 " + full, "0 0 0 0 2 0 0"},
		{"menu: a mode the drive does not list is refused", "menu choice=3 saved=0 try=0 w88=0x0407 w93=0", "0 0 0 0 2 0 0"},
		{"menu: the same mode as in use: no work, no test", "menu choice=3 saved=3 try=0 mode=5 " + full, "3 0 0 0 5 0 0"},
		{"menu: no sample readable: not raised, ini not changed", "menu choice=3 saved=0 try=0 basefail=1 " + full, "0 0 1 0 2 0 1"},
		{"menu: 5 -> 4 passes: saved 2, try 1", "menu choice=2 saved=3 try=0 mode=5 " + full, "2 1 0 1 4 2 2"},
	})
}
