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
