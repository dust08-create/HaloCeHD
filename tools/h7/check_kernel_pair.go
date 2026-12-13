package main

import (
	"context"
	"fmt"
	"strconv"
	"strings"
	"time"
)

// kernel-pair (#806 S1, D-arch-296, D-arch-299, D-arch-305): the kernel the image carries is the pinned one. For every built flavour it
// reads back from the built file: the section H7KRNL exists, is appended after the cave, has flags 0 (not preloaded, not writable, not
// executable: it costs no RAM at start), and its raw bytes are the pinned size and SHA-256 (src/recipe/kernel.tsv); a dev build also
// has the pin compiled into its cave (-DKS_SIZE / -DKS_H0..7 of the reader). No kernel bytes may be tracked in git (public repository).
// With a pin and no kernel bytes on the machine nothing can be said: TOOL (exit 4), never a pass. With no pin the check has nothing to judge.

func init() {
	registerCheck(&Check{
		ID:     "kernel-pair",
		Short:  "every flavour carries the pinned kernel (src/recipe/kernel.tsv) as the non-preloaded section H7KRNL; no kernel bytes are tracked in git",
		Rule:   "D-arch-296, D-arch-299, D-arch-305 (#806)",
		Inputs: []string{"src/**", "tools/h7/**"},
		Needs:  "build",
		Budget: 20 * time.Second,
		Run:    checkKernelPair,
	})
}

func checkKernelPair(ctx context.Context, e *Env) ([]Finding, error) {
	st, err := needStage(e)
	if err != nil {
		return nil, err
	}
	b, err := e.Read(ctx, kernelPinFile)
	if err != nil {
		if e.Mode == ModeGate {
			e.Note("kernel-pair", "no kernel is pinned (%s does not exist at HEAD)", kernelPinFile)
			return nil, nil
		}
		e.Note("kernel-pair", "no kernel is pinned (%s does not exist)", kernelPinFile)
		return nil, nil
	}
	pin, err := parseKernelPin(string(b))
	if err != nil {
		return []Finding{{File: kernelPinFile, Rule: "kernel-pair", Msg: err.Error(), Fix: "the pin is `size` and `sha256` rows, tab separated, under the header `# key<TAB>value`"}}, nil
	}
	_, from, err := pin.findBytes()
	if err != nil {
		return nil, err
	}
	var out []Finding
	bad := func(msg, fix string) { out = append(out, Finding{File: kernelPinFile, Rule: "kernel-pair", Msg: msg, Fix: fix}) }
	for _, fb := range st.Head {
		if fb.Err != nil || fb.A == nil {
			continue // the build check says why
		}
		if fb.sp != nil && fb.sp.kern == nil {
			bad(fb.Name+" was built without the kernel pin (--no-kernel)", "build without --no-kernel: every flavour carries the pinned kernel")
			continue
		}
		sec, err := findKernelSection(fb.A.Xbe)
		if err != nil {
			return nil, err
		}
		switch {
		case sec == nil:
			bad(fb.Name+": the image has no section "+kernelSecName, "h7 build adds it from the pin (tools/h7/kernel.go addKernel); is the build cache stale? H7_CACHE=off")
			continue
		case sec.Flags != kernelSecFlags:
			bad(fmt.Sprintf("%s: section %s has flags 0x%x, not 0 (it must not be preloaded, writable or executable)", fb.Name, kernelSecName, sec.Flags), "the kernel is data: addKernel passes flags 0 (D-arch-299)")
		case sec.VA < fb.A.VA+fb.A.CaveRS:
			bad(fmt.Sprintf("%s: section %s starts at 0x%x, inside the cave (0x%x..0x%x)", fb.Name, kernelSecName, sec.VA, fb.A.VA, fb.A.VA+fb.A.CaveRS), "the section is appended after the cave (D-arch-299)")
		}
		raw, err := sec.bytes(fb.A.Xbe, pin.Size)
		if err != nil {
			bad(fb.Name+": "+err.Error(), "rebuild: h7 build --no-cache")
			continue
		}
		if got := sha256hex(raw); got != pin.SHA {
			bad(fmt.Sprintf("%s: the %s bytes are sha256 %s, the pin is %s", fb.Name, kernelSecName, short(got), short(pin.SHA)), "the section must hold the pinned kernel byte for byte (h7 kernel FILE, then h7 build --no-cache)")
		}
		if fb.sp != nil && contains(fb.sp.fl.CDefines, "TELEM") {
			for _, d := range pin.defines() {
				if !contains(fb.sp.defines, d) {
					bad(fb.Name+": the cave is built without -D"+d, "the dev reader checks against the pin (src/dev/kread.c): tools/h7/build.go resolve adds pin.defines()")
					break
				}
			}
		}
		e.Note("kernel-pair", "%s: section %s at 0x%x, raw 0x%x (%d B, %d pages), flags 0x%x, sha256 %s = the pin", fb.Name, kernelSecName, sec.VA, sec.Raw, sec.RawSz, (sec.VS+0xFFF)/0x1000, sec.Flags, short(pin.SHA))
	}
	// no kernel bytes in git: any tracked file of the pinned size that hashes to the pin
	ls, err := e.Git(ctx, "ls-tree", "-r", "-l", "HEAD")
	if err != nil {
		return nil, err
	}
	for _, l := range strings.Split(string(ls), "\n") {
		meta, path, ok := strings.Cut(l, "\t")
		if !ok {
			continue
		}
		f := strings.Fields(meta)
		if len(f) < 4 {
			continue
		}
		if n, err := strconv.ParseInt(f[3], 10, 64); err != nil || n != pin.Size {
			continue
		}
		blob, err := e.Git(ctx, "cat-file", "blob", f[2])
		if err == nil && pin.matches(blob) {
			out = append(out, Finding{File: path, Rule: "kernel-pair", Msg: "the pinned kernel's bytes are tracked in git", Fix: "git rm the file: the kernel stays local (public repository, D-arch-296); h7 kernel FILE stores it"})
		}
	}
	e.Note("kernel-pair", "the pinned kernel (%d B) is available at %s", pin.Size, from)
	return out, nil
}
