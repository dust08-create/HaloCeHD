package main

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestParseOwnerComments(t *testing.T) {
	t.Parallel()
	at := time.Date(2026, 12, 15, 10, 30, 0, 0, time.UTC)
	cs := []ghComment{
		{Login: "dust08-create", Body: "Grant #931: tools/code/h7 +10\r\nvalve tools/code/* 3fa9c2d1\r\nbackoff tools/code\r\ntradeoff xbe/release/bytes +512\r\ntradeoff xbe/release/ram\r\ntool-waive #931\r\nno-ram-bank\r\nmem-contract-ok ui_scratch\r\nGrant #999: tools/code/h7 +5\r\n", CreatedAt: at},
		{Login: "someone-else", Body: "Grant #931: tools/code/h7 +999\r\nvalve tools/code/* deadbeef\r\nbackoff tools/code\r\ntradeoff xbe/release/bytes +999\r\ntool-waive #931\r\nmem-contract-ok ui_scratch", CreatedAt: at},
	}
	g, a := parseOwnerComments(cs, "931")
	errIf(t, string(g) != "2026-12-15T10:30\t931\ttools/code/h7\t10\n", "grants = %q", g)
	wantA := "valve tools/code/* 3fa9c2d1\nbackoff tools/code\ntradeoff xbe/release/bytes +512\ntradeoff xbe/release/ram\ntool-waive #931\nno-ram-bank\nmem-contract-ok ui_scratch\n"
	errIf(t, string(a) != wantA, "approvals = %q", a)
}

func TestOwnerTextsCombinesLocalAndGitHub(t *testing.T) {
	state := t.TempDir()
	t.Setenv("H7_STATE", state)
	os.WriteFile(filepath.Join(state, "granted.tsv"), []byte("2026-12-15T09:00\t931\ttools/data\t2"), 0o644)
	os.WriteFile(filepath.Join(state, "owner.tsv"), []byte("valve check/foo 12345678"), 0o644)
	orig := ghOwnerComments
	t.Cleanup(func() { ghOwnerComments = orig })
	ghOwnerComments = func(context.Context, string, string) ([]ghComment, error) {
		return []ghComment{{
			Login:     "dust08-create",
			Body:      "Grant #931: tools/code/h7 +5\nvalve cover/tools/h7 abcdef01",
			CreatedAt: time.Date(2026, 12, 15, 11, 0, 0, 0, time.UTC),
		}}, nil
	}
	g, a := ownerTexts(context.Background(), &Env{Root: t.TempDir()}, "931")
	errIf(t, !strings.Contains(string(g), "tools/data\t2\n2026-12-15T11:00\t931\ttools/code/h7\t5\n"), "grants = %q", g)
	errIf(t, !strings.Contains(string(a), "valve check/foo 12345678\nvalve cover/tools/h7 abcdef01\n"), "approvals = %q", a)
}
