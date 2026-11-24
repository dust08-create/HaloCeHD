# Design invariants

Standing project-wide rules; module-specific rules live in the owning module document.
The detailed new-code contracts and existing gate limits are in [ARCHITECTURE](ARCHITECTURE.md).

- Shed only contrast/distance-eligible work; pull a lever only on predicted and then measured savings, with low-resolution FX before main resolution. [no check yet]
- Cached artifacts are written only at load/pause; failed validation rebuilds an item rather than disabling it for the session. [no check yet]
- Precompute and cache within the memory budget, targeting 64 MB; measure CPU/GPU trade-offs before acceptance. [no check yet]
- Measure costs at runtime across supported clocks; stock hardware is the floor and faster hardware converts headroom into quality. [no check yet]
- Validate performance at emulated stock CPU (g_slow_pm 1910), across CPU-bound and GPU-bound scenes and a 60 fps target with headroom, plus at least one overclocked configuration. [no check yet]
- Verify changes to rendered output on hardware with inspected captures and performance evidence before merge. [no check yet]
- Every GPU-state mutation uses gown_begin/end and exact touched classes; raw pushes use gown_report/rawok, never inside D3D draws; regions do not nest, D3D calls do not enter push groups, Clear rects clamp, and generation bumps invalidate replay. [no check yet]
- Add every new GPU path to the GPU ownership inventory and validate CHECK mode on hardware. [no check yet]
- Organize code by responsibility, assign each source file one module owner, and declare module interactions in its living document. [no check yet]
- New code follows the layer, type, lifetime, SIMD and measured-budget contracts in ARCHITECTURE; partial gates do not waive the remaining obligations. [no check yet]
- Before implementing a new technique, review its design, stock/mod reuse inventory, incumbent cost comparison and kill criteria. [no check yet]
- The owner judges visual technique choices on hardware. [no check yet]
- Inspect a debug view or counter demonstrating the intended module outcome before marking a change verified. [no check yet]
- Probe new console sequences with inspected before/after captures and validate comparison automation with a base-versus-base control. [no check yet]
- Use a test scene that visibly contains the effect and invalidate comparisons when toggling the effect changes no pixels. [no check yet]
- Implement and merge work only within the owner-authorized focus. [no check yet]
