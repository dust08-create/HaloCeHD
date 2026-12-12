//go:build e2e

package main

// fullE2E: `go test -tags e2e ./tools/h7/` runs the whole git matrix (every fault, every refusal, the merge conflict, wt, every
// baseline case). The default run keeps the merge-result test (a gate run with a FAIL and its stamp) and the baseline loophole, so
// that it stays under 20 s even on a loaded machine (each fixture run is a dozen git processes, and a spawn is slow).
const fullE2E = true
