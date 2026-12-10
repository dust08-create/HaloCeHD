# Design invariants

Standing project-wide rules; module-specific rules live in the owning module document.
The detailed new-code contracts and existing gate limits are in [ARCHITECTURE](ARCHITECTURE.md); the working loop is in [PROCESS](PROCESS.md).
An ID names the owner decision a rule comes from.

- Shed only contrast/distance-eligible work; pull a lever only on predicted and then measured savings, with low-resolution FX before main resolution. [no check yet]
- Cached artifacts are written only at load/pause; failed validation rebuilds an item rather than disabling it for the session. [no check yet]
- Precompute and cache within the memory budget, targeting 64 MB; measure CPU/GPU trade-offs before acceptance. [no check yet]
- Measure costs at runtime across supported clocks; stock hardware is the floor and faster hardware converts headroom into quality. [no check yet]
- Validate performance at emulated stock CPU (g_slow_pm 1910), across CPU-bound and GPU-bound scenes and a 60 fps target with headroom, plus at least one overclocked configuration. [check: hardware profile through `xbx telem`; the old tools/measure/stock_profile.py job was archived in #634]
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
- D-proc-86: the gate wall limit is 10 min; no language rules for host tooling; console code is C/asm (supersedes D-proc-81 / D-proc-82 / D-proc-85). [check: gate wall limit, gate/crates/gate/src/main.rs]
- Implement and merge work only within the owner-authorized focus. [no check yet]
- D-arch-119 (owner 12-05, #55): the asm port covers the dev, playtest and stock-thunk asm too, ported last. [no check yet]
- D-arch-128 (owner 12-06, #55): delete the dead variables hy_direct, g_hy_exp / g_hy_mark_at, g_hy_ran / g_hy_last, g_vis_force and g_vis_dbg_exp / raw. Quote: "Yes delete dead variables". [no check yet]
- D-arch-129 (owner 12-06, #55): no new standalone asm; new low-level code is C, with inline asm or intrinsics where performance needs it. Quote: "going forward asm should just be through the normal C inline intrinsics for performance optimizations." [check: the asm baseline, gate integ `asm`, D-arch-18]
- D-arch-131 / D-arch-132 (owner 12-06, #434 / #55): code is owned by the right module for each portion, following that module's existing structure: a ported or split piece goes into the existing C module that owns its concern (culler tests in the culler, governor levers via gov.c and lr_tab, always-on optimizations as fixed knobs, settings in ui), not a one-to-one copy of an asm file; a mixed routine is split by owner and each part is metered under its owner. Every slice brief names the owning module(s) and the review checks it. [no check yet]
- D-proc-122 (owner 12-06, #435): compliance is found by tools, not by the owner: an automated audit of every rule (allocation, module ownership, meters, knobs and levers, asm) over all existing C and asm; every finding becomes a ticket or a shrink-only baseline line, and the gate enforces each rule. Existing C that breaks a rule is refactored as part of the migration. [no check yet]
- D-arch-164 / D-arch-166: see [profiling](modules/profiling.md); D-arch-133 to D-arch-135, D-arch-141, D-arch-142 and D-arch-160 to D-arch-163 (allocation, contention, the one allocator): see [memory](modules/memory.md).
- D-arch-13 / D-arch-124 (owner 11-28, reaffirmed 12-09, #707): the XBE image and its caves have no size limit; they grow as features need (some retail Xbox games are almost entirely the .xbe, about 50 MB). The old 0x465000 image end was #150's deploy-safety check, retired by D-arch-124, never a hardware wall. The only real bound is console RAM (the 128 MB budget, see [memory](modules/memory.md)). A cave growth gets one health-check boot, never a refusal. Older docs that state an image-end limit are history. [no check yet]
