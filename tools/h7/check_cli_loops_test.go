package main

import "testing"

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
	okC := "__asm__(\"cli\");\nfor (i = 0; i < 100; i++) {}\n__asm__(\"sti\");\n"
	if got := scanCLILoops("ok.c", okC); len(got) != 0 {
		t.Fatalf("expected bounded C loop clean, got %v", got)
	}
	badC := "__asm__(\"cli\");\nwhile (cond) { poll(); }\n__asm__(\"sti\");\n"
	if got := scanCLILoops("bad.c", badC); len(got) != 1 {
		t.Fatalf("expected 1 C finding, got %v", got)
	}
}
