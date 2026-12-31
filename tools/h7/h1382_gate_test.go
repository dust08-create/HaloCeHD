package main

import (
	"context"
	"errors"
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
	if !touchesConsoleCode([]string{"src/seam.c"}) || !touchesConsoleCode([]string{"oxos/video.cpp"}) {
		t.Fatal("src/ and oxos/ PRs must require playtest-ok")
	}
	if prPlaytestOK([]ghComment{{Login: repoOwner, Body: "playtest-ok", CreatedAt: head}}, time.Time{}, "", "", nil) {
		t.Fatal("zero HEAD timestamp must fail closed")
	}
	stale := []ghComment{{Login: repoOwner, Body: "playtest-ok", CreatedAt: head.Add(-time.Minute)}}
	if prPlaytestOK(stale, head, "", "", nil) {
		t.Fatal("stale playtest-ok before HEAD must be rejected")
	}
	fresh := []ghComment{{Login: repoOwner, Body: "playtest-ok", CreatedAt: head}}
	if !prPlaytestOK(fresh, head, "", "", nil) {
		t.Fatal("owner playtest-ok at HEAD must pass")
	}
	// Fail-closed checkPlaytestGate on git diff error
	failGit := func(string, ...string) (string, error) { return "", errors.New("git boom") }
	if why := checkPlaytestGate(context.Background(), failGit, t.TempDir(), "1392", "deadbeef", head.Format(time.RFC3339)); !strings.Contains(why, "failed closed") {
		t.Fatalf("expected fail-closed on git diff error, got %q", why)
	}
	// Fail-closed checkPlaytestGate on ghOwnerComments error when touching src/
	srcGit := func(string, ...string) (string, error) { return "src/seam.c\n", nil }
	origGh := ghOwnerComments
	ghOwnerComments = func(context.Context, string, string) ([]ghComment, error) { return nil, errors.New("gh down") }
	defer func() { ghOwnerComments = origGh }()
	if why := checkPlaytestGate(context.Background(), srcGit, t.TempDir(), "1392", "deadbeef", head.Format(time.RFC3339)); !strings.Contains(why, "failed closed") {
		t.Fatalf("expected fail-closed on gh error, got %q", why)
	}
	// Zero-XBE tooling PR passes without playtest-ok
	docGit := func(string, ...string) (string, error) { return "tools/h7/cmd_merge.go\ndocs/CONTRACT_CARD.md\n", nil }
	if why := checkPlaytestGate(context.Background(), docGit, t.TempDir(), "1392", "deadbeef", head.Format(time.RFC3339)); why != "" {
		t.Fatalf("tooling PR should not require playtest-ok, got %q", why)
	}
}

func TestH1382NoStencilPushHdr(t *testing.T) {
	for _, lit := range []string{"0x032C", "0x32C", "0x4032C", "0x364"} {
		src := "void f(uint32_t *p) {\n    *p++ = PUSH_HDR(" + lit + ", 1);\n    *p++ = 1;\n}\n"
		fs := judgeNoStencilFile("src/gpu_shadow.c", src)
		if len(fs) == 0 || !strings.Contains(fs[0].Msg, "PUSH_HDR") {
			t.Fatalf("expected PUSH_HDR(%s, 1) rejection, got %+v", lit, fs)
		}
	}
}
