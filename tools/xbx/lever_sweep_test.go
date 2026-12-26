package main

import "testing"

func TestEvalLeverSweep(t *testing.T) {
	mk := func(tri, bil05, bil10, cpu05 float64) LeverSweepResult {
		return LeverSweepResult{
			Lever: "GL_TFILT", Scene: "b30_warthog", Axis: "gpu", BaselineLabel: "stock_tri",
			BaselineMS: 30.0, BaselineCPUMS: 10.0, BaselineGPUMS: 28.0, NoiseMS: 0.10,
			Rungs: []LeverSweepRung{
				{0, "AF8X", "enhance", 10.0, 31.2, 31.5, 0, 0, 0},
				{3, "TRI", "baseline", 10.0, tri, 30.1, 0, 0, 0},
				{5, "BIL+0.5", "degrade", cpu05, bil05, 29.5, 0, 0, 0},
				{6, "BIL+1.0", "degrade", 10.0, bil10, 29.1, 0, 0, 0},
			},
		}
	}
	pass := mk(28.1, 27.5, 27.1, 10.0)
	if fails := evalLeverSweep(&pass); !pass.OK || len(fails) != 0 {
		t.Fatalf("expected PASS, got fails=%v", fails)
	}
	reg1374 := mk(28.1, 27.9, 29.3, 10.0)
	if fails := evalLeverSweep(&reg1374); reg1374.OK || len(fails) == 0 {
		t.Fatal("expected #1374 BIL+1.0 regression to FAIL")
	}
	badBase := mk(28.6, 27.5, 27.1, 10.0)
	if fails := evalLeverSweep(&badBase); badBase.OK || len(fails) == 0 {
		t.Fatal("expected baseline parity regression to FAIL")
	}
	badCPU := mk(28.1, 27.5, 27.1, 10.7)
	if fails := evalLeverSweep(&badCPU); badCPU.OK || len(fails) == 0 {
		t.Fatal("expected cross-axis CPU regression to FAIL")
	}
	noop := mk(28.0, 28.0, 28.0, 10.0)
	if fails := evalLeverSweep(&noop); noop.OK || len(fails) == 0 {
		t.Fatal("expected 0.00ms no-op degrade stub to FAIL")
	}
}

func TestRunLeverSweepsPokeSequenceAndRestore(t *testing.T) {
	var pokes []string
	poke := func(sym string, v uint32) error {
		pokes = append(pokes, sym)
		return nil
	}
	vals := []float64{28.0, 31.0, 29.5, 28.0, 27.2, 26.8, 26.5}
	idx := 0
	sample := func() (benchMetrics, error) {
		g := vals[idx]
		idx++
		return benchMetrics{MedianMS: g + 2.0, CPUMedianMS: 10.0, GPUMedianMS: g, NoiseMS: 0.1}, nil
	}
	res, okAll, err := runLeverSweeps(xss{"GL_TFILT"}, "b30_warthog", sample, poke, 1)
	if err != nil || !okAll || len(res) != 1 || !res[0].OK {
		t.Fatalf("runLeverSweeps failed: err=%v okAll=%v res=%+v", err, okAll, res)
	}
	// Verify baseline reset pokes both set_tfilt & set_aniso, and defer restored gov_sweep_lever & g_gov_en
	if len(pokes) < 10 || pokes[0] != "g_gov_en" || pokes[2] != "set_tfilt" || pokes[3] != "set_aniso" ||
		pokes[len(pokes)-2] != "gov_sweep_lever" || pokes[len(pokes)-1] != "g_gov_en" {
		t.Fatalf("unexpected poke sequence: %v", pokes)
	}
}
