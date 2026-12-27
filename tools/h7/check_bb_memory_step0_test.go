package main

import (
	"strings"
	"testing"
)

func TestBBMemoryStep0Rules(t *testing.T) {
	// 1. Ban fake mem_need(h, granted_bytes)
	fs := judgeBBMemStrictC("src/occ_cull.c", "void f(){ mem_need(&h, granted_bytes); }", true)
	if len(fs) == 0 || fs[0].Rule != "bb-memory/fake-need" {
		t.Fatalf("expected fake-need failure, got %+v", fs)
	}
	if ok := judgeBBMemStrictC("src/occ_cull.c", "void f(){ mem_need(&h, live_tris); }", true); len(ok) != 0 {
		t.Fatalf("clean mem_need should pass, got %+v", ok)
	}

	// 2. Ban raw allocators outside src/memory.c & oxos_mm_v2
	fs = judgeBBMemStrictC("src/seam.c", "void *p = ExAllocatePoolWithTag(128, 'H720');", true)
	if len(fs) == 0 || fs[0].Rule != "bb-memory/raw-alloc" {
		t.Fatalf("expected raw-alloc failure, got %+v", fs)
	}
	if ok := judgeBBMemStrictC("src/memory.c", "void *p = ExAllocatePoolWithTag(128, 'H720');", true); len(ok) != 0 {
		t.Fatalf("src/memory.c must be allowed raw alloc, got %+v", ok)
	}

	// 3. Optimality Ladder validation (class, floor<=ceil, disk iff Z_LRU, PINNED/FIXED justification)
	if msg := validateOptimalityLadderRow("fb_scan", "PINNED_DMA", "", 4096, 4096, 0); !strings.Contains(msg, "ladder-just") {
		t.Fatalf("expected missing justification fail, got %q", msg)
	}
	if msg := validateOptimalityLadderRow("occ_z", "Z_LRU", "-", 64, 512, 0); !strings.Contains(msg, "ladder-disk") {
		t.Fatalf("expected Z_LRU disk_max_b>0 fail, got %q", msg)
	}
	if msg := validateOptimalityLadderRow("occ_z", "Z_LRU", "-", 64, 512, 768); msg != "" {
		t.Fatalf("valid Z_LRU row failed: %q", msg)
	}

	// 4. Static .bss/.data > 4 KiB guard on non-contracted files
	fs = judgeBBMemStrictC("src/new_feat.c", "static u8 big_cache[8192];", false)
	if len(fs) == 0 || fs[0].Rule != "bb-memory/static-bss" {
		t.Fatalf("expected static-bss failure, got %+v", fs)
	}
	if ok := judgeBBMemStrictC("src/new_feat.c", "static u8 small_buf[2048];", false); len(ok) != 0 {
		t.Fatalf("<=4KB static array should pass, got %+v", ok)
	}
}
