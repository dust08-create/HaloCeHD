package main

import (
	"strings"
	"testing"
)

func TestCheckImageREDiff(t *testing.T) {
	names := "addr\tname\tsignature\tcomment\ttrust\tevidence\tkind\n" +
		"0x00011000\txbe_text\t\t\treviewed\tsec\tlabel\n" +
		"0x000129b8\tuef\t\t\treviewed\tre/sym\tfunc\n" +
		"0x000129c0\tprov_in\t\t\tprovisional\tgh\tlabel\n" +
		"0x000129e0\tno_ev\t\t\treviewed\t\tlabel\n" +
		"0x000129e4\tdash_ev\t\t\treviewed\t-\tlabel\n" +
		"0x00012aa3\tprov_fn\t\t\tprovisional\tcap\tfunc\n" +
		"0x00020000\trev_fn2\t\t\thw-verified\tre.exe\tfunc\n" +
		"0x00184230\tdraw_v\t\t\treviewed\tre.exe\tfunc\n"
	img := "patch\t0x11A868:8b,c5,e8,31,42:e9,00,00,00,00\npatch@!TELEM\t0x184230:53,8b,1d,90,23:e9,00,00,00,00\n"
	okDiff := "@@ -10,0 +11,11 @@\n patch\t0x19000:90:90\n-patch\t0x19000:90:90\n+# cmt\n+org\t0x3B5000\n" +
		"+patch@!TELEM\t0x184230:53,8b,1d,90,23:e9,00,00,00,00\n+d32@!TELEM\t0x184231:0x0:dec_wrap\n" +
		"+d32\t0x11A869:0x0:pre_disp\n+rel32@TELEM\t0x07C1BF:0x184230:tl_dc\n+patch\t0x129D0:90:90\n+d32\t0x20000:0x0:standalone\n+patch\t0x3B5000:90:90\n"
	if got := checkImageREDiff(okDiff, img, names); len(got) != 0 {
		t.Fatalf("unexpected findings: %+v", got)
	}
	badDiff := "@@ -20,0 +21,6 @@\n+patch\t0x11050:90:90\n+patch\t0x129C0:90:90\n+patch\t0x129E0:90:90\n+patch\t0x129E4:90:90\n+patch\t0x12AB0:90:90\n+rel32\t0x07C1BF:0x22001:far\n"
	got := checkImageREDiff(badDiff, img, names)
	if len(got) != 6 || got[0].Line != 21 || !strings.Contains(got[0].Msg, "0x11050") || got[5].Line != 26 || !strings.Contains(got[5].Msg, "0x22001") {
		t.Fatalf("want 6 findings, got %d: %+v", len(got), got)
	}
	if len(checkImageREDiff(okDiff, img, "addr\tname\tsig\tcmt\ttrust\tevidence\tkind\n0x123\tshort\n")) == 0 {
		t.Fatal("expected fail-closed on malformed re/names.tsv")
	}
}
