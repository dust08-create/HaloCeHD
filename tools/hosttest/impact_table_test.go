package hosttest

import (
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"testing"
)

// #1298 S1: host test for unified visual/gameplay impact table (src/impact.h).
const impactTableDriver = `
#include <stdio.h>
#define H7_IMPACT_HOSTTEST 1
#include "impact.h"

int main(void) {
	if (impact_gov_weight(IMP_MEM_LOSSLESS) != 0u) return 1;
	if (impact_gov_weight(IMP_LR_DEC)       != 1u) return 2;
	if (impact_gov_weight(IMP_LR_FXRES)     != 3u) return 3;
	if (impact_gov_weight(IMP_LR_TFILT)     != 4u) return 4;
	if (impact_gov_weight(IMP_LR_RES)       != 7u) return 5;
	if (impact_gov_weight(99u)              != 7u) return 6;

	if (impact_mem_prio(IMP_MEM_LOSSLESS) != 10u) return 7;
	if (impact_mem_prio(IMP_LR_DEC)       != 55u) return 8;
	if (impact_mem_prio(IMP_LR_FXRES) >= impact_mem_prio(IMP_LR_TFILT)) return 9;
	if (impact_mem_prio(IMP_LR_TFILT) >= impact_mem_prio(IMP_LR_RES))   return 10;
	if (impact_mem_prio(IMP_LR_RES)   >= impact_mem_prio(IMP_MEM_MIP_VIS)) return 11;
	if (impact_mem_prio(IMP_MEM_MIP_VIS) != IMP_MEM_PRIO_EMERGENCY_KEEP) return 12;
	if (impact_mem_prio(99u)             != IMP_MEM_PRIO_EMERGENCY_KEEP) return 13;

	printf("PASS impact_table\n");
	return 0;
}
`

func TestImpactTableInvariants(t *testing.T) {
	gcc, err := exec.LookPath("gcc")
	if err != nil {
		t.Skip("gcc not in PATH")
	}
	dir := t.TempDir()
	src := filepath.Join(dir, "driver.c")
	exe := filepath.Join(dir, "driver")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	if err := os.WriteFile(src, []byte(impactTableDriver), 0644); err != nil {
		t.Fatal(err)
	}
	repoSrc := filepath.Join("..", "..", "src")
	cmd := exec.Command(gcc, "-O2", "-Wall", "-Wextra", "-Werror", "-I", repoSrc, src, "-o", exe)
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("compile failed: %v\n%s", err, out)
	}
	if out, err := exec.Command(exe).CombinedOutput(); err != nil {
		t.Fatalf("driver failed: %v\n%s", err, out)
	}
}
