package hosttest

import (
	"bytes"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

// #964 slice 1: the console's one-shot entry probe (src/dev/hit.c) runs here for real. The driver below includes hit.c verbatim with TELEM and
// HOSTTEST defined (HOSTTEST drops only the stub's cli, which user mode cannot execute), copies each test function into an RWX buffer, arms it
// exactly as xbx will arm a dev .xbe (0xE8 rel32 to dv_hit_stub, original 5 bytes in dv_hit), and calls through the probe. The functions cover
// the entry conventions the stub must not disturb: regparm and fastcall arguments in registers, a static loop, a switch, and a naked function
// that reads CF and ecx/edx set by its caller. Skips cleanly when no host compiler can build and link a 32-bit program.

const hitDriver = `
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include <stddef.h>
#include <stdint.h>
#ifdef _WIN32
#include <windows.h>
#else
#include <sys/mman.h>
#endif
typedef uint8_t u8; typedef uint16_t u16; typedef uint32_t u32; typedef int32_t s32;
#define TELEM 1
#define HOSTTEST 1
@HIT@

__attribute__((noinline, used, regparm(3))) static int f_regparm(int a, int b, int c) { return a * 3 + b * 5 - c; }
__attribute__((noinline, used, fastcall)) static int f_fast(int a, int b) { return a * 10 + b; }
__attribute__((noinline, used)) static int f_loop(int n) { int s = 0; for (int i = 1; i <= n; i++) s += i; return s; }
__attribute__((noinline, used)) static int f_branch(int n)
{
    switch (n) {
    case 0: return 100;
    case 1: return 111;
    case 2: return 222;
    case 3: return 333;
    default: return -1;
    }
}
__attribute__((noinline, used)) static int f_uncalled(void) { return 12345; }
/* Reads CF, ecx and edx exactly as the caller left them: the probe must preserve all three. */
__attribute__((noinline, used, naked)) static int f_carry(void)
{
    __asm__ volatile("setc %al\n\tmovzbl %al,%eax\n\taddl %ecx,%eax\n\taddl %edx,%eax\n\tret");
}

typedef __attribute__((regparm(3))) int (*regparm_fn)(int, int, int);
typedef __attribute__((fastcall)) int (*fastcall_fn)(int, int);
typedef int (*int_fn)(int);

static int call_carry(void *fn, int carry)
{
    int r;
    if (carry)
        __asm__ volatile("stc\n\tmovl $20,%%ecx\n\tmovl $22,%%edx\n\tcall *%%ebx" : "=a"(r) : "b"(fn) : "ecx", "edx", "cc", "memory");
    else
        __asm__ volatile("clc\n\tmovl $20,%%ecx\n\tmovl $22,%%edx\n\tcall *%%ebx" : "=a"(r) : "b"(fn) : "ecx", "edx", "cc", "memory");
    return r;
}

enum { N = 6, SLOT = 256 };
static unsigned char *slots;
static unsigned char orig[N][5];
static int fails;

static void expect(const char *name, long got, long want)
{
    if (got == want)
        printf("%s %ld\n", name, got);
    else {
        printf("FAIL %s got %ld want %ld\n", name, got, want);
        fails++;
    }
}

static void arm(int i, const void *fn)
{
    unsigned char *p = slots + i * SLOT;
    int32_t rel;
    memcpy(p, fn, 128);
    memcpy(orig[i], p, 5);
    dv_hit.e[i].va = (u32)(uintptr_t)p;
    memcpy(&dv_hit.e[i].o4, p, 4);
    dv_hit.e[i].o1 = p[4];
    dv_hit.e[i].hit = 0;
    rel = (int32_t)((uintptr_t)dv_hit_stub - ((uintptr_t)p + 5));
    p[0] = 0xE8;
    memcpy(p + 1, &rel, 4);
}

static void check_state(int i, const char *name, int hit, int restored)
{
    unsigned char *p = slots + i * SLOT;
    char buf[64];
    snprintf(buf, sizeof buf, "%s hit", name);
    expect(buf, dv_hit.e[i].hit, hit);
    snprintf(buf, sizeof buf, "%s restored", name);
    expect(buf, memcmp(p, orig[i], 5) == 0, restored);
}

int main(void)
{
    void *fns[N] = { (void *)f_regparm, (void *)f_fast, (void *)f_loop, (void *)f_branch, (void *)f_carry, (void *)f_uncalled };
    const char *names[N] = { "regparm", "fastcall", "loop", "branch", "carry", "uncalled" };
    int i;
#ifdef _WIN32
    slots = VirtualAlloc(NULL, N * SLOT, MEM_COMMIT | MEM_RESERVE, PAGE_EXECUTE_READWRITE);
#else
    slots = mmap(NULL, N * SLOT, PROT_READ | PROT_WRITE | PROT_EXEC, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (slots == MAP_FAILED)
        slots = NULL;
#endif
    if (!slots) {
        puts("FAIL alloc");
        return 1;
    }
    printf("sizes %d %d %d\n", (int)sizeof(struct dv_hit_ent), (int)offsetof(struct dv_hit_ent, hit), (int)sizeof(dv_hit));
    for (i = 0; i < N; i++)
        arm(i, fns[i]);
    dv_hit.n = N;
#ifdef _WIN32
    FlushInstructionCache(GetCurrentProcess(), slots, N * SLOT);
#else
    __builtin___clear_cache((char *)slots, (char *)slots + N * SLOT);
#endif
    for (i = 0; i < N; i++)
        check_state(i, names[i], 0, 0);

    /* First calls go through the probe; each must return the unarmed value. */
    expect("regparm first", ((regparm_fn)(slots + 0 * SLOT))(10, 4, 7), 43);
    expect("fastcall first", ((fastcall_fn)(slots + 1 * SLOT))(4, 5), 45);
    expect("loop first", ((int_fn)(slots + 2 * SLOT))(10), 55);
    expect("branch first", ((int_fn)(slots + 3 * SLOT))(2), 222);
    expect("carry first", call_carry(slots + 4 * SLOT, 1), 43);
    for (i = 0; i < N - 1; i++)
        check_state(i, names[i], 1, 1);
    check_state(N - 1, names[N - 1], 0, 0);

    /* Second calls run the restored original bytes, with no probe in between. */
    expect("regparm second", ((regparm_fn)(slots + 0 * SLOT))(1, 2, 3), 10);
    expect("fastcall second", ((fastcall_fn)(slots + 1 * SLOT))(9, 1), 91);
    expect("loop second", ((int_fn)(slots + 2 * SLOT))(5), 15);
    expect("branch second", ((int_fn)(slots + 3 * SLOT))(7), -1);
    expect("carry second", call_carry(slots + 4 * SLOT, 0), 42);
    for (i = 0; i < N - 1; i++)
        check_state(i, names[i], 1, 1);
    check_state(N - 1, names[N - 1], 0, 0);

    /* An address with no table entry restores and marks nothing. */
    dv_hit_fire(0x1234);
    expect("unknown hits", dv_hit.e[0].hit + dv_hit.e[1].hit + dv_hit.e[2].hit + dv_hit.e[3].hit + dv_hit.e[4].hit + dv_hit.e[5].hit, 5);
    puts(fails ? "FAILURES" : "ok");
    return fails != 0;
}
`

func buildHitDriver(t *testing.T) string {
	t.Helper()
	hit, err := os.ReadFile(filepath.Join("..", "..", "src", "dev", "hit.c"))
	if err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	src := filepath.Join(dir, "hit.c")
	driver := strings.Replace(hitDriver, "@HIT@", strings.ReplaceAll(string(hit), "\r\n", "\n"), 1)
	if err := os.WriteFile(src, []byte(driver), 0o644); err != nil {
		t.Fatal(err)
	}
	probe := filepath.Join(dir, "probe.c")
	if err := os.WriteFile(probe, []byte("#include <stdio.h>\n#include <string.h>\n#include <stdlib.h>\nint main(void) { printf(\"%d\\n\", (int)sizeof(void *)); return 0; }\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "hit")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	flags := []string{"-m32", "-O2", "-Wall", "-Wextra", "-Werror", "-fno-pic", "-fno-pie"}
	var tried strings.Builder
	for _, cc := range hostCCs() {
		env := append(os.Environ(), "PATH="+filepath.Dir(cc)+string(os.PathListSeparator)+os.Getenv("PATH"))
		// Only a compiler that builds and links a 32-bit program is a candidate; with one, a driver
		// failure is a real failure in hit.c, not a missing toolchain to skip over.
		cmd := exec.Command(cc, append(append([]string{}, flags...), "-o", filepath.Join(dir, "probe"), probe)...)
		cmd.Env = env
		if out, err := cmd.CombinedOutput(); err != nil {
			fmt.Fprintf(&tried, "%s: %v\n%s\n", cc, err, out)
			continue
		}
		cmd = exec.Command(cc, append(append([]string{}, flags...), "-o", exe, src)...)
		cmd.Env = env
		if out, err := cmd.CombinedOutput(); err != nil {
			t.Fatalf("%s builds 32-bit programs but not the hit probe driver:\n%s", cc, out)
		}
		return exe
	}
	t.Skipf("no host C compiler can build a 32-bit program (set H7_HOST_CC to one that can):\n%s", tried.String())
	return ""
}

func TestHitProbe(t *testing.T) {
	exe := buildHitDriver(t)
	cmd := exec.Command(exe)
	var out, errb bytes.Buffer
	cmd.Stdout = &out
	cmd.Stderr = &errb
	if err := cmd.Run(); err != nil {
		t.Fatalf("driver: %v\nstdout:\n%s\nstderr:\n%s", err, out.String(), errb.String())
	}
	want := `sizes 12 9 1924
regparm hit 0
regparm restored 0
fastcall hit 0
fastcall restored 0
loop hit 0
loop restored 0
branch hit 0
branch restored 0
carry hit 0
carry restored 0
uncalled hit 0
uncalled restored 0
regparm first 43
fastcall first 45
loop first 55
branch first 222
carry first 43
regparm hit 1
regparm restored 1
fastcall hit 1
fastcall restored 1
loop hit 1
loop restored 1
branch hit 1
branch restored 1
carry hit 1
carry restored 1
uncalled hit 0
uncalled restored 0
regparm second 10
fastcall second 91
loop second 15
branch second -1
carry second 42
regparm hit 1
regparm restored 1
fastcall hit 1
fastcall restored 1
loop hit 1
loop restored 1
branch hit 1
branch restored 1
carry hit 1
carry restored 1
uncalled hit 0
uncalled restored 0
unknown hits 5
ok
`
	if got := strings.ReplaceAll(out.String(), "\r\n", "\n"); got != want {
		t.Errorf("driver output:\n%s\nwant:\n%s", got, want)
	}
}
