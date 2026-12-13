package main

import (
	"debug/elf"
	"errors"
	"fmt"
	"io"
)

// FromELF turns a linked i386 ELF into an Image: each PT_LOAD becomes one section (read+execute is ".text", writable is
// ".data", its zero tail the bss), entry from the ELF header, the thunk table from the symbol named thunkSym.
func FromELF(path, thunkSym, title string, titleID uint32) (Image, error) {
	f, err := elf.Open(path)
	if err != nil {
		return Image{}, err
	}
	defer f.Close()
	if f.Machine != elf.EM_386 || f.Class != elf.ELFCLASS32 {
		return Image{}, errors.New("not a 32-bit i386 ELF")
	}
	img := Image{Base: 0x10000, Entry: uint32(f.Entry), Title: title, TitleID: titleID, DebugPath: "probe0.xbe"}
	for _, p := range f.Progs {
		if p.Type != elf.PT_LOAD {
			continue
		}
		data := make([]byte, p.Filesz)
		if _, err := io.ReadFull(p.Open(), data); err != nil {
			return Image{}, fmt.Errorf("segment at %#x: %w", p.Vaddr, err)
		}
		s := Section{VA: uint32(p.Vaddr), Data: data, VSize: uint32(p.Memsz)}
		if p.Flags&elf.PF_W != 0 {
			s.Name, s.Flags = ".data", secWritable|secPreload
		} else {
			s.Name, s.Flags = ".text", secExec|secPreload
		}
		img.Sections = append(img.Sections, s)
	}
	syms, err := f.Symbols()
	if err != nil {
		return Image{}, err
	}
	for _, s := range syms {
		if s.Name == thunkSym {
			img.Thunk = uint32(s.Value)
		}
	}
	if img.Thunk == 0 {
		return Image{}, fmt.Errorf("symbol %s not found", thunkSym)
	}
	return img, nil
}

// ElfSymbol is the value of the named symbol of a linked ELF (the address the loader sees it at), or an error when there is none.
func ElfSymbol(path, name string) (uint32, error) {
	f, err := elf.Open(path)
	if err != nil {
		return 0, err
	}
	defer f.Close()
	syms, err := f.Symbols()
	if err != nil {
		return 0, err
	}
	for _, s := range syms {
		if s.Name == name {
			return uint32(s.Value), nil
		}
	}
	return 0, fmt.Errorf("symbol %s not found", name)
}
