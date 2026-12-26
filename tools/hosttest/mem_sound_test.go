package hosttest

import (
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"testing"
)

// #1291: host test for elastic stock Xbox sound cache target/tail-trim predicates.
const memSoundDriver = `
#include <stdio.h>
#include <stdint.h>
#define H7_MEM_SOUND_HOSTTEST 1
#include "mem_sound.c"

static uint32_t g_test_del_mask;
static uint32_t g_test_lock_mask;
static u8 test_snd_lock(u32 h) { return (u8)((g_test_lock_mask >> (h & 31u)) & 1u); }
static void test_snd_del(void *ctx, u32 h) { (void)ctx; g_test_del_mask |= (1u << (h & 31u)); }

int main(void) {
	snd_lruv_blk_t blks[5] = {
		{ 0u, 0u, 16u,   0u, 1u, 0xFFFFFFFFu, 0u, 0u }, /* 0: below target (16) */
		{ 0u, 0u, 16u, 120u, 2u,          0u, 0u, 0u }, /* 1: above (136), unlocked -> evict */
		{ 0u, 0u, 20u, 160u, 3u,          1u, 0u, 0u }, /* 2: above (180), locked -> raises cap to 180 */
		{ 0u, 0u, 10u, 140u, 4u,          2u, 0u, 0u }, /* 3: above (150 <= 180), locked -> keeps 180 */
		{ 0u, 0u, 16u, 200u, 0xFFFFFFFFu, 3u, 0u, 0u }  /* 4: above (216), unlocked -> evict */
	};
	u32 cap;

	if (snd_calc_target_pages(1000u) != SND_CAP_MIN_PAGES) return 1;
	if (snd_calc_target_pages(4000u) != SND_CAP_MAX_PAGES) return 2;

	g_test_del_mask = 0u;
	g_test_lock_mask = (1u << 2) | (1u << 3);
	cap = snd_trim_tail_blocks(blks, 4u, 64u, 100u, 0u, test_snd_lock, test_snd_del, 0);
	if (cap != 180u) return 3;
	if (g_test_del_mask != ((1u << 1) | (1u << 4))) return 4;

	g_test_del_mask = 0u;
	g_test_lock_mask = 0u;
	cap = snd_trim_tail_blocks(blks, 0xFFFFFFFFu, 64u, 100u, 0u, test_snd_lock, test_snd_del, 0);
	if (cap != 64u || g_test_del_mask != 0u) return 5;

	/* #1351: last_frame recency guard protects blocks touched within min_age frames */
	blks[1].last_frame = 98u; /* age 2 <= 2: protected -> raises cap to 136 */
	blks[4].last_frame = 97u; /* age 3 > 2: evicted */
	g_test_del_mask = 0u;
	g_test_lock_mask = 0u;
	cap = snd_trim_tail_blocks(blks, 4u, 64u, 100u, 2u, test_snd_lock, test_snd_del, 0);
	if (cap != 136u || (g_test_del_mask & (1u << 1)) != 0u || (g_test_del_mask & (1u << 4)) == 0u) return 6;

	printf("PASS mem_sound\n");
	return 0;
}
`

func TestMemSoundElastic(t *testing.T) {
	gcc, err := exec.LookPath("gcc")
	if err != nil {
		t.Skip("gcc not in PATH")
	}
	dir := t.TempDir()
	src := filepath.Join(dir, "driver.c")
	exe := filepath.Join(dir, "driver")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	if err := os.WriteFile(src, []byte(memSoundDriver), 0644); err != nil {
		t.Fatal(err)
	}
	repoSrc := filepath.Join("..", "..", "src")
	cmd := exec.Command(gcc, "-O2", "-Wall", "-Wextra", "-Werror", "-I", repoSrc, src, "-o", exe)
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("compile failed: %v\n%s", err, out)
	}
	if out, err := exec.Command(exe).CombinedOutput(); err != nil {
		t.Fatalf("driver failed: %v\n%s", err, out)
	}
}
