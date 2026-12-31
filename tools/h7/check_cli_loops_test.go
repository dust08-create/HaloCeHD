package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestScanCLILoops(t *testing.T) {
	okAsm := "cli\nmov eax, cr0\npopfd\n"
	if got := scanCLILoops("a.asm", okAsm); len(got) != 0 {
		t.Fatalf("expected clean asm, got %v", got)
	}
	okHlt := "cli\nhlt\njmp $-2\n"
	if got := scanCLILoops("h.S", okHlt); len(got) != 0 {
		t.Fatalf("expected terminal hlt clean, got %v", got)
	}
	badAsm := "cli\n.wait:\nin al, dx\njmp .wait\nsti\n"
	if got := scanCLILoops("b.asm", badAsm); len(got) != 1 {
		t.Fatalf("expected 1 asm finding, got %v", got)
	}
	badAsmJnz := "cli\n.poll:\ntest al, 1\njnz .poll\nsti\n"
	if got := scanCLILoops("bj.asm", badAsmJnz); len(got) != 1 {
		t.Fatalf("expected 1 asm jnz finding, got %v", got)
	}
	okAsmBoundedComment := "cli\n.poll:\ntest al, 1\njnz .poll ; cli-bounded: max 16 retries\nsti\n"
	if got := scanCLILoops("okb.asm", okAsmBoundedComment); len(got) != 0 {
		t.Fatalf("expected cli-bounded asm clean, got %v", got)
	}
	okAsmLoop := "cli\nmov ecx, 16\n.d:\nnop\nloop .d\nsti\n"
	if got := scanCLILoops("okl.asm", okAsmLoop); len(got) != 0 {
		t.Fatalf("expected counter-bounded loop asm clean, got %v", got)
	}
	okC := "__asm__(\"cli\");\nfor (i = 0; i < 100; i++) {}\n__asm__(\"sti\");\n"
	if got := scanCLILoops("ok.c", okC); len(got) != 0 {
		t.Fatalf("expected bounded C loop clean, got %v", got)
	}
	badC := "__asm__(\"cli\");\nwhile (cond) { poll(); }\n__asm__(\"sti\");\n"
	if got := scanCLILoops("bad.c", badC); len(got) != 1 {
		t.Fatalf("expected 1 C finding, got %v", got)
	}
	badCMask := "__asm__(\"cli\");\nwhile (reg & 0x1) { }\n__asm__(\"sti\");\n"
	if got := scanCLILoops("mask.c", badCMask); len(got) != 1 {
		t.Fatalf("expected 1 C bitmask-hex finding, got %v", got)
	}
	badCInf := "__asm__(\"cli\");\nwhile (1) { poll(); }\n__asm__(\"sti\");\n"
	if got := scanCLILoops("inf.c", badCInf); len(got) != 1 {
		t.Fatalf("expected 1 C while(1) finding, got %v", got)
	}
	badCForInf := "__asm__(\"cli\");\nfor (;;) { poll(); }\n__asm__(\"sti\");\n"
	if got := scanCLILoops("forinf.c", badCForInf); len(got) != 1 {
		t.Fatalf("expected 1 C for(;;) finding, got %v", got)
	}
	okCHltTail := "for (;;) __asm__ volatile(\"cli; hlt\");\n"
	if got := scanCLILoops("hlttail.c", okCHltTail); len(got) != 0 {
		t.Fatalf("expected terminal cli; hlt clean, got %v", got)
	}
	okCBoundedComment := "__asm__(\"cli\");\nwhile (reg & 0x1) { } // cli-bounded: max 64 us\n__asm__(\"sti\");\n"
	if got := scanCLILoops("okcb.c", okCBoundedComment); len(got) != 0 {
		t.Fatalf("expected cli-bounded C clean, got %v", got)
	}
	badUnclosed := "__asm__(\"cli\");\nx = 1;\n"
	if got := scanCLILoops("unclosed.c", badUnclosed); len(got) != 1 {
		t.Fatalf("expected 1 unclosed cli finding, got %v", got)
	}
	okBlockComment := "/* cli is mentioned in docs\n * while (1) { }\n */\nint x = 1;\n"
	if got := scanCLILoops("blk.c", okBlockComment); len(got) != 0 {
		t.Fatalf("expected block-comment cli clean, got %v", got)
	}
	badStrOpener := "const char *s = \"/*\";\ncli();\nwhile (1) {}\nconst char *t = \"*/\";\n"
	if got := scanCLILoops("stropen.c", badStrOpener); len(got) == 0 {
		t.Fatalf("expected cli+loop after string literal containing /* to be flagged")
	}
	badCharOpener := "int c = '/*';\ncli();\nwhile (1) {}\n"
	if got := scanCLILoops("charopen.c", badCharOpener); len(got) == 0 {
		t.Fatalf("expected cli+loop after char literal containing /* to be flagged")
	}
	if got, inBlk := stripCComments("cli/**/while(1){}", false); inBlk || !strings.Contains(got, "cli ") || !strings.Contains(got, " while") {
		t.Fatalf("expected block comment replaced with space, got %q inBlk=%v", got, inBlk)
	}
	badTokenJoin := "cli/**/x();\nwhile (1) {}\nsti();\n"
	if got := scanCLILoops("join.c", badTokenJoin); len(got) == 0 {
		t.Fatalf("expected cli/**/x() followed by while(1){} to be flagged")
	}
	if got := scanCLILoops("src/asm/new.asm", "cli\ncall foo\npopfd\n"); len(got) != 1 {
		t.Fatalf("expected asm call inside cli to be flagged, got %v", got)
	}
	if got := scanCLILoops("src/asm/new.asm", "cli\ncall foo ; cli-bounded: short CR0 patch\npopfd\n"); len(got) != 0 {
		t.Fatalf("expected cli-bounded asm call clean, got %v", got)
	}
	if got := scanCLILoops("src/frame_waits.c", "u32 x = *(volatile u32 *)0xFD400700u;\n"); len(got) != 1 {
		t.Fatalf("expected unallowlisted live PGRAPH MMIO in src/ to be flagged, got %v", got)
	}
	if got := scanCLILoops("src/frame_waits.c", "u32 x = *(volatile u32 *)0xFD003240u; /* mmio-safe: Tier-2 */\n"); len(got) != 0 {
		t.Fatalf("expected mmio-safe annotated live MMIO clean, got %v", got)
	}
	if got := scanCLILoops("src/res_switch.c", "u32 x = *(volatile u32 *)0xFD400700u;\n"); len(got) != 0 {
		t.Fatalf("expected allowlisted src/res_switch.c MMIO clean, got %v", got)
	}
	if got := scanCLILoops("oxos/kernel/src/foo.cpp", "u32 x = *(volatile u32 *)0xFD400700u;\n"); len(got) != 0 {
		t.Fatalf("expected oxos/kernel/src MMIO not flagged by src/ rule, got %v", got)
	}
	if got, inBlk := stripCComments(`"\"/*" cli`, false); inBlk || !strings.Contains(got, "cli") {
		t.Fatalf("escaped quote inside string broke comment stripping: %q inBlk=%v", got, inBlk)
	}
	if got := scanCLILoops("src/asm/t.asm", "cli ; cli-bounded: test\n.p:\ncall foo\njmp .p\nsti\n"); len(got) != 2 {
		t.Fatalf("expected cli-bounded on cli line to still flag call and backward branch, got %v", got)
	}
	if got := scanCLILoops("src/t.c", "void f() {\ncli(); // cli-bounded: test\nwhile (1) {}\n}\n"); len(got) != 1 {
		t.Fatalf("expected cli-bounded on C cli line to still flag while(1), got %v", got)
	}
	if got := scanCLILoops("src/t.c", "void f() {\ncli(); // cli-bounded: exit\n}\n"); len(got) != 0 {
		t.Fatalf("expected cli-bounded C exit window closed at }, got %v", got)
	}
	// #1500 Hole A: inline-asm call & branch inside C cli window
	if got := scanCLILoops("src/dev/cov_test.c", "__asm__(\"cli\\n\"\n\"\\tcall dv_cov_record\\n\"\n\"popfl\\n\");\n"); len(got) != 1 {
		t.Fatalf("expected inline-asm call under cli to be flagged, got %v", got)
	}
	if got := scanCLILoops("src/dev/br_test.c", "__asm__(\"cli\\n\"\n\"\\tjmp .loop\\n\"\n\"sti\\n\");\n"); len(got) != 1 {
		t.Fatalf("expected inline-asm branch under cli to be flagged, got %v", got)
	}
	if got := scanCLILoops("src/dev/br_named.c", "__asm__(\"cli\\n\"\n\"\\tjmp retry\\n\"\n\"sti\\n\");\n"); len(got) != 1 {
		t.Fatalf("expected inline-asm named branch under cli to be flagged, got %v", got)
	}
	if got := scanCLILoops("oxos/kernel/src/smb_test.cpp", "ULONG f = save_flags_cli();\nwhile (1) {}\nrestore_flags(f);\n"); len(got) != 1 {
		t.Fatalf("expected save_flags_cli() loop to be flagged, got %v", got)
	}
	// #1500 Hole B: C helper call inside cli window
	if got := scanCLILoops("src/t.c", "cli();\nhelper_loop();\nsti();\n"); len(got) != 1 {
		t.Fatalf("expected C helper call inside cli to be flagged, got %v", got)
	}
	if got := scanCLILoops("src/t.c", "cli();\nhelper_leaf(); // cli-bounded: leaf\nsti();\n"); len(got) != 0 {
		t.Fatalf("expected cli-bounded C helper call clean, got %v", got)
	}
	// #1500 Hole C: KeRaiseIrql(HIGH_LEVEL) unbounded loop
	if got := scanCLILoops("oxos/kernel/src/t.cpp", "KeRaiseIrql(HIGH_LEVEL);\nwhile (1) {}\nKeLowerIrql(PASSIVE_LEVEL);\n"); len(got) != 1 {
		t.Fatalf("expected KeRaiseIrql(HIGH_LEVEL) loop to be flagged, got %v", got)
	}
	// #1500 SMBus / APU MMIO guard in src/
	if got := scanCLILoops("src/bad_smb.c", "kio_out8(0xC004u, 0x20);\n"); len(got) != 1 {
		t.Fatalf("expected unallowlisted SMBus 0xC004 in src/ to be flagged, got %v", got)
	}
	if got := scanCLILoops("src/bad_apu.c", "u32 x = *(volatile u32 *)0xFE801000u;\n"); len(got) != 1 {
		t.Fatalf("expected unallowlisted APU 0xFE80xxxx in src/ to be flagged, got %v", got)
	}
}

func TestAllCheckFilesRegistered(t *testing.T) {
	matches, err := filepath.Glob("check_*.go")
	if err != nil {
		t.Fatal(err)
	}
	if len(matches) == 0 {
		t.Fatal("expected at least one check_*.go file")
	}
	helperFiles := map[string]bool{
		"check_lib_static.go": true,
		"check_reldev_c.go":   true,
		"check_setbase.go":    true,
	}
	for _, p := range matches {
		if strings.HasSuffix(p, "_test.go") || helperFiles[filepath.Base(p)] {
			continue
		}
		b, err := os.ReadFile(p)
		if err != nil {
			t.Fatal(err)
		}
		if !strings.Contains(string(b), "registerCheck(") {
			t.Errorf("%s does not call registerCheck(", p)
		}
	}
}

func TestScanCLILoopsSkipsPreprocessor(t *testing.T) {
	src := `void f(void) {
	unsigned f = save_flags_cli();
#if defined(TELEM) && !defined(PLAYTEST)
#define LOCAL_HELPER(x) (x)
	kio_out8(0x80, 1);
#elif defined(DEBUG)
	kio_out8(0x80, 2);
#endif
	restore_flags(f);
}`
	if got := scanCLILoops("src/foo.c", src); len(got) != 0 {
		t.Fatalf("expected 0 findings for preprocessor directives, got: %v", got)
	}
}
