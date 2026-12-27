package main

import (
	"strings"
	"testing"
	"time"
)

func TestH1382SlashWaiverParse(t *testing.T) {
	now := time.Date(2026, 12, 27, 16, 0, 0, 0, time.UTC)
	_, appr := parseOwnerComments([]ghComment{
		{Login: repoOwner, Body: "waive bb-memory/src/seam.c\nplaytest-ok xbox16", CreatedAt: now},
	}, "1382")
	got := string(appr)
	if !strings.Contains(got, "waive bb-memory/src/seam.c") {
		t.Fatalf("slash waiver not parsed: %q", got)
	}
	if !strings.Contains(got, "playtest-ok xbox16") {
		t.Fatalf("playtest-ok not parsed: %q", got)
	}
}

func TestH1382PlaytestGateConsoleVsTooling(t *testing.T) {
	head := time.Date(2026, 12, 27, 16, 0, 0, 0, time.UTC)
	if touchesConsoleCode([]string{"tools/h7/cmd_merge.go", "docs/CONTRACT_CARD.md"}) {
		t.Fatal("tooling/docs PR should not require playtest-ok")
	}
	if !touchesConsoleCode([]string{"src/gov.c"}) || !touchesConsoleCode([]string{"oxos/video.cpp"}) {
		t.Fatal("src/ and oxos/ PRs must require playtest-ok")
	}
	stale := []ghComment{{Login: repoOwner, Body: "playtest-ok", CreatedAt: head.Add(-time.Minute)}}
	if prPlaytestOK(stale, head) {
		t.Fatal("stale playtest-ok before HEAD must be rejected")
	}
	fresh := []ghComment{{Login: repoOwner, Body: "playtest-ok", CreatedAt: head}}
	if !prPlaytestOK(fresh, head) {
		t.Fatal("owner playtest-ok at HEAD must pass")
	}
}

func TestH1382NoStencilPushHdr(t *testing.T) {
	fs := judgeNoStencilFile("src/gpu_shadow.c", "void f(uint32_t *p) {\n    *p++ = PUSH_HDR(0x032C, 1);\n    *p++ = 1;\n}\n")
	if len(fs) == 0 || !strings.Contains(fs[0].Msg, "PUSH_HDR") {
		t.Fatalf("expected PUSH_HDR(0x032C, 1) rejection, got %+v", fs)
	}
}
