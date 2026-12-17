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

const svUiDriver = `
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
typedef unsigned char u8;
typedef unsigned short u16;
typedef unsigned int u32;
#include "sv_ui.h"

static void put_utf8(const u16 *s) {
    while (*s) {
        u16 c = *s++;
        if (c == '\r') printf("\\r");
        else if (c == '\n') printf("\\n");
        else putchar((char)c);
    }
}

int main(void) {
    /* 1. Default drive selection: never E: when another drive has saves */
    {
        u8 let[11] = {'E','C','F','G','H','I','J','K','L','M','N'};
        u16 av0[11] = {0};
        u16 avE[11] = {2, 0};
        u16 avEF[11] = {3, 0, 1};
        u16 avF[11] = {0, 0, 4};
        if (sv_ui_def_drv(av0, let, 11) != SVU_DRV_NONE) return 1;
        if (sv_ui_def_drv(avE, let, 11) != 0) return 2;
        if (sv_ui_def_drv(avEF, let, 11) != 2) return 3;
        if (sv_ui_def_drv(avF, let, 11) != 2) return 4;
    }
    /* 2. Spinner skip + wrap (11 drives + index 11 = NONE FOUND) */
    {
        u16 av[11] = {1, 0, 2, 0, 0, 0, 0, 0, 0, 0, 1}; /* E:(0), F:(2), N:(10) */
        if (sv_ui_skip(1, 0, av, 11) != 2) return 5;    /* right from 0 -> 1 -> skips to 2 */
        if (sv_ui_skip(1, 2, av, 11) != 0) return 6;    /* left from 2 -> 1 -> skips to 0 */
        if (sv_ui_skip(11, 0, av, 11) != 10) return 7;  /* wrap left from 0 -> 11 (NONE FOUND) -> skips to 10 */
        if (sv_ui_skip(11, 10, av, 11) != 0) return 8;  /* right from 10 -> 11 (NONE FOUND) -> wraps to 0 */
        u16 none[11] = {0};
        if (sv_ui_skip(5, 4, none, 11) != SVU_DRV_NONE) return 9;  /* none anywhere -> NONE FOUND */
    }
    /* 3. Percent monotonic & clamped */
    {
        u32 prev = 0, i, tot = 3800000u;
        for (i = 0; i <= 4000000u; i += 200000u) {
            u32 p = sv_ui_pct(i, tot);
            if (p < prev || p > 100u) return 10;
            prev = p;
        }
        if (sv_ui_pct(0, 0) != 0u) return 11;
        if (sv_ui_pct(1, 1) != 100u) return 12;
        if (sv_ui_pct(500000000u, 1000000000u) != 50u) return 13;
    }
    /* 4. Every SVI_E_* has non-empty player message */
    {
        u32 e;
        for (e = 1; e <= 11; e++) {
            const char *m = sv_ui_err_msg(e);
            if (!m || !m[0]) return 14;
        }
    }
    /* 5. Status formatting */
    {
        struct sv_ui_info in;
        u16 buf[128];
        memset(&in, 0, sizeof in);
        in.letter[0] = 'E'; in.letter[2] = 'F';
        in.scan_state = SVS_S_RUN;
        sv_ui_fmt_status(buf, 128, &in, 0); put_utf8(buf); putchar('\n');
        in.scan_state = SVS_S_DONE; in.any_saves = 0;
        sv_ui_fmt_status(buf, 128, &in, 0); put_utf8(buf); putchar('\n');
        in.any_saves = 1; in.nprof[2] = 1; in.ngt[2] = 2; in.ndmg[2] = 1;
        sv_ui_fmt_status(buf, 128, &in, 2); put_utf8(buf); putchar('\n');
        in.nprof[0] = 2; in.ngt[0] = 1;
        sv_ui_fmt_status(buf, 128, &in, 0); put_utf8(buf); putchar('\n');
        in.imp_state = SVU_S_COPY; in.imp_bytes = 50; in.imp_total = 100;
        sv_ui_fmt_status(buf, 128, &in, 2); put_utf8(buf); putchar('\n');
        in.imp_state = SVU_S_VERIFY; in.imp_bytes = 75; in.imp_total = 100;
        sv_ui_fmt_status(buf, 128, &in, 2); put_utf8(buf); putchar('\n');
        in.imp_state = SVU_S_DONE;
        sv_ui_fmt_status(buf, 128, &in, 2); put_utf8(buf); putchar('\n');
        in.imp_state = SVU_S_FAIL; in.imp_err = SVU_E_SPACE;
        sv_ui_fmt_status(buf, 128, &in, 2); put_utf8(buf); putchar('\n');
    }
    printf("OK\n");
    return 0;
}
`

func TestSaveImportUI(t *testing.T) {
	t.Parallel()
	src, err := filepath.Abs(filepath.Join("..", "..", "src"))
	if err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	c := filepath.Join(dir, "drv.c")
	if err := os.WriteFile(c, []byte(svUiDriver), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "drv")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	var tried strings.Builder
	var built bool
	for _, cc := range hostCCs() {
		cmd := exec.Command(cc, "-Wall", "-Werror", "-Wno-unused-function", "-O1", "-I", src, "-o", exe, c)
		cmd.Env = append(os.Environ(), "PATH="+filepath.Dir(cc)+string(os.PathListSeparator)+os.Getenv("PATH"))
		if out, err := cmd.CombinedOutput(); err == nil {
			built = true
			break
		} else {
			fmt.Fprintf(&tried, "%s: %v\n%s\n", cc, err, out)
		}
	}
	if !built {
		t.Fatalf("no host C compiler built src/sv_ui.h:\n%s", tried.String())
	}
	out, err := exec.Command(exe).CombinedOutput()
	if err != nil {
		t.Fatalf("driver failed: %v\n%s", err, out)
	}
	s := string(out)
	for _, want := range []string{
		"SCANNING...",
		"NO STOCK SAVES FOUND",
		"F: 1 PROFILE, 2 GAME TYPES, 1 DAMAGED",
		"E: 2 PROFILES, 1 GAME TYPE",
		"E: is the stock drive.",
		"COPYING 50%",
		"CHECKING 75%",
		"DONE - RESTART TO APPLY",
		"ERROR #4: NOT ENOUGH DISK SPACE",
		"OK",
	} {
		if !strings.Contains(s, want) {
			t.Errorf("output missing %q:\n%s", want, s)
		}
	}
	_ = fmt.Sprint()
}
