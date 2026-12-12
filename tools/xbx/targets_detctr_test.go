package main

import "testing"

func TestDetCtrTag(t *testing.T) {
	for tag, want := range map[string]bool{"t779cdev": true, "t779codev": true, "t779cdev-os": true, "t779dev": false, "t779odev": false, "t779cp": false, "t779": false} {
		if got := detCtrTag(tag); got != want {
			t.Errorf("detCtrTag(%q) = %v, want %v", tag, got, want)
		}
	}
	if !detCounterSyms["seam_slog"] || detCounterSyms["seam_st"] {
		t.Errorf("detail counter list")
	}
}
