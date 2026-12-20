package main

import "testing"

func TestBBSchedScanner(t *testing.T) {
	files := map[string]string{
		"src/sched.c": `
static sched_pass_t pass_a = { .deps = { pass_b }, .atomic_group = GRP_SHD, .can_defer = 0, .alias_region = REG_A };
static sched_pass_t pass_b = { .deps = { pass_a }, .atomic_group = GRP_SHD, .can_defer = 1, .alias_region = REG_A };
static sched_pass_t pass_c = { .alias_region = REG_A };
void init_sched(void) { sched_pass_register(&pass_a); sched_pass_register(&pass_b); sched_pass_register(&pass_c); }
`,
		"src/bad_reg.c": `
static sched_pass_t pass_rogue = { .can_defer = 1 };
`,
	}
	sites := bbSchedSites(files)
	want := map[bbSchedKey]int{
		{"src/sched.c", "dag"}:      1,
		{"src/sched.c", "group"}:    1,
		{"src/sched.c", "alias"}:    2,
		{"src/bad_reg.c", "reg"}:    1,
		{"src/bad_reg.c", "orphan"}: 1,
	}
	for k, n := range want {
		if sites[k] != n {
			t.Errorf("%v: got %d, want %d (all=%v)", k, sites[k], n, sites)
		}
	}
	findings := judgeBBSched(sites, map[bbSchedKey]int{{"src/stale.c", "reg"}: 1}, nil)
	if len(findings) != len(want)+1 {
		t.Errorf("got %d findings, want %d: %+v", len(findings), len(want)+1, findings)
	}
}
