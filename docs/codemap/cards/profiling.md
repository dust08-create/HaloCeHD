# profiling

Own every timer, counter and meter of the product (D-arch-86, #317): each quantity is measured once, in one place, and every reader (governor, stats overlay, telemetry record, measure jobs) reads that one value. Feature code places one-line site macros and never touches a counter.

State: default-on in release. verification not recorded.
Release cave: <span title="3 bytes">3 B</span> (includes alignment).

## Routines

- `pf_now` — pf_now: reads the low part of the processor clock (src/pf.h:32)
- `pf_lf_enter` — pf_lf_enter: counts every call of a hot leaf and starts the clock on one call in eight (src/pf.h:92)
- `pf_lf_leave` — pf_lf_leave: books the cycles of a timed leaf call (src/pf.h:99)
- `pf_rg_enter` — pf_rg_enter: opens an exclusive timing region and pauses the one that was open (src/pf.h:70)
- `pf_rg_leave` — pf_rg_leave: closes an exclusive timing region and resumes its parent (src/pf.h:77)
- `pf_sp_leave` — pf_sp_leave: books a finished span&#x27;s cycles and one event to its quantity (src/pf.h:62)
- `pf_to_us` — pf_to_us: converts processor cycles to microseconds with the measured clock rate, never an assumed one (src/pf.h:46)
- `rt_tsc` — rt_tsc: reads the region timing clock, applying the requested development speed simulation before the measurement point (src/pf.h:242)
- `gpu_wait_clock` — gpu_wait_clock: reads accumulated graphics-wait time for measurements that must separate waiting from useful work (src/pf.h:237)
- `dev_clock` — dev_clock: reads a timing clock with accumulated development overhead removed for game-work measurements (src/pf.h:195)
- `dev_frame` — dev_frame: publishes the latest frame’s development overhead separately from useful game work (src/pf.h:203)
- `dev_begin` — dev_begin: starts accounting for development-only CPU work, excluding waits from the later charge (src/pf.h:160)
- `dev_cond_end` — dev_cond_end: finishes an active development-work measurement and books only busy work so waits are not counted twice (src/pf.h:215)
- `dev_end` — dev_end: finishes an active development-work measurement and books only busy work so waits are not counted twice (src/pf.h:172)
- `hl_leave` — Cleanup of an HL_SCOPE: pops the region when it was opened (src/pf.h:138)
- `s291_leave` — Scope exit: adds the elapsed cycles and one call to the scope counter (src/pf.h:266)
- `s291_memo` — Counts how often a skinned part reuses node compositions already made for the same node block and window (src/pf.h:281)
- `s291_pc` — Population count of a 32-bit word (src/pf.h:277)

## Hooks

| Stock site / function | Our entry | Stock work at this boundary |
|---|---|---|
| none in patch table | — | — |

## Neighbours

Calls: build (6), dev (3).
Called by: culler (10), frame (2), geaa (13), governor (1).

## Buffers and lifetime

- `s291_mod`: <span title="2048 bytes">2 KB</span>; static in the cave
- `s291_x`: <span title="104 bytes">104 B</span>; static in the cave
- `s291_c`: <span title="52 bytes">52 B</span>; static in the cave
- `s291_n`: <span title="52 bytes">52 B</span>; static in the cave
- `cull_time`: <span title="8 bytes">8 B</span>; static in the cave
- `pf_qname`: size unknown; static in the cave
- `s291_mt`: size unknown; static in the cave

## Knobs (source defaults)

No explicit knobs derived.

## Rules and check status

- D-arch-86 (owner 12-02): one profiling module owns all CPU / GPU cost measurement; each quantity is measured once and every reader reads that one value; feature code only places site macros. [check: gate meter, WARN mode until the exception list is empty]
More: [All module rules](../../../docs/modules/profiling.md).

## Mechanical flags

- 2 buffers with unknown size
- 2 rules with no check

## Technique

```text
  Shared helpers; no independent pipeline.
```

Facts are conservative static candidates; unknown means unresolved.
