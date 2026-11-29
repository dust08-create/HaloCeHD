# gate

Decide whether a change may merge: architecture compliance on the changed code, every check a child process, one table, a 10 min wall (`gate/crates/gate`, D-proc-86). Generate and check the code map in the same process family, with the bytes the Python generator produced (`gate/crates/codemap`).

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

- D-proc-78 / D-proc-86: the gate checks architecture compliance on the changed code within a 10 min wall (D-proc-86, was 20 min); behaviour is proven on hardware. [check: gate wall limit]
- D-proc-79: the gate is Rust, nothing bypasses the borrow checker (`forbid(unsafe_code)`, clippy pedantic). [check: gate selfcheck]
- D-proc-86: no language rules for host tooling (D-proc-81 / D-proc-82 / D-proc-85 are superseded); console code is C/asm; the objective is to find and reduce process bottlenecks. The context tools (#63 063a) are `gate map`, `gate pack`, `gate ask`, `gate commentdiff`, `gate rules` and `gate paint` (gate/crates/ctx). [check: gate wall limit]
- D-arch-2: every source file has one module owner and the code map stays fresh. [check: gate codemap]
More: [All module rules](../../../docs/modules/gate.md).

## Mechanical flags

None at the recorded thresholds.

## Technique

```text
  Shared helpers; no independent pipeline.
```

Facts are conservative static candidates; unknown means unresolved.
