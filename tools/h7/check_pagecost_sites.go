package main

import (
	"regexp"
	"sort"
	"strconv"
	"strings"
)

// The allocation sites of the built release image (#808): every function of the C module, and every asm label of the
// cave, that calls OR jumps to (a tail call: -O2 turns `return se_kalloc(n)` into a jmp) an allocator of
// tools/h7/data/allocators.tsv: through a kernel import slot (`call *0x1d6728`), to a function the list names
// (se_kalloc, fb_pool_alloc, ...), to a stock game function by address (the `addr` rows), or a kernel export by ordinal
// (kx_export) with an allocator ordinal as an immediate within the four instructions before. The functions the list
// names are the wrappers themselves: their callers are the sites. Read from the objdump of the linked C module and from
// the nasm listing of the cave, never from a hand list.
//
// The size of each call is read from the build too: the immediate of the last push (or of a move to (%esp)) before the
// call, the first argument of a stdcall or cdecl allocator. A call whose size is not an immediate is marked unknown.
//
// Indirect calls and jumps (through a register or memory) cannot be followed: they are counted per function, and the
// check fails on growth against main (pcIndirectJudge).

var (
	pcFnHead   = regexp.MustCompile(`^[0-9a-f]+ <([^>]+)>:$`)
	pcJmpSlot  = regexp.MustCompile(`\b(?:call|jmp)\s+\*0x([0-9a-f]+)\s*$`)
	pcJmpTo    = regexp.MustCompile(`\b(?:call|jmp)\s+([0-9a-f]+)(?:\s+<([^>]*)>)?\s*$`)
	pcJmpInd   = regexp.MustCompile(`\b(?:call|jmp)\s+\*`)
	pcImm      = regexp.MustCompile(`\$0x([0-9a-f]+)`)
	pcPushImm  = regexp.MustCompile(`\bpush\s+\$0x([0-9a-f]+)\s*$`)
	pcMovEsp   = regexp.MustCompile(`\bmov[l]?\s+(?:\$0x([0-9a-f]+)|[^,]+),\(%esp\)\s*$`)
	pcClone    = regexp.MustCompile(`(\.(constprop|isra|part|cold|lto_priv)\.\d+)+$`)
	pcOffName  = regexp.MustCompile(`\+0x[0-9a-f]+$`)
	pcAsmReg32 = regexp.MustCompile(`(?i)^(eax|ebx|ecx|edx|esi|edi|ebp|esp)$`)
)

// pcCallSize is the first argument of one allocator call.
type pcCallSize struct {
	Imm   int64
	Known bool
}

// pcSite is one function that allocates.
type pcSite struct {
	Why   string
	Sizes []pcCallSize
}

// pcSizeBefore reads the first argument from the instructions before a call (the last push, or a move to (%esp)).
func pcSizeBefore(recent []string) pcCallSize {
	for i := len(recent) - 1; i >= 0; i-- {
		ln := recent[i]
		if m := pcPushImm.FindStringSubmatch(ln); m != nil {
			v, _ := strconv.ParseInt(m[1], 16, 64)
			return pcCallSize{v, true}
		}
		if strings.Contains(ln, "push ") {
			return pcCallSize{}
		}
		if m := pcMovEsp.FindStringSubmatch(ln); m != nil {
			if m[1] == "" {
				return pcCallSize{}
			}
			v, _ := strconv.ParseInt(m[1], 16, 64)
			return pcCallSize{v, true}
		}
	}
	return pcCallSize{}
}

// pcSitesC scans `objdump -d --no-show-raw-insn` text: the sites, and the indirect call/jump count per function.
func pcSitesC(dis string, l *allocList) (sites map[string]*pcSite, indirect map[string]int) {
	sites, indirect = map[string]*pcSite{}, map[string]int{}
	cur := ""
	var recent []string
	for _, ln := range strings.Split(strings.ReplaceAll(dis, "\r\n", "\n"), "\n") {
		if m := pcFnHead.FindStringSubmatch(ln); m != nil {
			cur = pcClone.ReplaceAllString(m[1], "")
			recent = recent[:0]
			continue
		}
		if cur == "" || !strings.Contains(ln, ":\t") {
			continue
		}
		_, isWrapper := l.names[cur]
		hit := func(why string, size bool) {
			if isWrapper {
				return
			}
			s := sites[cur]
			if s == nil {
				s = &pcSite{Why: why}
				sites[cur] = s
			}
			if size {
				s.Sizes = append(s.Sizes, pcSizeBefore(recent))
			}
		}
		switch {
		case pcJmpSlot.MatchString(ln):
			m := pcJmpSlot.FindStringSubmatch(ln)
			v, _ := strconv.ParseUint(m[1], 16, 64)
			if r, ok := l.slotVals[v]; ok {
				hit("slot 0x"+m[1]+" ("+r.What+")", true)
			} else {
				indirect[cur]++
			}
		case pcJmpInd.MatchString(ln):
			indirect[cur]++
		default:
			m := pcJmpTo.FindStringSubmatch(ln)
			if m == nil {
				break
			}
			addr, _ := strconv.ParseUint(m[1], 16, 64)
			callee := pcClone.ReplaceAllString(m[2], "")
			if r, ok := l.addrVals[addr]; ok {
				hit("address 0x"+m[1]+" ("+r.What+")", true)
			} else if pcOffName.MatchString(callee) || callee == cur {
				// a jump inside the function
			} else if r, ok := l.names[callee]; ok {
				hit("calls "+callee+" ("+r.Class+")", true)
			} else if l.ordcalls[callee] {
				for _, p := range recent {
					for _, im := range pcImm.FindAllStringSubmatch(p, -1) {
						v, _ := strconv.ParseUint(im[1], 16, 64)
						if r, ok := l.ordVals[v]; ok {
							hit("ordinal "+strconv.FormatUint(v, 10)+" ("+r.What+")", false)
						}
					}
				}
			}
		}
		recent = append(recent, ln)
		if len(recent) > 10 {
			recent = recent[1:]
		}
	}
	return sites, indirect
}

// pcAsmPushImm reads the immediate of a `push imm` from the bytes of the listing: 68 imm32, 6A imm8.
func pcAsmPushImm(hex string) (pcCallSize, bool) {
	hex = strings.ToLower(strings.TrimSpace(hex))
	b := make([]byte, 0, len(hex)/2)
	for i := 0; i+1 < len(hex); i += 2 {
		v, err := strconv.ParseUint(hex[i:i+2], 16, 8)
		if err != nil {
			return pcCallSize{}, false
		}
		b = append(b, byte(v))
	}
	switch {
	case len(b) == 5 && b[0] == 0x68:
		return pcCallSize{int64(uint32(b[1]) | uint32(b[2])<<8 | uint32(b[3])<<16 | uint32(b[4])<<24), true}, true
	case len(b) == 2 && b[0] == 0x6a:
		return pcCallSize{int64(int8(b[1])), true}, true
	}
	return pcCallSize{}, false
}

// pcSitesAsm scans the cave listing (`va<TAB>hex<TAB>source`) against the labels of the map: a function is an asm label
// ("asm:<label>") whose `call` or `jmp` goes to an allocator: a listed function (`OCC_<name>` too), the `ptr_<Export>`
// pointer of a kernel allocator, a kernel import slot or a stock function address as a number. Other calls and jumps
// through a register or memory are counted per label.
func pcSitesAsm(simd, mapText string, org, end int64, l *allocList) (sites map[string]*pcSite, indirect map[string]int) {
	labels, _ := dcAsmLabels(mapText, org, end)
	type lab struct {
		a    int64
		name string
	}
	var ls []lab
	for n, a := range labels {
		ls = append(ls, lab{a, n})
	}
	sort.Slice(ls, func(i, j int) bool { return ls[i].a < ls[j].a || ls[i].a == ls[j].a && ls[i].name < ls[j].name })
	sites, indirect = map[string]*pcSite{}, map[string]int{}
	curLab := -1
	var recent []string // the hex of the previous instructions of this label
	for _, ln := range strings.Split(simd, "\n") {
		f := strings.SplitN(ln, "\t", 3)
		if len(f) != 3 {
			continue
		}
		va, err := strconv.ParseInt(f[0], 16, 64)
		if err != nil {
			continue
		}
		i := sort.Search(len(ls), func(i int) bool { return ls[i].a > va }) - 1
		if i < 0 {
			continue
		}
		if i != curLab {
			curLab, recent = i, recent[:0]
		}
		src := dcAsmMarker.ReplaceAllString(strings.TrimSpace(f[2]), "")
		src, _, _ = strings.Cut(src, ";")
		src = strings.TrimSpace(dcAsmLabel.ReplaceAllString(src, ""))
		hexb := strings.TrimSpace(f[1])
		recent = append(recent, hexb)
		if len(recent) > 10 {
			recent = recent[1:]
		}
		w := strings.Fields(src)
		if len(w) < 2 || (strings.ToLower(w[0]) != "call" && strings.ToLower(w[0]) != "jmp") {
			continue
		}
		name := "asm:" + ls[i].name
		if _, isWrapper := l.names[ls[i].name]; isWrapper {
			continue
		}
		operand := strings.TrimSpace(strings.TrimPrefix(src, w[0]))
		operand = strings.TrimSpace(strings.TrimPrefix(strings.TrimPrefix(operand, "near"), "short"))
		why := ""
		if v, ok := allocNumval(strings.Trim(operand, "[] ")); ok {
			if r, ok := l.addrVals[v]; ok && !strings.Contains(operand, "[") {
				why = "address 0x" + strconv.FormatUint(v, 16) + " (" + r.What + ")"
			} else if r, ok := l.slotVals[v]; ok {
				why = "slot 0x" + strconv.FormatUint(v, 16) + " (" + r.What + ")"
			}
		}
		if why == "" {
			for _, id := range dcAsmIdent.FindAllString(operand, -1) {
				id = strings.TrimPrefix(id, "OCC_")
				if r, ok := l.names[id]; ok {
					why = "names " + id + " (" + r.Class + ")"
				} else if x, ok := strings.CutPrefix(id, "ptr_"); ok {
					if r, ok := l.names[x]; ok && r.Class == "kernel" {
						why = "pointer " + id + " (" + r.What + ")"
					}
				}
			}
		}
		if why == "" {
			if strings.Contains(operand, "[") || pcAsmReg32.MatchString(operand) {
				indirect[name]++
			}
			continue
		}
		s := sites[name]
		if s == nil {
			s = &pcSite{Why: why}
			sites[name] = s
		}
		sz := pcCallSize{}
		for k := len(recent) - 2; k >= 0; k-- { // the last push before this instruction
			if c, ok := pcAsmPushImm(strings.ReplaceAll(recent[k], " ", "")); ok {
				sz = c
				break
			}
			if h := strings.ToLower(strings.ReplaceAll(recent[k], " ", "")); len(h) == 2 && h[0] == '5' && h[1] < '8' {
				break // push r32
			}
		}
		s.Sizes = append(s.Sizes, sz)
	}
	return sites, indirect
}
