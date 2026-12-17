package main

import "testing"

func TestCrashSyms(t *testing.T) {
	if len(crashSyms) != 9 || crashSyms[0] != "rl_stk_in" || crashSyms[8] != "rl_err" {
		t.Fatalf("crashSyms %v", crashSyms)
	}
}

func TestCrashStatusRegistered(t *testing.T) {
	cmd, ok := registry["crash status"]
	if !ok || cmd.Removed || cmd.Run == nil {
		t.Fatalf("crash status not registered live: %+v", cmd)
	}
	if removedCmds["crash status"] {
		t.Fatal("crash status must not be a #733 removed stub")
	}
}
