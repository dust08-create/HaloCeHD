# gate

Decide whether a change may merge: architecture compliance on the changed code, every check a child process, one table, a 20 min wall (`gate/crates/gate`). Generate and check the code map in the same process family, with the bytes the Python generator produced (`gate/crates/codemap`); Keep all host tooling in Rust from here on; console code stays C and assembly (`gate/crates/gate/src/lang.rs`).

State: host-only. verification not recorded.
Release cave: <span title="0 bytes">0 B</span> (includes alignment).

## Routines


## Hooks

| Stock site / function | Our entry | Stock work at this boundary |
|---|---|---|
| none in patch table | — | — |

## Neighbours

Calls: no observed cross-module calls.
Called by: no observed cross-module calls.

## Buffers and lifetime

No indexed buffers.

## Knobs (source defaults)

No explicit knobs derived.

## Rules and check status

- D-proc-78: the gate checks architecture compliance on the changed code within a 20 min wall; behaviour is proven on hardware. [check: gate wall limit]
- D-proc-79: the gate is Rust, no new Python, nothing bypasses the borrow checker (`forbid(unsafe_code)`, clippy pedantic). [check: gate selfcheck]
- D-proc-81: host tooling is Rust, console code is C or assembly; no new Python or host script, host scripts (Python, shell, Makefiles, CI run values) only shrink, the Python baseline only shrinks. [check: gate lang]
- D-arch-2: every source file has one module owner and the code map stays fresh. [check: gate codemap]
More: [All module rules](../../../docs/modules/gate.md).

## Mechanical flags

None at the recorded thresholds.

## Technique

```text
  Shared helpers; no independent pipeline.
```

Facts are conservative static candidates; unknown means unresolved.
