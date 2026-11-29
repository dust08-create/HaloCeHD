# Design invariants

Standing project-wide rules; module-specific rules live in the owning module document.
The detailed new-code contracts and existing gate limits are in [ARCHITECTURE](ARCHITECTURE.md); the working loop is in [PROCESS](PROCESS.md).
An ID names the owner decision a rule comes from.

- Shed only contrast/distance-eligible work; pull a lever only on predicted and then measured savings, with low-resolution FX before main resolution. [no check yet]
- Cached artifacts are written only at load/pause; failed validation rebuilds an item rather than disabling it for the session. [no check yet]
- Precompute and cache within the memory budget, targeting 64 MB; measure CPU/GPU trade-offs before acceptance. [no check yet]
- Measure costs at runtime across supported clocks; stock hardware is the floor and faster hardware converts headroom into quality. [no check yet]
- Validate performance at emulated stock CPU (g_slow_pm 1910), across CPU-bound and GPU-bound scenes and a 60 fps target with headroom, plus at least one overclocked configuration. [no check yet]
- Verify changes to rendered output on hardware with inspected captures and performance evidence before merge. [no check yet]
- Every GPU-state mutation uses gown_begin/end and exact touched classes; raw pushes use gown_report/rawok, never inside D3D draws; regions do not nest, D3D calls do not enter push groups, Clear rects clamp, and generation bumps invalidate replay. [no check yet]
- Add every new GPU path to the GPU ownership inventory and validate CHECK mode on hardware. [no check yet]
- D-arch-2: organize code by responsibility, assign each source file one module owner, and declare module interactions in its living document. [check: gate codemap, gate/crates/codemap/src/check.rs]
- D-arch-4: new code follows the layer, type, lifetime, SIMD and measured-budget contracts in ARCHITECTURE; partial gates do not waive the remaining obligations. [check: gate rules, gate/crates/ctx/src/rules.rs]
- D-proc-9 / D-proc-10: before implementing a new technique, review its design, stock/mod reuse inventory and a cost estimate against the incumbent; stop only if the estimate is wildly off, otherwise build the cheapest hardware-testable version and decide on hardware. [no check yet]
- D-proc-26: the owner judges visual technique choices on hardware, by playing a build with a labelled mode switch. [no check yet]
- D-proc-22: inspect a debug view or counter demonstrating the intended module outcome before marking a change verified. [no check yet]
- D-proc-24: probe new console sequences with inspected before/after captures and validate comparison automation with a base-versus-base control. [no check yet]
- D-proc-25: use a test scene that visibly contains the effect and invalidate comparisons when toggling the effect changes no pixels. [no check yet]
- D-proc-70: hot paths in tests and tools are written in C; a Python emulator hook over a hot or unbounded range fails the gate unless it goes through `tests/uc_native.py` or is allowlisted with a reason. [check: gate/crates/archcheck/src/hotpath.rs]
- D-proc-81: host tooling is written in Rust under gate/ and console code in C or assembly; an added file outside Rust, C/asm or data fails the gate (any `.py*`, shell or other script, any other language), existing host scripts only shrink (no added line in a shell file, Makefile, justfile, CMake file, package.json script or YAML run value; no Python growth), and gate/python_baseline.txt only shrinks. [check: gate lang, gate/crates/gate/src/lang.rs]
- Implement and merge work only within the owner-authorized focus. [no check yet]
