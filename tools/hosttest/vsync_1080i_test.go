package hosttest

import "testing"

const (
	vsyncOn       uint32 = 0
	vsyncSoft     uint32 = 1
	vsyncAdaptive uint32 = 2
	uiAASeam      uint8  = 9
)

func clampVsyncForHeight(mode, physH uint32) uint32 {
	if physH >= 1080 {
		return vsyncOn
	}
	return mode
}

func ovClampVsync(vs, physH uint32) uint32 {
	if vs > 2 || (physH >= 1080 && vs != 0) {
		return 0
	}
	return vs
}

func uiVsyncOK(val, physH uint32) bool {
	return val == 0 || physH < 1080
}

func clamp1080iDeps(res, dyn, vsync, msaa uint8) (uint8, uint8) {
	if res == 2 && dyn == 0 {
		vsync = 0
		if msaa != 0 && msaa != uiAASeam {
			msaa = 0
		}
	}
	return vsync, msaa
}

func TestVsync1080iLockout(t *testing.T) {
	for _, m := range []uint32{vsyncOn, vsyncSoft, vsyncAdaptive} {
		if got := clampVsyncForHeight(m, 1080); got != vsyncOn {
			t.Fatalf("1080i mode=%d: got %d, want 0", m, got)
		}
		if got := ovClampVsync(m, 1080); got != vsyncOn {
			t.Fatalf("ov 1080i mode=%d: got %d, want 0", m, got)
		}
		if got := uiVsyncOK(m, 1080); got != (m == vsyncOn) {
			t.Fatalf("uiVsyncOK(1080i, %d)=%v, want %v", m, got, m == vsyncOn)
		}
	}
	for _, h := range []uint32{480, 720} {
		for _, m := range []uint32{vsyncOn, vsyncSoft, vsyncAdaptive} {
			if got := clampVsyncForHeight(m, h); got != m {
				t.Fatalf("%dp mode=%d: got %d, want %d", h, m, got, m)
			}
			if !uiVsyncOK(m, h) {
				t.Fatalf("uiVsyncOK(%dp, %d)=false, want true", h, m)
			}
		}
	}
}

func TestDependentOptsClamp1080i(t *testing.T) {
	vs, aa := clamp1080iDeps(2, 0, 1, 2)
	if vs != 0 || aa != 0 {
		t.Fatalf("1080i SOFT+MSAA2X: got vs=%d aa=%d, want 0, 0", vs, aa)
	}
	vs, aa = clamp1080iDeps(2, 0, 2, uiAASeam)
	if vs != 0 || aa != uiAASeam {
		t.Fatalf("1080i ADAPTIVE+GEAA: got vs=%d aa=%d, want 0, 9", vs, aa)
	}
	vs, aa = clamp1080iDeps(1, 0, 1, 2)
	if vs != 1 || aa != 2 {
		t.Fatalf("720p SOFT+MSAA2X must be preserved: got vs=%d aa=%d", vs, aa)
	}
}
