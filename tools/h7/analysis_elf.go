package main

import (
	"bytes"
	"crypto/sha256"
	"debug/elf"
	"encoding/binary"
	"encoding/hex"
	"fmt"
	"sort"
	"strings"
)

// The ELF32 reading of the analysis objects (#752, S6 of #734): the per-function byte hashes for dupbin (port of
// git:archive/gate-pre-h7:gate/crates/build/src/elfhash.rs, #121) and the call edges and function symbols for own. The analysis objects are
// compiled with -ffunction-sections and nothing inlined or folded, so every function is one `.text.<name>` section and
// every call is a relocation against the callee (or against the callee's section symbol, for a static function).

const (
	r386PC32  = 2
	r386PLT32 = 4
	r38616    = 20
	r386PC16  = 21
	r3868     = 22
	r386PC8   = 23
)

// elfWidth is the bytes a relocation of i386 type t covers.
func elfWidth(t uint32) int {
	switch t {
	case r38616, r386PC16:
		return 2
	case r3868, r386PC8:
		return 1
	}
	return 4
}

// sectionSymbol is the symbol a discarded input section `.text.foo` / `.data.rel.local.foo` / `.bss.foo.0` held (`foo`),
// "" for a section that names no symbol (`.text`, `.rodata.str1.1`, `.rodata.cst16`). Port of cmod::section_symbol.
func sectionSymbol(section string) string {
	s, ok := strings.CutPrefix(section, ".")
	if !ok {
		return ""
	}
	var rest string
	found := false
	for _, p := range []string{"text.unlikely.", "text.startup.", "text.hot.", "text.exit.", "text.", "rodata.", "data.rel.ro.local.",
		"data.rel.ro.", "data.rel.local.", "data.rel.", "data.", "bss."} {
		if r, ok := strings.CutPrefix(s, p); ok {
			rest, found = r, true
			break
		}
	}
	if !found || rest == "" || isPoolSuffix(rest) {
		return ""
	}
	return rest
}

// isPoolSuffix is `str<digits>[.<digits>...]` or `cst<digits>[...]`: a mergeable constant pool, no symbol.
func isPoolSuffix(x string) bool {
	for _, p := range []string{"str", "cst"} {
		d, ok := strings.CutPrefix(x, p)
		if !ok {
			continue
		}
		parts := strings.Split(d, ".")
		if parts[0] == "" || strings.Trim(parts[0], "0123456789") != "" {
			continue
		}
		good := true
		for _, a := range parts[1:] {
			good = good && strings.Trim(a, "0123456789") == ""
		}
		if good {
			return true
		}
	}
	return false
}

// elfObject is one parsed relocatable object.
type elfObject struct {
	f    *elf.File
	data []byte
	syms []elf.Symbol // index i of the symbol table is syms[i-1] (the null symbol is not listed)
}

func openElf(b []byte) (*elfObject, error) {
	f, err := elf.NewFile(bytes.NewReader(b))
	if err != nil {
		return nil, fmt.Errorf("not a well-formed ELF object: %v", err)
	}
	if f.Machine != elf.EM_386 || f.Class != elf.ELFCLASS32 {
		return nil, fmt.Errorf("unsupported machine %v: only i386 ELF32 objects can be read", f.Machine)
	}
	syms, err := f.Symbols()
	if err != nil && err != elf.ErrNoSymbols {
		return nil, fmt.Errorf("symbol table: %v", err)
	}
	for _, s := range f.Sections {
		if s.Type == elf.SHT_RELA {
			return nil, fmt.Errorf("SHT_RELA relocation section found: only SHT_REL (i386) objects can be read")
		}
	}
	return &elfObject{f: f, data: b, syms: syms}, nil
}

// rel is one entry of a SHT_REL section.
type rel struct {
	at   uint32
	typ  uint32
	symi int
}

func (o *elfObject) rels(target int) ([]rel, error) {
	var out []rel
	for _, r := range o.f.Sections {
		if r.Type != elf.SHT_REL || int(r.Info) != target {
			continue
		}
		d, err := r.Data()
		if err != nil {
			return nil, err
		}
		for i := 0; i+8 <= len(d); i += 8 {
			info := binary.LittleEndian.Uint32(d[i+4:])
			out = append(out, rel{binary.LittleEndian.Uint32(d[i:]), info & 0xff, int(info >> 8)})
		}
	}
	return out, nil
}

func (o *elfObject) sym(i int) (elf.Symbol, bool) {
	if i <= 0 || i > len(o.syms) {
		return elf.Symbol{}, false
	}
	return o.syms[i-1], true
}

func cstrAt(b []byte, at int) []byte {
	if at < 0 || at > len(b) {
		return nil
	}
	s := b[at:]
	if i := bytes.IndexByte(s, 0); i >= 0 {
		s = s[:i]
	}
	return s
}

// funcSections are the function sections of the object: index, function name.
func (o *elfObject) funcSections() (idx []int, names []string) {
	for i, s := range o.f.Sections {
		if s.Type != elf.SHT_PROGBITS || s.Flags&elf.SHF_EXECINSTR == 0 || !strings.HasPrefix(s.Name, ".text.") {
			continue
		}
		if n := sectionSymbol(s.Name); n != "" {
			idx, names = append(idx, i), append(names, n)
		}
	}
	return idx, names
}

// fnHashes is `(hash16, size, name)` of every `.text.<name>` function section, with its relocations normalised: the
// bytes a relocation covers are zeroed and only its offset and type stay, so a call to foo and a call to bar compare
// equal. A relocation against a mergeable constant section (a string literal, a float) keeps the constant itself,
// because `puts("a")` and `puts("b")` are not the same code.
func (o *elfObject) fnHashes() ([][3]string, error) {
	var out [][3]string
	idx, names := o.funcSections()
	for k, i := range idx {
		s := o.f.Sections[i]
		code, err := s.Data()
		if err != nil {
			return nil, err
		}
		code = append([]byte(nil), code...)
		var extra strings.Builder
		rs, err := o.rels(i)
		if err != nil {
			return nil, err
		}
		for _, r := range rs {
			w := elfWidth(r.typ)
			if int(r.at)+w > len(code) {
				return nil, fmt.Errorf("%s: relocation past the section", s.Name)
			}
			var a [4]byte
			copy(a[:w], code[r.at:int(r.at)+w])
			for j := 0; j < w; j++ {
				code[int(r.at)+j] = 0
			}
			pc := r.typ == r386PC32 || r.typ == r386PC16 || r.typ == r386PC8
			addend := binary.LittleEndian.Uint32(a[:])
			if pc {
				addend += uint32(w)
			}
			fmt.Fprintf(&extra, "%d:%d;", r.at, r.typ)
			sy, ok := o.sym(r.symi)
			if !ok || elf.ST_TYPE(sy.Info) != elf.STT_SECTION || int(sy.Section) >= len(o.f.Sections) {
				continue
			}
			t := o.f.Sections[sy.Section]
			if t.Flags&elf.SHF_MERGE == 0 {
				continue
			}
			td, err := t.Data()
			if err != nil {
				return nil, err
			}
			var v []byte
			if t.Flags&elf.SHF_STRINGS != 0 {
				v = cstrAt(td, int(addend))
			} else if e := int(addend) + int(max(t.Entsize, 1)); int(addend) >= 0 && e <= len(td) {
				v = td[addend:e]
			}
			fmt.Fprintf(&extra, "%x;", v)
		}
		h := sha256.New()
		h.Write(code)
		h.Write([]byte(extra.String()))
		out = append(out, [3]string{hex.EncodeToString(h.Sum(nil)[:8]), fmt.Sprint(len(code)), names[k]})
	}
	return out, nil
}

// elfCall is one call edge of an object: function Caller calls Callee (a PC-relative relocation against a function).
type elfCall struct{ Caller, Callee string }

// elfFunc is a function the object defines.
type elfFunc struct {
	Name   string
	Global bool
}

// callsAndFuncs are the call edges of every function section and the functions the object defines. A relocation against
// a section symbol of a `.text.<name>` section is a call of the static function <name>. Targets that are not functions
// (a data symbol, an assembly label the C side jumps to) are filtered by the caller against the functions of all objects.
func (o *elfObject) callsAndFuncs() ([]elfCall, []elfFunc, error) {
	var calls []elfCall
	idx, names := o.funcSections()
	for k, i := range idx {
		rs, err := o.rels(i)
		if err != nil {
			return nil, nil, err
		}
		for _, r := range rs {
			if r.typ != r386PC32 && r.typ != r386PLT32 {
				continue
			}
			sy, ok := o.sym(r.symi)
			if !ok {
				continue
			}
			target := sy.Name
			if elf.ST_TYPE(sy.Info) == elf.STT_SECTION {
				if int(sy.Section) >= len(o.f.Sections) {
					continue
				}
				target = sectionSymbol(o.f.Sections[sy.Section].Name)
			}
			if target != "" && target != names[k] {
				calls = append(calls, elfCall{names[k], target})
			}
		}
	}
	var funcs []elfFunc
	for _, sy := range o.syms {
		if elf.ST_TYPE(sy.Info) == elf.STT_FUNC && sy.Section != elf.SHN_UNDEF && sy.Name != "" {
			funcs = append(funcs, elfFunc{sy.Name, elf.ST_BIND(sy.Info) != elf.STB_LOCAL})
		}
	}
	return calls, funcs, nil
}

// uniq returns the sorted distinct strings.
func uniq(v []string) []string {
	sort.Strings(v)
	out := v[:0]
	for i, s := range v {
		if i == 0 || s != v[i-1] {
			out = append(out, s)
		}
	}
	return out
}
