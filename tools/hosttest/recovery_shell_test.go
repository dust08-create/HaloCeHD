package hosttest

import (
	"bytes"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

// #763 Slice 3: host tests for L5 boot-loop escalation (rl_l5_decide), STICKY-slack
// address validation (kern_rb_addr_check), and H7RB write/transition invariants
// (kern_rb_write, healthy settle clear, L4 fails++). Compiles src/kern.c verbatim
// with -DTELEM and executes the 32-bit C driver directly.

const recoveryDriver = `
#include <stdio.h>
#include <stdint.h>
#include <string.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef int32_t s32;
typedef int64_t s64;

static void *kx_export(u32 ord) { (void)ord; return 0; }
static u32 kx_has(u32 ord) { (void)ord; return 0u; }
static inline u32 rdtsc32(void) { return 0u; }
static void pf_cal_boot(void) {}
void ud_boot(void) {}

#define TELEM 1
@KERN@

static int g_fails;

static void expect_u32(const char *name, u32 got, u32 want)
{
    if (got != want) {
        printf("FAIL %s got=0x%x want=0x%x\n", name, got, want);
        g_fails++;
    }
}

int main(void)
{
    u32 cell[4];

    /* 1. L5 escalation decisions: fails < 3 -> NORMAL */
    expect_u32("l5_cold_zero",     rl_l5_decide(0u, 0u, 1u, 0u), RL_L5_NORMAL);
    expect_u32("l5_bad_magic",     rl_l5_decide(0x12345678u, 9u, 1u, 0u), RL_L5_NORMAL);
    expect_u32("l5_dev_f0",        rl_l5_decide(RL_RBMAGIC, 0u, 1u, 0u), RL_L5_NORMAL);
    expect_u32("l5_dev_f1",        rl_l5_decide(RL_RBMAGIC, 1u, 1u, 0u), RL_L5_NORMAL);
    expect_u32("l5_dev_f2",        rl_l5_decide(RL_RBMAGIC, 2u, 1u, 0u), RL_L5_NORMAL);
    expect_u32("l5_pt_f2",         rl_l5_decide(RL_RBMAGIC, 2u, 0u, 1u), RL_L5_NORMAL);

    /* 2. L5 escalation decisions: fails >= 3 */
    expect_u32("l5_dev_f3",        rl_l5_decide(RL_RBMAGIC, 3u, 1u, 0u), RL_L5_SHELL);
    expect_u32("l5_dev_f5",        rl_l5_decide(RL_RBMAGIC, 5u, 1u, 0u), RL_L5_SHELL);
    expect_u32("l5_dev_both_f3",   rl_l5_decide(RL_RBMAGIC, 3u, 1u, 1u), RL_L5_SHELL);
    expect_u32("l5_pt_f3",         rl_l5_decide(RL_RBMAGIC, 3u, 0u, 1u), RL_L5_COLD_RST);
    expect_u32("l5_pt_f7",         rl_l5_decide(RL_RBMAGIC, 7u, 0u, 1u), RL_L5_COLD_RST);
    expect_u32("l5_rel_f3",        rl_l5_decide(RL_RBMAGIC, 3u, 0u, 0u), RL_L5_NORMAL);

    /* 3. STICKY-slack address validation invariants */
    expect_u32("rb_ok",            kern_rb_addr_check(0x80048000u, 0x0DC1u, 0x0DE0u, 0xC0000040u), 0x80048DC4u);
    expect_u32("rb_readonly",      kern_rb_addr_check(0x80048000u, 0x0DC1u, 0x0DE0u, 0x40000040u), 0u);
    expect_u32("rb_no_room",       kern_rb_addr_check(0x80048000u, 0x0DD4u, 0x0DE0u, 0x80000000u), 0u);
    expect_u32("rb_vs_gt_raw",     kern_rb_addr_check(0x80048000u, 0x0DF0u, 0x0DE0u, 0x80000000u), 0u);
    expect_u32("rb_vs_zero",       kern_rb_addr_check(0x80048000u, 0u,      0x0DE0u, 0x80000000u), 0u);
    expect_u32("rb_wrap",          kern_rb_addr_check(0xFFFFFFF0u, 0x0010u, 0x0040u, 0x80000000u), 0u);

    /* 4. H7RB write & transition sequence (L4 fails++ -> L5 -> healthy clear) */
    memset(cell, 0, sizeof cell);
    for (u32 step = 1u; step <= 3u; step++) {
        u32 next_fails = (cell[0] == RL_RBMAGIC) ? cell[1] + 1u : 1u;
        kern_rb_write(cell, next_fails, (0x0004u) | (step << 16), 0u);
        expect_u32("rb_magic",   cell[0], RL_RBMAGIC);
        expect_u32("rb_fails",   cell[1], step);
        expect_u32("rb_cause",   cell[2], 0x0004u | (step << 16));
        expect_u32("rb_healthy", cell[3], 0u);
    }
    expect_u32("after_3_dev", rl_l5_decide(cell[0], cell[1], 1u, 0u), RL_L5_SHELL);
    expect_u32("after_3_pt",  rl_l5_decide(cell[0], cell[1], 0u, 1u), RL_L5_COLD_RST);

    /* Healthy settle clears fails -> 0 and sets healthy -> 1 */
    kern_rb_write(cell, 0u, 0u, 1u);
    expect_u32("settled_magic",   cell[0], RL_RBMAGIC);
    expect_u32("settled_fails",   cell[1], 0u);
    expect_u32("settled_healthy", cell[3], 1u);
    expect_u32("settled_dev",     rl_l5_decide(cell[0], cell[1], 1u, 0u), RL_L5_NORMAL);
    expect_u32("settled_pt",      rl_l5_decide(cell[0], cell[1], 0u, 1u), RL_L5_NORMAL);

    if (g_fails) return 1;
    puts("ok");
    return 0;
}
`

func buildRecoveryDriver(t *testing.T) string {
	t.Helper()
	repo := filepath.Join("..", "..")
	kernSrc, err := os.ReadFile(filepath.Join(repo, "src", "kern.c"))
	if err != nil {
		t.Fatalf("read src/kern.c: %v", err)
	}
	dir := t.TempDir()
	cpath := filepath.Join(dir, "recovery_driver.c")
	src := strings.Replace(recoveryDriver, "@KERN@", string(kernSrc), 1)
	if err := os.WriteFile(cpath, []byte(src), 0o644); err != nil {
		t.Fatalf("write driver: %v", err)
	}
	exe := filepath.Join(dir, "recovery_driver")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	cc := os.Getenv("CC")
	if cc == "" {
		cc = "gcc"
	}
	if _, err := exec.LookPath(cc); err != nil {
		t.Skipf("no host C compiler (%s): %v", cc, err)
	}
	cmd := exec.Command(cc, "-m32", "-O2", "-I"+filepath.Join(repo, "src"), cpath, "-o", exe)
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Skipf("32-bit host compile unavailable (%s -m32): %v\n%s", cc, err, out)
	}
	return exe
}

func TestRecoveryShellEscalation(t *testing.T) {
	exe := buildRecoveryDriver(t)
	cmd := exec.Command(exe)
	var out, errb bytes.Buffer
	cmd.Stdout = &out
	cmd.Stderr = &errb
	if err := cmd.Run(); err != nil {
		t.Fatalf("driver: %v\nstdout:\n%s\nstderr:\n%s", err, out.String(), errb.String())
	}
	if got := strings.TrimSpace(strings.ReplaceAll(out.String(), "\r\n", "\n")); got != "ok" {
		t.Errorf("driver output = %q, want %q", got, "ok")
	}
}
