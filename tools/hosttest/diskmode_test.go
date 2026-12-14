package hosttest

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

// #786 (DISK SPEED, D-arch-271 / D-arch-279 / D-arch-282). The rules of src/diskmode.h run here as the console's own code: the test compiles that very header with the PC's
// C compiler behind a driver that models the DRIVE (a selected mode, the modes it supports, a sample whose bytes change from a chosen mode up, a read that fails from a
// chosen mode up, an error count that rises from a chosen mode up, a SET FEATURES that is refused or ignored) and feeds the header's functions through its struct ud_io,
// the same seam the console fills with IDENTIFY, SET FEATURES with the IDENTIFY after it, the raw read and the kernel's counter. Nothing of the choice, the compare or the fall-back is re-implemented
// in Go or in the driver: the expected values are the tables below. The driver gives the sample its bytes and the drive its behaviour; the sample is hashed by ud_hash from
// the header, the mode is chosen by ud_run / ud_plan.

const diskDriver = `
typedef unsigned u32;
typedef unsigned char u8;
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include "diskmode.h"

struct M {
    int mode;                 /* the drive's selected UDMA mode (0..6) */
    int corrupt, readfail, errmode;    /* the sample's bytes change / the read fails / the kernel's error count rises from this mode up (99 = never) */
    int flaky;                /* how many reads come back changed (the disk was written between the passes) */
    u32 setfail;              /* bit i: SET FEATURES for list index i is refused */
    int data;                 /* how many of the first places hold data (the rest are all zero) */
    int lie, zero, basefail, identfail;   /* lie: a set is accepted but the drive stays; zero: too few places hold data; basefail: no read works at UDMA 2; identfail: IDENTIFY fails */
    u32 sets, reads, places, errcnt;
};
static struct M *cm;     /* the drive of the case that runs */
static int m_set(u32 idx)
{
    struct M *m = cm;
    m->sets++;
    if (m->setfail >> idx & 1u) return -1;
    if (!m->lie) m->mode = 2 + (int)idx;
    return m->identfail ? -1 : m->mode;     /* the IDENTIFY that follows the command */
}
static u32 m_errs(void) { return cm->errcnt; }
static u32 m_read(u32 *h, u32 np)
{
    struct M *m = cm;
    u32 i, seed = 12345u, nz = 0, good = (u32)(m->zero ? 0 : m->data);
    static u8 buf[4][4096];
    m->reads++; m->places += np;
    if (m->mode == 2 && m->basefail) return 0;
    if (m->mode >= m->readfail) return 0;
    for (i = 0; i < 4u * 4096u; i++) { seed = seed * 1103515245u + 12345u; buf[i / 4096u][i % 4096u] = (u8)(seed >> 16); }
    if (m->mode >= m->corrupt && m->flaky > 0) { buf[2][100] ^= 0x10; m->flaky--; }
    if (m->mode >= m->errmode) m->errcnt++;
    for (i = 0; i < 4; i++) *h = ud_hash(*h, buf[i], 4096u, &nz);
    if (good > np) good = np;
    return good >= ud_need(np);        /* the console's own rule (ud_read): enough places with data */
}
static const struct ud_io io = { m_set, m_read, m_errs };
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
        int n = 0; char *t; struct M m; u32 w88, w93, top, ctr;
        for (t = strtok(line, " \r\n"); t && n < 32; t = strtok(0, " \r\n")) kv[n++] = t;
        if (!n) continue;
        memset(&m, 0, sizeof m); cm = &m;
        m.mode = (int)arg(kv, n, "mode", 2); m.corrupt = (int)arg(kv, n, "corrupt", 99); m.readfail = (int)arg(kv, n, "readfail", 99);
        m.errmode = (int)arg(kv, n, "errmode", 99); m.flaky = (int)arg(kv, n, "flaky", 99);
        m.setfail = arg(kv, n, "setfail", 0); m.lie = (int)arg(kv, n, "lie", 0); m.zero = (int)arg(kv, n, "zero", 0);
        m.data = (int)arg(kv, n, "data", 8); m.basefail = (int)arg(kv, n, "basefail", 0); m.identfail = (int)arg(kv, n, "identfail", 0);
        w88 = arg(kv, n, "w88", 0); w93 = arg(kv, n, "w93", 0); top = arg(kv, n, "top", 4); ctr = arg(kv, n, "ctr", 1);
        if (!strcmp(kv[0], "offer")) printf("%u\n", ud_offer(w88, w93, top, ctr));
        else if (!strcmp(kv[0], "sel")) { int s = ud_selected(w88); printf("%d %u\n", s, ud_index(s)); }
        else if (!strcmp(kv[0], "pick")) printf("%u\n", ud_pick(arg(kv, n, "cur", 0), arg(kv, n, "prev", 255), arg(kv, n, "offer", 1)));
        else if (!strcmp(kv[0], "help")) printf("%u\n", ud_help(arg(kv, n, "v", 0), arg(kv, n, "state", 0)));
        else if (!strcmp(kv[0], "place")) printf("%u\n", ud_place(arg(kv, n, "k", 0)));
        else if (!strcmp(kv[0], "blk")) printf("%u\n", ud_blk_ok(arg(kv, n, "magic", 0), arg(kv, n, "size", 0)));
        else if (!strcmp(kv[0], "cnt")) {
            u8 b[0x164]; memset(b, 0, sizeof b);
            b[0x34] = (u8)arg(kv, n, "r0", 0); b[0x35] = (u8)arg(kv, n, "r1", 0); b[0x37] = (u8)arg(kv, n, "r3", 0); b[0x163] = (u8)arg(kv, n, "icrc", 0);
            printf("%u\n", ud_cnt(b));
        }
        else if (!strcmp(kv[0], "part")) printf("%u\n", ud_part(kv[1], (u32)strlen(kv[1])));
        else if (!strcmp(kv[0], "need")) printf("%u\n", ud_need(arg(kv, n, "np", 0)));
        else if (!strcmp(kv[0], "run")) {
            u32 r = ud_run(&io, arg(kv, n, "from", 0), arg(kv, n, "to", 0), arg(kv, n, "quick", 0));
            printf("%u %d %u %u %u\n", r, m.mode, m.sets, m.reads, m.places);
        } else if (!strcmp(kv[0], "start") || !strcmp(kv[0], "menu")) {
            struct ud_plan p; u32 offer = ud_offer(w88, w93, top, ctr), ok = !m.identfail, menu = kv[0][0] == 'm';
            ud_plan(&p, menu, arg(kv, n, "choice", 0), arg(kv, n, "saved", 0), arg(kv, n, "try", 0), ud_index(m.mode), arg(kv, n, "ours", 1), ok, offer);
            if (p.apply != UD_NONE) { u32 r = ud_run(&io, ud_index(m.mode), p.apply, !menu); ud_settle(&p, r, p.apply, menu); }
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
	t.Parallel()
	runDiskCases(t, []diskCase{
		{"modes 0..5 supported, no cable word (a SATA bridge): all offered", "offer w88=0x203F w93=0", "15"},
		{"80-wire cable: all offered", "offer w88=0x203F w93=0x6000", "15"},
		{"valid cable word with 40-wire: only UDMA 2", "offer w88=0x203F w93=0x4000", "1"},
		{"cable bit 13 clear but the word is not valid (bit 14 clear): a hint that is not there", "offer w88=0x203F w93=0x2000", "15"},
		{"cable bit 13 clear and bit 15 set, bit 14 clear: not valid", "offer w88=0x203F w93=0x8000", "15"},
		{"drive lists up to UDMA 2", "offer w88=0x0407 w93=0", "1"},
		{"drive lists up to UDMA 4", "offer w88=0x101F w93=0", "7"},
		{"a gap: UDMA 3 not listed but 5 is", "offer w88=0x2037 w93=0", "13"},
		{"UDMA 6 is not offered in a build whose top is UDMA 5", "offer w88=0x407F w93=0", "15"},
		{"UDMA 6 is offered when top is 5 (every flavour) when the drive lists it", "offer w88=0x407F w93=0 top=5", "31"},
		{"a dev build, a drive that stops at UDMA 5", "offer w88=0x203F w93=0 top=5", "15"},
		{"word 88 empty", "offer w88=0 w93=0", "1"},
		{"selected 5 is list index 3", "sel w88=0x203F", "5 3"},
		{"selected 2", "sel w88=0x0407", "2 0"},
		{"selected 3", "sel w88=0x083F", "3 1"},
		{"selected 6 is list index 4", "sel w88=0x403F", "6 4"},
		{"selected UDMA 1 shows as UDMA 1 (list index 5)", "sel w88=0x0203", "1 5"},
		{"selected UDMA 0 shows as UDMA 0 (list index 6)", "sel w88=0x0103", "0 6"},
		{"nothing selected", "sel w88=0x003F", "-1 0"},
		{"help: the value's own string", "help v=2 state=0", "2"},
		{"help: a state replaces the value (UNAVAIL)", "help v=2 state=1", "7"},
		{"help: LOCK", "help v=0 state=2", "8"},
		{"help: FELL", "help v=0 state=3", "9"},
	})
}

// The sample: where it is read and how much of it must hold data.
func TestDiskSample(t *testing.T) {
	t.Parallel()
	runDiskCases(t, []diskCase{
		{"first place: 16 MB, past the FAT", "place k=0", "16777216"},
		{"places are 64 MB apart", "place k=1", "83886080"},
		{"last place of eight: under 470 MB, so inside a 750 MB partition", "place k=7", "486539264"},
		{"one place (the quick liveness read): no data needed", "need np=1", "0"},
		{"eight places: one with data is enough, the counters see a link error on any data", "need np=8", "1"},
		{"no place: nothing proven", "need np=0", "0"},
		{"counter block: magic and size right", "blk magic=0x31423748 size=0x164", "1"},
		{"counter block: a bigger block is fine", "blk magic=0x31423748 size=0x200", "1"},
		{"counter block: wrong magic", "blk magic=0x31423749 size=0x164", "0"},
		{"counter block: too small", "blk magic=0x31423748 size=0x163", "0"},
		{"counters: retries and ICRC both count", "cnt r0=3 r1=1 icrc=2", "261"},
		{"counters: the high byte of the retries counts", "cnt r3=1", "16777216"},
		{"game partition 1", `part \Device\Harddisk0\Partition1\Halo\default.xbe`, "1"},
		{"game partition 2, two digits case-insensitive", `part \device\harddisk0\partition12\Halo`, "12"},
		{"partition at the end of the path", `part \Device\Harddisk0\Partition3`, "3"},
		{"a third digit is no partition", `part \Device\Harddisk0\Partition123\x`, "0"},
		{"no partition in the path (a disc)", `part \Device\CdRom0\default.xbe`, "0"},
		{"no digit", `part \Device\Harddisk0\Partition\x`, "0"},
	})
}

// The three situations of the counters and the sample (#786): the counter rises, there is no counter export, the disk is nearly empty. Output as TestDiskFlow / TestDiskRun.
func TestDiskCounters(t *testing.T) {
	t.Parallel()
	const full = "w88=0x203F w93=0"
	runDiskCases(t, []diskCase{
		{"the counter rises during the raised pass: fell back to UDMA 2", "run mode=2 from=0 to=3 errmode=5", "2 2 2 2 16"},
		{"menu: the counter rises: UDMA 2 saved, said", "menu choice=3 saved=0 try=0 errmode=5 " + full, "0 0 3 1 2 2 2"},
		{"no counter export (or a wrong block): nothing faster is offered", "offer w88=0x203F w93=0 ctr=0", "1"},
		{"menu: no counter export: the faster mode is refused", "menu choice=3 saved=0 try=0 ctr=0 " + full, "0 0 0 0 2 0 0"},
		{"start: no counter export: ini kept, UDMA 2, said unavailable", "start saved=3 try=0 ctr=0 " + full, "3 0 1 0 2 0 0"},
		{"start: no counter export and the drive still raised: lowered", "start saved=3 try=0 ctr=0 mode=5 " + full, "3 0 1 0 2 1 0"},
		{"nearly empty disk: one place of eight holds data: enough", "run mode=2 from=0 to=3 data=1", "0 5 1 2 16"},
		{"empty disk: no place holds data: not raised", "run mode=2 from=0 to=3 data=0", "1 2 0 1 8"},
		{"menu: empty disk: not raised, said unavailable", "menu choice=3 saved=0 try=0 data=0 " + full, "0 0 1 0 2 0 1"},
		{"start: place 0 empty, quick, passes: the mode is applied, no ini write", "start saved=3 try=0 data=0 " + full, "3 0 0 0 5 1 1"},
	})
}

// The spinner: only what the drive offers, in the direction the player turned (the list has 7 entries and wraps).
func TestDiskPick(t *testing.T) {
	t.Parallel()
	runDiskCases(t, []diskCase{
		{"first look, shown mode is offered", "pick cur=3 prev=255 offer=0xF", "3"},
		{"first look, not offered: the next offered above (the console always offers the mode in use)", "pick cur=1 prev=255 offer=0x9", "3"},
		{"turned up onto a gap: the next offered above", "pick cur=1 prev=0 offer=0x9", "3"},
		{"turned down onto a gap: the next offered below", "pick cur=2 prev=3 offer=0x9", "0"},
		{"turned up past the last offered: wraps to the first", "pick cur=3 prev=2 offer=0x5", "0"},
		{"up from the last entry wraps to 0", "pick cur=0 prev=6 offer=0x7F", "0"},
		{"down from 0 wraps to the last entry", "pick cur=6 prev=0 offer=0x7F", "6"},
		{"down from 0 wraps and walks down to an offered one", "pick cur=6 prev=0 offer=0x03", "1"},
		{"only UDMA 2 offered", "pick cur=2 prev=1 offer=1", "0"},
		{"the drive is at UDMA 1 (index 5) and the row stays on it, UDMA 2 and 3 offered", "pick cur=5 prev=255 offer=0x23", "5"},
		{"up from UDMA 1 wraps to UDMA 2", "pick cur=6 prev=5 offer=0x23", "0"},
	})
}

// The test of a raised mode: the same sample at UDMA 2 and at the new mode, compared (a difference once more), the kernel's error count watched; an error or a difference
// goes back to UDMA 2. Output: code mode sets reads places (code 0 OK, 1 NOTEST, 2 FELL).
func TestDiskRun(t *testing.T) {
	t.Parallel()
	runDiskCases(t, []diskCase{
		{"raise 2 -> 5, healthy: kept; one baseline and one test read of 8 places, one SET FEATURES", "run mode=2 from=0 to=3", "0 5 1 2 16"},
		{"raise 2 -> 3, healthy", "run mode=2 from=0 to=1", "0 3 1 2 16"},
		{"raise 2 -> 6, healthy", "run mode=2 from=0 to=4", "0 6 1 2 16"},
		{"the bytes change at UDMA 5 every time: the pair is repeated once, then UDMA 2 (up, down, up, down)", "run mode=2 from=0 to=3 corrupt=5", "2 2 4 4 32"},
		{"the bytes change once (the disk was written between the passes): the repeat passes", "run mode=2 from=0 to=3 corrupt=5 flaky=1", "0 5 3 4 32"},
		{"the bytes change only at UDMA 5 and UDMA 4 was asked: kept", "run mode=2 from=0 to=2 corrupt=5", "0 4 1 2 16"},
		{"the read fails at UDMA 5: fell back, no repeat", "run mode=2 from=0 to=3 readfail=5", "2 2 2 2 16"},
		{"the kernel's error count rises during the UDMA 5 pass: fell back, no repeat", "run mode=2 from=0 to=3 errmode=5", "2 2 2 2 16"},
		{"the error count rises only from UDMA 5 and UDMA 3 was asked: kept", "run mode=2 from=0 to=1 errmode=5", "0 3 1 2 16"},
		{"the drive refuses the mode: back at UDMA 2 asked too", "run mode=2 from=0 to=3 setfail=8", "2 2 2 1 8"},
		{"the drive says it took the mode and stays: caught by the IDENTIFY that follows the command", "run mode=2 from=0 to=3 lie=1", "2 2 2 1 8"},
		{"no sample can be read at UDMA 2: not raised, nothing written", "run mode=2 from=0 to=3 basefail=1", "1 2 0 1 8"},
		{"a sample with too little data proves nothing: not raised", "run mode=2 from=0 to=3 zero=1", "1 2 0 1 8"},
		{"IDENTIFY fails: the mode cannot be confirmed, UDMA 2 is asked back and reported as not confirmed", "run mode=2 from=0 to=3 identfail=1", "2 2 2 1 8"},
		{"lowering refused by the drive: a failure, the mode stays as it was", "run mode=5 from=3 to=0 setfail=1", "2 5 1 0 0"},
		{"the drive will not come back to UDMA 2", "run mode=2 from=0 to=3 setfail=9", "2 2 2 1 8"},
		{"lowering is not tested: one SET FEATURES, no read", "run mode=5 from=3 to=0", "0 2 1 0 0"},
		{"5 -> 4: UDMA 2 first, the baseline there, then the new mode", "run mode=5 from=3 to=2", "0 4 2 2 16"},
		{"5 -> 4 with the baseline unreadable: the drive is left at UDMA 2, said as a failed test", "run mode=5 from=3 to=2 basefail=1", "2 2 2 1 8"},
		{"the same mode: nothing done", "run mode=5 from=3 to=3", "0 5 0 0 0"},
		{"a target past the list: nothing done", "run mode=2 from=0 to=5", "0 2 0 0 0"},
		{"a proven mode at start (quick): no baseline, one place read at the new mode", "run mode=2 from=0 to=3 quick=1", "0 5 1 1 1"},
		{"quick does not compare: bytes that differ are not looked at", "run mode=2 from=0 to=3 quick=1 corrupt=5", "0 5 1 1 1"},
		{"quick: the read fails at the new mode: fell back", "run mode=2 from=0 to=3 quick=1 readfail=5", "2 2 2 1 1"},
		{"quick: the kernel's error count rises: fell back", "run mode=2 from=0 to=3 quick=1 errmode=5", "2 2 2 1 1"},
		{"quick: place 0 empty, quick, passes (liveness, IDENTIFY and the counters decide)", "run mode=2 from=0 to=3 quick=1 zero=1", "0 5 1 1 1"},
		{"quick: the drive refuses the mode", "run mode=2 from=0 to=3 quick=1 setfail=8", "2 2 2 0 0"},
	})
}

// The start and the menu: what is applied, what is saved. Output: saved try fell dirty mode sets reads (fell 0 none, 1 unavailable, 3 could not keep it).
func TestDiskFlow(t *testing.T) {
	t.Parallel()
	const full = "w88=0x203F w93=0"
	runDiskCases(t, []diskCase{
		// the start (a proven mode: quick)
		{"start: saved UDMA 5, proven (try 0): applied with one liveness read, no ini write", "start saved=3 try=0 " + full, "3 0 0 0 5 1 1"},
		{"start: saved UDMA 2, the drive at UDMA 2: nothing touched", "start saved=0 try=0 " + full, "0 0 0 0 2 0 0"},
		{"start: saved UDMA 2 and the drive still raised (a restart that kept it): lowered, confirmed", "start saved=0 try=0 mode=5 " + full, "0 0 0 0 2 1 0"},
		{"start: UDMA 5 saved but the last run never loaded a level (try 1): UDMA 2, saved, said", "start saved=3 try=1 " + full, "0 0 3 1 2 0 0"},
		{"start: the same with the drive still at UDMA 5: lowered to UDMA 2", "start saved=3 try=1 mode=5 " + full, "0 0 3 1 2 1 0"},
		{"start: the liveness read fails: UDMA 2, saved, said", "start saved=3 try=0 readfail=5 " + full, "0 0 3 1 2 2 1"},
		{"start: the kernel's error count rises during the liveness read: UDMA 2, saved, said", "start saved=3 try=0 errmode=5 " + full, "0 0 3 1 2 2 1"},
		{"start: another kernel: nothing read as a change, nothing applied, ini kept", "start saved=3 try=0 ours=0 mode=5 " + full, "3 0 0 0 5 0 0"},
		{"start: another kernel with a stale try: the ini is kept as it is", "start saved=3 try=1 ours=0 " + full, "3 1 0 0 2 0 0"},
		{"start: the drive lists only UDMA 2: ini kept, UDMA 2, said unavailable", "start saved=3 try=0 w88=0x0407 w93=0", "3 0 1 0 2 0 0"},
		{"start: a saved mode this drive does not list and the drive raised: lowered, ini kept", "start saved=3 try=0 mode=5 w88=0x0407 w93=0", "3 0 1 0 2 1 0"},
		{"start: cable says 40-wire: ini kept, UDMA 2", "start saved=3 try=0 w88=0x203F w93=0x4000", "3 0 1 0 2 0 0"},
		{"start: saved UDMA 5 and the cable word is unknown (0): applied", "start saved=3 try=0 w88=0x203F w93=0", "3 0 0 0 5 1 1"},
		{"start: IDENTIFY refused: nothing applied, ini kept", "start saved=3 try=0 identfail=1 " + full, "3 0 0 0 2 0 0"},
		{"start: a proven mode needs no baseline: applied even where the baseline would not read", "start saved=3 try=0 basefail=1 " + full, "3 0 0 0 5 1 1"},
		{"start: a stale try with saved UDMA 2: cleared with one write", "start saved=0 try=1 " + full, "0 0 0 1 2 0 0"},
		{"start: UDMA 6 saved, a build that does not offer it: ini kept, UDMA 2", "start saved=4 try=0 w88=0x407F w93=0", "4 0 1 0 2 0 0"},
		{"start: UDMA 6 saved, a dev build and a drive that lists it: applied", "start saved=4 try=0 w88=0x407F w93=0 top=5", "4 0 0 0 6 1 1"},
		{"start: a saved value that is no settable mode (UDMA 1 or 0 of the list, or past it) is unavailable: UDMA 2", "start saved=9 try=0 " + full, "9 0 1 0 2 0 0"},
		// the menu
		{"menu: UDMA 5 chosen, passes: saved, try 1, one ini write", "menu choice=3 saved=0 try=0 " + full, "3 1 0 1 5 1 2"},
		{"menu: UDMA 5 chosen, fails twice: UDMA 2 saved, said", "menu choice=3 saved=0 try=0 corrupt=5 " + full, "0 0 3 1 2 4 4"},
		{"menu: back to UDMA 2: saved, try 0", "menu choice=0 saved=3 try=0 mode=5 " + full, "0 0 0 1 2 1 0"},
		{"menu: back to UDMA 2 and the drive does not confirm: said, the drive stays", "menu choice=0 saved=3 try=0 mode=5 setfail=1 " + full, "0 0 3 1 5 1 0"},
		{"menu: another kernel: the row is locked, a save changes nothing", "menu choice=3 saved=0 try=0 ours=0 " + full, "0 0 0 0 2 0 0"},
		{"menu: a mode the drive does not list is refused", "menu choice=3 saved=0 try=0 w88=0x0407 w93=0", "0 0 0 0 2 0 0"},
		{"menu: the same mode as in use: no work, no test", "menu choice=3 saved=3 try=0 mode=5 " + full, "3 0 0 0 5 0 0"},
		{"menu: no sample readable: not raised, ini not changed", "menu choice=3 saved=0 try=0 basefail=1 " + full, "0 0 1 0 2 0 1"},
		{"menu: 5 -> 4 passes: saved 2, try 1", "menu choice=2 saved=3 try=0 mode=5 " + full, "2 1 0 1 4 2 2"},
		{"menu: from a drive at UDMA 1 up to UDMA 3: UDMA 2 first, then the test", "menu choice=1 saved=0 try=0 mode=1 " + full, "1 1 0 1 3 2 2"},
		{"menu: UDMA 6 in a build that does not offer it is refused", "menu choice=4 saved=0 try=0 w88=0x407F w93=0", "0 0 0 0 2 0 0"},
		{"menu: UDMA 6 in a dev build: tested like the others", "menu choice=4 saved=0 try=0 w88=0x407F w93=0 top=5", "4 1 0 1 6 1 2"},
	})
}
