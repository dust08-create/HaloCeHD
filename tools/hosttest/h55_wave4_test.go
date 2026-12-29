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

// Issue #55 Wave 4 production hosttests:
// 1. Verify retired src/asm/60_debug_tools.asm and src/asm/61_stats.asm are deleted and absent
//    from src/halo720.asm and docs/modules/modules.json.
// 2. Compile and execute the real C code in src/pf_ov.c (ov_wrap_next_line),
//    src/ini_cfg.c (ini_format_buf / ini_parse_buf), and src/shot_cap.c
//    (pad_held_mask_from / shot_combo_resolve / shot_cap_build_text).

func TestH55Wave4RetiredAsmAbsent(t *testing.T) {
	root, err := filepath.Abs(filepath.Join("..", ".."))
	if err != nil {
		t.Fatal(err)
	}
	for _, rel := range []string{
		filepath.Join("src", "asm", "60_debug_tools.asm"),
		filepath.Join("src", "asm", "61_stats.asm"),
	} {
		p := filepath.Join(root, rel)
		if _, err := os.Stat(p); err == nil {
			t.Fatalf("retired ASM file still exists: %s", rel)
		} else if !os.IsNotExist(err) {
			t.Fatalf("stat %s: %v", rel, err)
		}
	}

	haloAsm, err := os.ReadFile(filepath.Join(root, "src", "halo720.asm"))
	if err != nil {
		t.Fatal(err)
	}
	for _, bad := range []string{"60_debug_tools.asm", "61_stats.asm"} {
		if strings.Contains(string(haloAsm), bad) {
			t.Fatalf("src/halo720.asm still references retired %s", bad)
		}
	}

	modJSON, err := os.ReadFile(filepath.Join(root, "docs", "modules", "modules.json"))
	if err != nil {
		t.Fatal(err)
	}
	for _, bad := range []string{"60_debug_tools.asm", "61_stats.asm"} {
		if strings.Contains(string(modJSON), bad) {
			t.Fatalf("docs/modules/modules.json still references retired %s", bad)
		}
	}
	for _, want := range []string{"src/ini_cfg.c", "src/shot_cap.c"} {
		if !strings.Contains(string(modJSON), want) {
			t.Fatalf("docs/modules/modules.json missing migrated file %s", want)
		}
	}
}

const h55Wave4Driver = `
#include <stdio.h>
#include <string.h>
#include <stdlib.h>

#define H7_PF_OV_HOSTTEST 1
#define H7_INI_HOSTTEST 1
#define H7_SHOT_CAP_HOSTTEST 1

#include "pf_ov.c"
#include "ini_cfg.c"
#include "shot_cap.c"

static int g_fail = 0;

#define CHECK(cond, msg, ...) do { \
    if (!(cond)) { \
        fprintf(stderr, "FAIL: " msg "\n", ##__VA_ARGS__); \
        g_fail++; \
    } \
} while (0)

static void w16_to_ascii(const u16 *w, char *out, size_t cap)
{
    size_t i = 0;
    while (w[i] && i + 1 < cap) {
        out[i] = (char)(w[i] & 0x7Fu);
        i++;
    }
    out[i] = 0;
}

static void test_ov_wrap(void)
{
    /* Multi-line NUL-separated buffer terminated by empty string (double NUL). */
    const char buf[] =
        "FPS 60.0  1280x720  GEAA  VSYNC ON  OUT 1280x720\0"
        "CPU 12.4 = TICK 2.1 (AI 0.4 OBJ 0.5) FX 1.0 GEAA 2.3 CULL 1.8 IP 0.9 GOV 0.2 REST 4.1 | WAIT GPU 1.2 IDLE 2.9\0"
        "UNBROKENLONGTOKENWITHOUTANYSPACESFORFORCEBREAKTEST1234567890ABCDEFGHIJKLMNOPQRSTUVWXYZ\0";
    const char *cur;
    u32 cont, n;
    u16 wline[256];
    char line[256];

    /* 16:9 width (x1 = 1272 -> lim = 1256): all 3 lines fit without wrapping. */
    cur = buf; cont = 0u; n = 0u;
    while (ov_wrap_next_line(&cur, &cont, 1272u, wline, 256u)) {
        w16_to_ascii(wline, line, sizeof line);
        if (n == 0u) CHECK(strcmp(line, "FPS 60.0  1280x720  GEAA  VSYNC ON  OUT 1280x720") == 0, "16:9 L0 mismatch: %s", line);
        if (n == 1u) CHECK(strncmp(line, "CPU 12.4 = TICK 2.1", 19) == 0, "16:9 L1 mismatch: %s", line);
        if (n == 2u) CHECK(strncmp(line, "UNBROKENLONGTOKEN", 17) == 0, "16:9 L2 mismatch: %s", line);
        n++;
    }
    CHECK(n == 3u, "16:9 expected 3 visual lines, got %u", n);

    /* 4:3 width (x1 = 632 -> lim = 616): L0 fits on 1 line, L1 wraps with 4-space continuation indent, L2 force-splits. */
    cur = buf; cont = 0u; n = 0u;
    int saw_cont_indent = 0;
    while (ov_wrap_next_line(&cur, &cont, 632u, wline, 256u)) {
        u32 w = 0u, i;
        for (i = 0u; wline[i]; i++) w += ov_ch_w(wline[i]);
        CHECK(w <= 616u, "4:3 line %u exceeded lim 616: w=%u", n, w);
        w16_to_ascii(wline, line, sizeof line);
        if (n == 0u) CHECK(strcmp(line, "FPS 60.0  1280x720  GEAA  VSYNC ON  OUT 1280x720") == 0, "4:3 L0 mismatch: %s", line);
        if (strncmp(line, "    ", 4) == 0) saw_cont_indent++;
        n++;
    }
    CHECK(n >= 5u, "4:3 expected >= 5 wrapped lines, got %u", n);
    CHECK(saw_cont_indent >= 2, "4:3 expected >= 2 continuation-indented lines, got %d", saw_cont_indent);

    /* Narrow width clamps lim to 320 (x1 = 200 <= 336 -> lim = 320). */
    cur = buf; cont = 0u; n = 0u;
    while (ov_wrap_next_line(&cur, &cont, 200u, wline, 256u)) {
        u32 w = 0u, i;
        for (i = 0u; wline[i]; i++) w += ov_ch_w(wline[i]);
        CHECK(w <= 320u, "narrow line %u exceeded clamped lim 320: w=%u", n, w);
        n++;
    }
    CHECK(n >= 7u, "narrow expected >= 7 wrapped lines, got %u", n);

    /* Empty buffer emits 0 lines. */
    const char empty_buf[2] = { 0, 0 };
    cur = empty_buf; cont = 0u;
    CHECK(ov_wrap_next_line(&cur, &cont, 632u, wline, 256u) == 0u, "empty buffer must return 0");
}

static void test_ini_roundtrip_and_clamps(void)
{
    u8 v_res = 2u, v_aa = 9u, v_vsync = 1u;
    ini_opt_desc_t opts[3] = {
        { "resolution", 0u, 7u, &v_res },
        { "aa_mode",    INI_AA_LIST_ID, 10u, &v_aa },
        { "vsyn3_mode", 3u, 3u, &v_vsync }
    };
    u32 shot_custom = 0x2010u, dyn_test = 1u, shot_max = 350u, bug_max = 42u, seam_dbg = 0x0Cu, slow_pm = 1000u;
    u8 popts_dis = 5u, popts_mask = 0xFAu;
    ini_extra_t ex = {
        &shot_custom, &dyn_test, &popts_dis, &popts_mask,
        &shot_max, &bug_max, &seam_dbg, &slow_pm, 0u
    };
    char buf[1024];
    u32 len = ini_format_buf(buf, sizeof buf, opts, 3u, &ex);
    CHECK(len > 80u && len < sizeof buf, "ini_format_buf bad len %u", len);
    CHECK(strstr(buf, "resolution=2\r\n") != NULL, "missing resolution=2");
    CHECK(strstr(buf, "aa_mode=9\r\n") != NULL, "missing aa_mode=9");
    CHECK(strstr(buf, "screenshot_custom=8208\r\n") != NULL, "missing screenshot_custom=8208");
    CHECK(strstr(buf, "perf_disable=5\r\n") != NULL, "missing perf_disable=5");
    CHECK(strstr(buf, "shot_max=350\r\n") != NULL, "missing shot_max=350");
    CHECK(strstr(buf, "geaa_debug=3\r\n") != NULL, "missing geaa_debug=3");
    CHECK(strstr(buf, "bug_max=42\r\n") != NULL, "missing bug_max=42");

    /* Reset and parse formatted buffer back. */
    v_res = 0u; v_aa = 0u; v_vsync = 0u;
    shot_custom = 0u; dyn_test = 0u; shot_max = 250u; bug_max = 100u;
    popts_dis = 0u; popts_mask = 0xFEu; ex.popts_changed = 0u;
    ini_parse_buf(buf, opts, 3u, &ex);
    CHECK(v_res == 2u, "roundtrip v_res=%u", v_res);
    CHECK(v_aa == 9u, "roundtrip v_aa=%u", v_aa);
    CHECK(v_vsync == 1u, "roundtrip v_vsync=%u", v_vsync);
    CHECK(shot_custom == 0x2010u, "roundtrip shot_custom=0x%x", shot_custom);
    CHECK(dyn_test == 1u, "roundtrip dyn_test=%u", dyn_test);
    CHECK(popts_dis == 5u && popts_mask == (u8)((~5u) & INI_POPT_ALL) && ex.popts_changed == 1u,
          "roundtrip popts dis=%u mask=0x%x chg=%u", popts_dis, popts_mask, ex.popts_changed);
    CHECK(shot_max == 350u && bug_max == 42u, "roundtrip shot_max=%u bug_max=%u", shot_max, bug_max);

    /* Edge cases: retired AA index 10 -> 9 remap, out-of-range clamp ignored, cpu_slow bounds, shot_max bounds. */
    v_res = 1u; v_aa = 0u; v_vsync = 2u;
    shot_max = 250u; bug_max = 100u; slow_pm = 1000u;
    const char edge_ini[] =
        "resolution=99\r\n"
        "aa_mode=10\r\n"
        "vsyn3_mode=3\r\n"
        "cpu_slow=191\r\n"
        "shot_max=0\r\n"
        "bug_max=10000\r\n"
        "perf_disable=12\r\n";
    ini_parse_buf(edge_ini, opts, 3u, &ex);
    CHECK(v_res == 1u, "out-of-range resolution must keep prior 1, got %u", v_res);
    CHECK(v_aa == 9u, "retired AA 10 must remap to 9, got %u", v_aa);
    CHECK(v_vsync == 2u, "out-of-range vsync 3 must keep prior 2, got %u", v_vsync);
    CHECK(slow_pm == 1910u, "cpu_slow=191 must set slow_pm=1910, got %u", slow_pm);
    CHECK(shot_max == 250u, "shot_max=0 must be rejected, got %u", shot_max);
    CHECK(bug_max == 100u, "bug_max=10000 must be rejected, got %u", bug_max);
    CHECK(popts_dis == 12u && popts_mask == (u8)((~12u) & INI_POPT_ALL), "2-digit perf_disable=12 failed");

    /* Release mode (NULL bug_max / seam_dbg / slow_pm): must emit neither geaa_debug nor bug_max and safely ignore them on parse. */
    ex.bug_max = NULL; ex.seam_dbg = NULL; ex.slow_pm = NULL;
    len = ini_format_buf(buf, sizeof buf, opts, 3u, &ex);
    CHECK(len > 0u && strstr(buf, "geaa_debug=") == NULL && strstr(buf, "bug_max=") == NULL,
          "release ini_format_buf must omit dev/playtest keys");
    ini_parse_buf("cpu_slow=200\r\nbug_max=50\r\nshot_max=77\r\n", opts, 3u, &ex);
    CHECK(shot_max == 77u, "release shot_max=77 failed: %u", shot_max);
}

static void test_shot_cap_helpers(void)
{
    u8 ticks[16];
    u32 fresh = 0u, held;
    memset(ticks, 0, sizeof ticks);
    ticks[4] = 1u;  /* BLACK fresh */
    ticks[13] = 9u; /* BACK held */
    ticks[14] = 1u; /* L3 fresh */
    held = pad_held_mask_from(ticks, &fresh);
    CHECK(held == (SC_BTN_BLACK | SC_BTN_BACK | SC_BTN_L3), "held=0x%x", held);
    CHECK(fresh == (SC_BTN_BLACK | SC_BTN_L3), "fresh=0x%x", fresh);

    CHECK(shot_combo_resolve(0u, 0u) == (SC_BTN_BACK | SC_BTN_BLACK), "preset 0");
    CHECK(shot_combo_resolve(1u, 0u) == SC_BTN_BACK, "preset 1");
    CHECK(shot_combo_resolve(2u, 0u) == (SC_BTN_L3 | SC_BTN_R3), "preset 2");
    CHECK(shot_combo_resolve(3u, 0x0030u) == 0x0030u, "custom non-zero");
    CHECK(shot_combo_resolve(3u, 0u) == (SC_BTN_BACK | SC_BTN_BLACK), "custom zero fallback");

    u16 wdst[80];
    char asc[80];
    u32 n = shot_cap_build_text(wdst, 80u, (u16)(SC_BTN_BACK | SC_BTN_BLACK | SC_BTN_WHITE));
    w16_to_ascii(wdst, asc, sizeof asc);
    CHECK(n == strlen(asc), "shot_cap_build_text len mismatch %u vs %zu", n, strlen(asc));
    CHECK(strcmp(asc, "SCREENSHOT KEYS: BLACK+WHITE+BACK") == 0, "shot_cap_build_text got: %s", asc);
}

int main(void)
{
    test_ov_wrap();
    test_ini_roundtrip_and_clamps();
    test_shot_cap_helpers();
    if (g_fail) {
        fprintf(stderr, "TOTAL FAILURES: %d\n", g_fail);
        return 1;
    }
    printf("PASS\n");
    return 0;
}
`

func TestH55Wave4ProductionC(t *testing.T) {
	src, err := filepath.Abs(filepath.Join("..", "..", "src"))
	if err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	cPath := filepath.Join(dir, "h55_wave4.c")
	if err := os.WriteFile(cPath, []byte(h55Wave4Driver), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "h55_wave4")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	var tried strings.Builder
	built := false
	for _, cc := range hostCCs() {
		cmd := exec.Command(cc, "-Wall", "-Werror", "-O1", "-I", src, "-o", exe, cPath)
		cmd.Env = append(os.Environ(), "PATH="+filepath.Dir(cc)+string(os.PathListSeparator)+os.Getenv("PATH"))
		out, err := cmd.CombinedOutput()
		if err == nil {
			built = true
			break
		}
		fmt.Fprintf(&tried, "%s: %v\n%s\n", cc, err, out)
	}
	if !built {
		t.Fatalf("failed to compile h55_wave4 hosttest driver:\n%s", tried.String())
	}
	out, err := exec.Command(exe).CombinedOutput()
	if err != nil {
		t.Fatalf("h55_wave4 driver failed: %v\n%s", err, out)
	}
	if !strings.Contains(string(out), "PASS") {
		t.Fatalf("unexpected output: %s", out)
	}
}
