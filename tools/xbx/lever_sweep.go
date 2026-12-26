package main

import (
	"fmt"
	"strings"
)

type leverRungSpec struct {
	Rung  int
	Label string
	Role  string // "enhance", "baseline", "degrade"
}

type leverSweepSpec struct {
	Lever         string
	LeverID       uint32
	Axis          string // "gpu", "cpu", "cpu+gpu"
	Adds          string // "", "gpu", "cpu"
	BaselineLabel string
	Rungs         []leverRungSpec
}

type LeverSweepRung struct {
	Rung       int     `json:"rung"`
	Label      string  `json:"label"`
	Role       string  `json:"role"`
	CPUMS      float64 `json:"cpu_ms"`
	GPUMS      float64 `json:"gpu_ms"`
	MedianMS   float64 `json:"median_ms"`
	DeltaCPUMS float64 `json:"delta_cpu_ms,omitempty"`
	DeltaGPUMS float64 `json:"delta_gpu_ms,omitempty"`
	DeltaMS    float64 `json:"delta_ms,omitempty"`
}

type LeverSweepResult struct {
	Lever         string           `json:"lever"`
	Scene         string           `json:"scene"`
	Axis          string           `json:"axis"`
	Adds          string           `json:"adds,omitempty"`
	BaselineLabel string           `json:"baseline_label"`
	BaselineMS    float64          `json:"baseline_ms"`
	BaselineCPUMS float64          `json:"baseline_cpu_ms"`
	BaselineGPUMS float64          `json:"baseline_gpu_ms"`
	NoiseMS       float64          `json:"noise_ms"`
	Rungs         []LeverSweepRung `json:"rungs"`
	OK            bool             `json:"ok"`
	Failures      []string         `json:"failures,omitempty"`
}

var leverSweepSpecs = map[string]leverSweepSpec{
	"GL_TFILT": {Lever: "GL_TFILT", LeverID: 3, Axis: "gpu", BaselineLabel: "stock_tri", Rungs: []leverRungSpec{
		{0, "AF8X", "enhance"}, {2, "AF2X", "enhance"}, {3, "TRI", "baseline"},
		{4, "TRI+0.5", "degrade"}, {5, "TRI+1.0", "degrade"},
	}},
	"GL_RAD":  {Lever: "GL_RAD", LeverID: 2, Axis: "gpu", BaselineLabel: "stock_rad", Rungs: []leverRungSpec{{0, "STOCK", "baseline"}, {2, "RAD_2", "degrade"}, {4, "RAD_4", "degrade"}}},
	"GL_DEC":  {Lever: "GL_DEC", LeverID: 4, Axis: "gpu", BaselineLabel: "stock_dec", Rungs: []leverRungSpec{{0, "STOCK", "baseline"}, {2, "DEC_2", "degrade"}, {4, "DEC_4", "degrade"}}},
	"GL_SHD":  {Lever: "GL_SHD", LeverID: 6, Axis: "gpu", BaselineLabel: "stock_odt", Rungs: []leverRungSpec{{0, "STOCK", "baseline"}, {2, "ODT_2", "degrade"}, {4, "ODT_4", "degrade"}}},
	"GL_WLDN": {Lever: "GL_WLDN", LeverID: 7, Axis: "gpu", BaselineLabel: "stock_p4", Rungs: []leverRungSpec{{0, "STOCK", "baseline"}, {1, "FLAT_P4", "degrade"}}},
	"GL_LTRI": {Lever: "GL_LTRI", LeverID: 1, Axis: "cpu", Adds: "gpu", BaselineLabel: "stock_ltri", Rungs: []leverRungSpec{{0, "STOCK", "baseline"}, {1, "LTRI_1", "degrade"}, {2, "LTRI_2", "degrade"}}},
	"CL_PTL":  {Lever: "CL_PTL", LeverID: 0x81, Axis: "cpu", BaselineLabel: "stock_ptl", Rungs: []leverRungSpec{{0, "STOCK", "baseline"}, {2, "PTL_2", "degrade"}, {4, "PTL_4", "degrade"}}},
}

func evalLeverSweep(res *LeverSweepResult) []string {
	var fails []string
	tolBase, tolDeg, tolMono := max(res.NoiseMS, 0.25), max(res.NoiseMS, 0.15), max(res.NoiseMS, 0.25)
	axisVal := func(r LeverSweepRung) (float64, float64) {
		switch res.Axis {
		case "gpu":
			return r.GPUMS, res.BaselineGPUMS
		case "cpu":
			return r.CPUMS, res.BaselineCPUMS
		default:
			return r.MedianMS, res.BaselineMS
		}
	}
	haveBase, haveDeg, prevDeg, deepestDeg, baseRef := false, false, 0.0, 0.0, 0.0
	for i := range res.Rungs {
		r := &res.Rungs[i]
		r.DeltaMS = r.MedianMS - res.BaselineMS
		r.DeltaCPUMS = r.CPUMS - res.BaselineCPUMS
		r.DeltaGPUMS = r.GPUMS - res.BaselineGPUMS
		v, b := axisVal(*r)
		baseRef = b
		switch r.Role {
		case "baseline":
			haveBase = true
			if v <= 0 {
				fails = append(fails, fmt.Sprintf("%s baseline unmeasured", r.Label))
			} else if v-b > tolBase {
				fails = append(fails, fmt.Sprintf("%s baseline parity +%.2fms > %.2fms", r.Label, v-b, tolBase))
			}
		case "degrade":
			if v <= 0 {
				fails = append(fails, fmt.Sprintf("%s degrade unmeasured", r.Label))
			} else if v-b > tolDeg {
				fails = append(fails, fmt.Sprintf("%s degrade slower than baseline +%.2fms > %.2fms", r.Label, v-b, tolDeg))
			}
			if haveDeg && v > prevDeg+tolMono {
				fails = append(fails, fmt.Sprintf("%s non-monotonic %.2fms > %.2fms+%.2fms", r.Label, v, prevDeg, tolMono))
			}
			haveDeg, prevDeg, deepestDeg = true, v, v
		case "enhance":
			if v <= 0 {
				fails = append(fails, fmt.Sprintf("%s unmeasured", r.Label))
			}
		}
		if strings.TrimSpace(res.Adds) == "" && (r.Role == "baseline" || r.Role == "degrade") {
			if res.Axis == "gpu" && r.DeltaCPUMS > tolBase {
				fails = append(fails, fmt.Sprintf("%s cross-axis CPU +%.2fms > %.2fms", r.Label, r.DeltaCPUMS, tolBase))
			} else if res.Axis == "cpu" && r.DeltaGPUMS > tolBase {
				fails = append(fails, fmt.Sprintf("%s cross-axis GPU +%.2fms > %.2fms", r.Label, r.DeltaGPUMS, tolBase))
			}
		}
	}
	if !haveBase {
		fails = append(fails, "missing required baseline rung")
	}
	if !haveDeg {
		fails = append(fails, "missing required degrade rung")
	} else if deepestDeg >= baseRef {
		fails = append(fails, fmt.Sprintf("deepest degrade %.2fms >= baseline %.2fms (no-op)", deepestDeg, baseRef))
	}
	res.Failures = fails
	res.OK = len(fails) == 0 && res.BaselineMS > 0 && len(res.Rungs) >= 2
	return fails
}

func runLeverSweeps(names xss, sceneName string, sample func() (benchMetrics, error), poke func(sym string, v uint32) error, origGovEn uint32) ([]LeverSweepResult, bool, error) {
	defer func() { _ = poke("gov_sweep_lever", 255); _ = poke("g_gov_en", origGovEn) }()
	var out []LeverSweepResult
	allOK := true
	for _, raw := range names {
		key := strings.ToUpper(strings.TrimSpace(raw))
		spec, ok := leverSweepSpecs[key]
		if !ok {
			return nil, false, fmt.Errorf("unknown --lever-sweep lever %q", raw)
		}
		if err := poke("g_gov_en", 0); err != nil {
			return nil, false, err
		}
		if err := poke("gov_sweep_lever", 255); err != nil {
			return nil, false, err
		}
		if key == "GL_TFILT" {
			_ = poke("set_tfilt", 0)
			_ = poke("set_aniso", 0)
		}
		base, err := sample()
		if err != nil {
			return nil, false, err
		}
		res := LeverSweepResult{
			Lever: spec.Lever, Scene: sceneName, Axis: spec.Axis, Adds: spec.Adds,
			BaselineLabel: spec.BaselineLabel, BaselineMS: base.MedianMS,
			BaselineCPUMS: base.CPUMedianMS, BaselineGPUMS: base.GPUMedianMS, NoiseMS: base.NoiseMS,
		}
		if err := poke("g_gov_en", 1); err != nil {
			return nil, false, err
		}
		if err := poke("gov_sweep_lever", spec.LeverID); err != nil {
			return nil, false, err
		}
		for _, rs := range spec.Rungs {
			if err := poke("gov_sweep_rung", uint32(rs.Rung)); err != nil {
				return nil, false, err
			}
			m, err := sample()
			if err != nil {
				return nil, false, err
			}
			res.Rungs = append(res.Rungs, LeverSweepRung{
				Rung: rs.Rung, Label: rs.Label, Role: rs.Role,
				CPUMS: m.CPUMedianMS, GPUMS: m.GPUMedianMS, MedianMS: m.MedianMS,
			})
		}
		evalLeverSweep(&res)
		if !res.OK {
			allOK = false
		}
		out = append(out, res)
	}
	return out, allOK, nil
}
