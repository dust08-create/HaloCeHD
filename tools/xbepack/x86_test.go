package main

import (
	"debug/elf"
	"encoding/binary"
	"fmt"
	"io"
	"testing"
)

// A small interpreter for the 32-bit integer x86 the loader programs are made of (what gcc -O2 -march=i686 and nasm produce for loader/common/check.c,
// loader/probe1/stage.c and loader/probe1/tramp.asm), so the tests run the BUILT code, not a copy of its logic. It models flat memory with one
// translation (while CR0.PG is set, the loader's own image lives at a physical place other than its linked address, as on the console), the control
// registers, the GDT register, segment loads, string instructions, and port I/O through a callback. An opcode it does not know stops the run with its
// address and bytes, so it can never silently skip an instruction.

const (
	memSize    = 0x04000000 // 64 MB of physical memory
	loaderPhys = 0x02800000 // where the linked image (virtual 0x10000...) sits physically while paging is on
	loaderVA   = 0x10000
	stackTop   = 0x03F00000
	retMagic   = 0xFFFF0000 // return address of a called function: reaching it ends the call
)

type cpu struct {
	r        [8]uint32 // eax ecx edx ebx esp ebp esi edi
	eip      uint32
	cf, zf   bool
	sf, of   bool
	df       bool
	cr       [5]uint32
	seg      [6]uint16 // es cs ss ds fs gs
	gdtrBase uint32
	gdtrLim  uint16
	mem      []byte
	loaderSz uint32
	io       func(write bool, port uint16, size int, val uint32) uint32
	steps    int
	fninit   int
	clts     int
	wbinvd   int
	stopAt   func(c *cpu) bool // checked before every instruction
	err      error
	trace    []string
}

const (
	eax = iota
	ecx
	edx
	ebx
	esp
	ebp
	esi
	edi
)

func newCPU(loader []elfSeg) *cpu {
	c := &cpu{mem: make([]byte, memSize)}
	c.cr[0] = 0x80010033 // paging on, as the host kernel runs
	for _, s := range loader {
		copy(c.mem[loaderPhys+s.va-loaderVA:], s.data)
		if end := s.va + s.memsz - loaderVA; end > c.loaderSz {
			c.loaderSz = end
		}
	}
	c.r[esp] = stackTop
	return c
}

type elfSeg struct {
	va, memsz uint32
	data      []byte
}

// loadSegs reads the PT_LOAD segments and the symbols of a linked loader ELF.
func loadSegs(path string) ([]elfSeg, map[string]uint32, error) {
	f, err := elf.Open(path)
	if err != nil {
		return nil, nil, err
	}
	defer f.Close()
	var segs []elfSeg
	for _, p := range f.Progs {
		if p.Type != elf.PT_LOAD {
			continue
		}
		d := make([]byte, p.Filesz)
		if _, err := io.ReadFull(p.Open(), d); err != nil {
			return nil, nil, err
		}
		segs = append(segs, elfSeg{uint32(p.Vaddr), uint32(p.Memsz), d})
	}
	ss, err := f.Symbols()
	if err != nil {
		return nil, nil, err
	}
	m := map[string]uint32{}
	for _, s := range ss {
		m[s.Name] = uint32(s.Value)
	}
	return segs, m, nil
}

func (c *cpu) fail(format string, a ...any) {
	if c.err == nil {
		c.err = fmt.Errorf("at eip %#x after %d steps: %s", c.eip, c.steps, fmt.Sprintf(format, a...))
	}
}

// phys translates a virtual address.
func (c *cpu) phys(va uint32) uint32 {
	if c.cr[0]&0x80000000 != 0 {
		if va >= loaderVA && va < loaderVA+c.loaderSz {
			return va - loaderVA + loaderPhys
		}
		if va >= 0x80000000 && va < 0x84000000 {
			return va - 0x80000000
		}
	}
	return va
}

func (c *cpu) ld(va uint32, size int) uint32 {
	pa := c.phys(va)
	if uint64(pa)+uint64(size) > uint64(len(c.mem)) {
		c.fail("read of %#x outside memory", va)
		return 0
	}
	var v uint32
	for i := size - 1; i >= 0; i-- {
		v = v<<8 | uint32(c.mem[pa+uint32(i)])
	}
	return v
}

func (c *cpu) st(va uint32, size int, v uint32) {
	pa := c.phys(va)
	if uint64(pa)+uint64(size) > uint64(len(c.mem)) {
		c.fail("write of %#x outside memory", va)
		return
	}
	for i := 0; i < size; i++ {
		c.mem[pa+uint32(i)] = byte(v >> (8 * i))
	}
}

func (c *cpu) fetch8() uint32 {
	v := c.ld(c.eip, 1)
	c.eip++
	return v
}
func (c *cpu) fetch16() uint32 { v := c.ld(c.eip, 2); c.eip += 2; return v }
func (c *cpu) fetch32() uint32 { v := c.ld(c.eip, 4); c.eip += 4; return v }

func (c *cpu) push(v uint32) { c.r[esp] -= 4; c.st(c.r[esp], 4, v) }
func (c *cpu) pop() uint32   { v := c.ld(c.r[esp], 4); c.r[esp] += 4; return v }

func mask(size int) uint32 {
	switch size {
	case 1:
		return 0xFF
	case 2:
		return 0xFFFF
	}
	return 0xFFFFFFFF
}
func signBit(size int) uint32 { return 1 << (8*uint(size) - 1) }

func (c *cpu) reg(i int, size int) uint32 {
	switch size {
	case 1:
		if i < 4 {
			return c.r[i] & 0xFF
		}
		return c.r[i-4] >> 8 & 0xFF
	case 2:
		return c.r[i] & 0xFFFF
	}
	return c.r[i]
}
func (c *cpu) setReg(i int, size int, v uint32) {
	switch size {
	case 1:
		if i < 4 {
			c.r[i] = c.r[i]&^0xFF | v&0xFF
		} else {
			c.r[i-4] = c.r[i-4]&^0xFF00 | (v&0xFF)<<8
		}
	case 2:
		c.r[i] = c.r[i]&^0xFFFF | v&0xFFFF
	default:
		c.r[i] = v
	}
}

// operand is a decoded ModRM operand.
type operand struct {
	isReg bool
	idx   int    // register number, or the /r field
	addr  uint32 // effective address when memory
}

// modrm decodes the ModRM byte (and SIB and displacement); reg is the /r field.
func (c *cpu) modrm() (op operand, reg int) {
	b := c.fetch8()
	mod, rm := b>>6, int(b&7)
	reg = int(b >> 3 & 7)
	if mod == 3 {
		return operand{isReg: true, idx: rm}, reg
	}
	var addr uint32
	if rm == 4 {
		sib := c.fetch8()
		scale, index, base := sib>>6, int(sib>>3&7), int(sib&7)
		if index != 4 {
			addr += c.r[index] << scale
		}
		if base == 5 && mod == 0 {
			addr += c.fetch32()
		} else {
			addr += c.r[base]
		}
	} else if rm == 5 && mod == 0 {
		addr = c.fetch32()
	} else {
		addr = c.r[rm]
	}
	switch mod {
	case 1:
		addr += uint32(int32(int8(c.fetch8())))
	case 2:
		addr += c.fetch32()
	}
	return operand{addr: addr}, reg
}

func (c *cpu) get(o operand, size int) uint32 {
	if o.isReg {
		return c.reg(o.idx, size)
	}
	return c.ld(o.addr, size)
}
func (c *cpu) put(o operand, size int, v uint32) {
	if o.isReg {
		c.setReg(o.idx, size, v)
		return
	}
	c.st(o.addr, size, v)
}

func (c *cpu) szf(res uint32, size int) {
	res &= mask(size)
	c.zf = res == 0
	c.sf = res&signBit(size) != 0
}

// alu does add or adc sbb and sub xor cmp (0 to 7) and returns the result.
func (c *cpu) alu(op int, a, b uint32, size int) uint32 {
	m := mask(size)
	a &= m
	b &= m
	var r uint32
	switch op {
	case 0, 2:
		cin := uint32(0)
		if op == 2 && c.cf {
			cin = 1
		}
		full := uint64(a) + uint64(b) + uint64(cin)
		r = uint32(full) & m
		c.cf = full>>(8*uint(size)) != 0
		c.of = (^(a^b))&(a^r)&signBit(size) != 0
	case 5, 7, 3:
		cin := uint32(0)
		if op == 3 && c.cf {
			cin = 1
		}
		r = (a - b - cin) & m
		c.cf = uint64(a) < uint64(b)+uint64(cin)
		c.of = (a^b)&(a^r)&signBit(size) != 0
	case 1:
		r = a | b
		c.cf, c.of = false, false
	case 4:
		r = a & b
		c.cf, c.of = false, false
	case 6:
		r = a ^ b
		c.cf, c.of = false, false
	}
	c.szf(r, size)
	return r
}

func (c *cpu) cond(cc uint32) bool {
	var r bool
	switch cc >> 1 {
	case 0:
		r = c.of
	case 1:
		r = c.cf
	case 2:
		r = c.zf
	case 3:
		r = c.cf || c.zf
	case 4:
		r = c.sf
	case 5:
		r = false // parity: no code here branches on it
	case 6:
		r = c.sf != c.of
	case 7:
		r = c.zf || c.sf != c.of
	}
	if cc&1 == 1 {
		return !r
	}
	return r
}

func (c *cpu) shift(op int, v uint32, n uint32, size int) uint32 {
	n &= 31
	if n == 0 {
		return v
	}
	m := mask(size)
	bits := 8 * uint(size)
	v &= m
	switch op {
	case 0: // rol
		n %= uint32(bits)
		r := (v<<n | v>>(uint32(bits)-n)) & m
		c.cf = r&1 != 0
		return r
	case 1: // ror
		n %= uint32(bits)
		r := (v>>n | v<<(uint32(bits)-n)) & m
		c.cf = r&signBit(size) != 0
		return r
	case 4, 6: // shl
		c.cf = n <= uint32(bits) && v>>(uint32(bits)-n)&1 != 0
		r := (v << n) & m
		c.szf(r, size)
		return r
	case 5: // shr
		c.cf = v>>(n-1)&1 != 0
		r := v >> n
		c.szf(r, size)
		return r
	case 7: // sar
		sv := int32(v << (32 - uint32(bits))) >> (32 - uint32(bits))
		c.cf = uint32(sv)>>(n-1)&1 != 0
		r := uint32(sv>>n) & m
		c.szf(r, size)
		return r
	}
	c.fail("shift group /%d", op)
	return v
}

func (c *cpu) ioIn(port uint16, size int) uint32 {
	if c.io == nil {
		c.fail("in from port %#x", port)
		return 0
	}
	return c.io(false, port, size, 0)
}
func (c *cpu) ioOut(port uint16, size int, v uint32) {
	if c.io == nil {
		c.fail("out to port %#x", port)
		return
	}
	c.io(true, port, size, v&mask(size))
}

// step executes one instruction.
func (c *cpu) step() {
	start := c.eip
	size, rep := 4, false
	for {
		b := c.ld(c.eip, 1)
		if b == 0x66 {
			size = 2
		} else if b == 0xF3 {
			rep = true
		} else if b == 0x2E || b == 0x3E || b == 0x26 || b == 0x36 || b == 0x64 || b == 0x65 {
		} else {
			break
		}
		c.eip++
	}
	op := c.fetch8()
	c.steps++
	switch {
	case op < 0x40 && op&7 < 6: // the eight ALU operations
		alu := int(op >> 3)
		switch op & 7 {
		case 0, 1, 2, 3:
			sz := size
			if op&1 == 0 {
				sz = 1
			}
			o, r := c.modrm()
			if op&2 == 0 { // r/m, reg
				v := c.alu(alu, c.get(o, sz), c.reg(r, sz), sz)
				if alu != 7 {
					c.put(o, sz, v)
				}
			} else { // reg, r/m
				v := c.alu(alu, c.reg(r, sz), c.get(o, sz), sz)
				if alu != 7 {
					c.setReg(r, sz, v)
				}
			}
		case 4:
			v := c.alu(alu, c.reg(eax, 1), c.fetch8(), 1)
			if alu != 7 {
				c.setReg(eax, 1, v)
			}
		case 5:
			var imm uint32
			if size == 2 {
				imm = c.fetch16()
			} else {
				imm = c.fetch32()
			}
			v := c.alu(alu, c.reg(eax, size), imm, size)
			if alu != 7 {
				c.setReg(eax, size, v)
			}
		}
	case op >= 0x40 && op <= 0x47, op >= 0x48 && op <= 0x4F: // inc, dec: CF is kept
		i := int(op & 7)
		cf := c.cf
		if op < 0x48 {
			c.setReg(i, size, c.alu(0, c.reg(i, size), 1, size))
		} else {
			c.setReg(i, size, c.alu(5, c.reg(i, size), 1, size))
		}
		c.cf = cf
	case op >= 0x50 && op <= 0x57:
		c.push(c.r[op&7])
	case op >= 0x58 && op <= 0x5F:
		c.r[op&7] = c.pop()
	case op == 0x68:
		c.push(c.fetch32())
	case op == 0x6A:
		c.push(uint32(int32(int8(c.fetch8()))))
	case op == 0x69 || op == 0x6B:
		o, r := c.modrm()
		var imm uint32
		if op == 0x6B {
			imm = uint32(int32(int8(c.fetch8())))
		} else {
			imm = c.fetch32()
		}
		c.setReg(r, size, uint32(int32(c.get(o, size))*int32(imm)))
	case op >= 0x70 && op <= 0x7F:
		d := int32(int8(c.fetch8()))
		if c.cond(op & 15) {
			c.eip = uint32(int32(c.eip) + d)
		}
	case op == 0x80 || op == 0x81 || op == 0x83:
		sz := size
		if op == 0x80 {
			sz = 1
		}
		o, r := c.modrm()
		var imm uint32
		switch op {
		case 0x80:
			imm = c.fetch8()
		case 0x83:
			imm = uint32(int32(int8(c.fetch8())))
		default:
			if size == 2 {
				imm = c.fetch16()
			} else {
				imm = c.fetch32()
			}
		}
		v := c.alu(r, c.get(o, sz), imm, sz)
		if r != 7 {
			c.put(o, sz, v)
		}
	case op == 0x84 || op == 0x85:
		sz := size
		if op == 0x84 {
			sz = 1
		}
		o, r := c.modrm()
		c.alu(4, c.get(o, sz), c.reg(r, sz), sz)
	case op == 0x86 || op == 0x87:
		sz := size
		if op == 0x86 {
			sz = 1
		}
		o, r := c.modrm()
		a, b := c.get(o, sz), c.reg(r, sz)
		c.put(o, sz, b)
		c.setReg(r, sz, a)
	case op >= 0x88 && op <= 0x8B:
		sz := size
		if op&1 == 0 {
			sz = 1
		}
		o, r := c.modrm()
		if op&2 == 0 {
			c.put(o, sz, c.reg(r, sz))
		} else {
			c.setReg(r, sz, c.get(o, sz))
		}
	case op == 0x8C: // mov r/m16, sreg
		o, r := c.modrm()
		c.put(o, 2, uint32(c.seg[r]))
	case op == 0x8E: // mov sreg, r/m16
		o, r := c.modrm()
		if r < 6 {
			c.seg[r] = uint16(c.get(o, 2))
		}
	case op == 0x8D:
		o, r := c.modrm()
		c.setReg(r, size, o.addr)
	case op == 0x90:
	case op >= 0x91 && op <= 0x97:
		i := int(op & 7)
		a, b := c.r[eax], c.r[i]
		c.r[eax], c.r[i] = b, a
	case op == 0x99: // cdq
		if int32(c.r[eax]) < 0 {
			c.r[edx] = 0xFFFFFFFF
		} else {
			c.r[edx] = 0
		}
	case op == 0xA4 || op == 0xA5 || op == 0xAA || op == 0xAB: // movs, stos
		sz := size
		if op&1 == 0 {
			sz = 1
		}
		for {
			if rep && c.r[ecx] == 0 {
				break
			}
			if op <= 0xA5 {
				c.st(c.r[edi], sz, c.ld(c.r[esi], sz))
				c.r[esi] += uint32(sz)
			} else {
				c.st(c.r[edi], sz, c.reg(eax, sz))
			}
			c.r[edi] += uint32(sz)
			if !rep {
				break
			}
			c.r[ecx]--
			c.steps++
			if c.err != nil {
				return
			}
		}
	case op == 0x9C: // pushfl: the flags are not modelled bit by bit; interrupts stay as the test left them
		c.push(0x202)
	case op == 0x9D: // popfl
		c.pop()
	case op >= 0xA0 && op <= 0xA3: // mov al/eax <-> [moffs32]
		sz := size
		if op&1 == 0 {
			sz = 1
		}
		va := c.fetch32()
		if op < 0xA2 {
			c.setReg(eax, sz, c.ld(va, sz))
		} else {
			c.st(va, sz, c.reg(eax, sz))
		}
	case op == 0xA8:
		c.alu(4, c.reg(eax, 1), c.fetch8(), 1)
	case op == 0xA9:
		c.alu(4, c.reg(eax, size), c.fetch32(), size)
	case op >= 0xB0 && op <= 0xB7:
		c.setReg(int(op&7), 1, c.fetch8())
	case op >= 0xB8 && op <= 0xBF:
		if size == 2 {
			c.setReg(int(op&7), 2, c.fetch16())
		} else {
			c.r[op&7] = c.fetch32()
		}
	case op == 0xC0 || op == 0xC1 || op == 0xD0 || op == 0xD1 || op == 0xD2 || op == 0xD3:
		sz := size
		if op&1 == 0 {
			sz = 1
		}
		o, r := c.modrm()
		var n uint32
		switch op {
		case 0xC0, 0xC1:
			n = c.fetch8()
		case 0xD0, 0xD1:
			n = 1
		default:
			n = c.r[ecx] & 0xFF
		}
		c.put(o, sz, c.shift(r, c.get(o, sz), n, sz))
	case op == 0xC3:
		c.eip = c.pop()
	case op == 0xC2:
		n := c.fetch16()
		c.eip = c.pop()
		c.r[esp] += n
	case op == 0xC9: // leave
		c.r[esp] = c.r[ebp]
		c.r[ebp] = c.pop()
	case op == 0xCB: // retf: eip, then cs
		c.eip = c.pop()
		c.seg[1] = uint16(c.pop())
	case op == 0xC6 || op == 0xC7:
		sz := size
		if op == 0xC6 {
			sz = 1
		}
		o, _ := c.modrm()
		var imm uint32
		switch sz {
		case 1:
			imm = c.fetch8()
		case 2:
			imm = c.fetch16()
		default:
			imm = c.fetch32()
		}
		c.put(o, sz, imm)
	case op == 0xE8:
		d := int32(c.fetch32())
		c.push(c.eip)
		c.eip = uint32(int32(c.eip) + d)
	case op == 0xE9:
		d := int32(c.fetch32())
		c.eip = uint32(int32(c.eip) + d)
	case op == 0xEB:
		d := int32(int8(c.fetch8()))
		c.eip = uint32(int32(c.eip) + d)
	case op == 0xE4 || op == 0xE5: // in imm
		port := uint16(c.fetch8())
		if op == 0xE4 {
			c.setReg(eax, 1, c.ioIn(port, 1))
		} else {
			c.setReg(eax, size, c.ioIn(port, size))
		}
	case op == 0xE6 || op == 0xE7: // out imm
		port := uint16(c.fetch8())
		if op == 0xE6 {
			c.ioOut(port, 1, c.reg(eax, 1))
		} else {
			c.ioOut(port, size, c.reg(eax, size))
		}
	case op == 0xEC:
		c.setReg(eax, 1, c.ioIn(uint16(c.r[edx]), 1))
	case op == 0xED:
		c.setReg(eax, size, c.ioIn(uint16(c.r[edx]), size))
	case op == 0xEE:
		c.ioOut(uint16(c.r[edx]), 1, c.reg(eax, 1))
	case op == 0xEF:
		c.ioOut(uint16(c.r[edx]), size, c.reg(eax, size))
	case op == 0xF4:
		c.fail("hlt")
	case op == 0xF6 || op == 0xF7:
		sz := size
		if op == 0xF6 {
			sz = 1
		}
		o, r := c.modrm()
		switch r {
		case 0, 1:
			var imm uint32
			if sz == 1 {
				imm = c.fetch8()
			} else if sz == 2 {
				imm = c.fetch16()
			} else {
				imm = c.fetch32()
			}
			c.alu(4, c.get(o, sz), imm, sz)
		case 2:
			c.put(o, sz, ^c.get(o, sz))
		case 3:
			v := c.alu(5, 0, c.get(o, sz), sz)
			c.put(o, sz, v)
		case 4: // mul, 32 bit: edx:eax = eax * src
			if sz != 4 {
				c.fail("F6/F7 /4 is modelled for 32 bits only")
				break
			}
			p := uint64(c.r[eax]) * uint64(c.get(o, 4))
			c.r[eax], c.r[edx] = uint32(p), uint32(p>>32)
			c.cf = c.r[edx] != 0
			c.of = c.cf
		case 6: // div, 32 bit: eax = edx:eax / src, edx = remainder
			d := c.get(o, 4)
			if sz != 4 || d == 0 {
				c.fail("F7 /6 divides by zero or is not 32 bit")
				break
			}
			n := uint64(c.r[edx])<<32 | uint64(c.r[eax])
			c.r[eax], c.r[edx] = uint32(n/uint64(d)), uint32(n%uint64(d))
		default:
			c.fail("F7 /%d (imul, idiv) is not modelled", r)
		}
	case op == 0xF8:
		c.cf = false
	case op == 0xF9:
		c.cf = true
	case op == 0xFA, op == 0xFB: // cli, sti
	case op == 0xFC:
		c.df = false
	case op == 0xFD:
		c.df = true
	case op == 0xFE || op == 0xFF:
		sz := size
		if op == 0xFE {
			sz = 1
		}
		o, r := c.modrm()
		switch r {
		case 0, 1:
			cf := c.cf
			if r == 0 {
				c.put(o, sz, c.alu(0, c.get(o, sz), 1, sz))
			} else {
				c.put(o, sz, c.alu(5, c.get(o, sz), 1, sz))
			}
			c.cf = cf
		case 2:
			t := c.get(o, 4)
			c.push(c.eip)
			c.eip = t
		case 4:
			c.eip = c.get(o, 4)
		case 6:
			c.push(c.get(o, 4))
		default:
			c.fail("FF /%d", r)
		}
	case op == 0xDB: // x87: only fninit (DB E3)
		if n := c.fetch8(); n == 0xE3 {
			c.fninit++
		} else {
			c.fail("x87 DB %#x", n)
		}
	case op == 0x0F:
		c.step0F(size)
	default:
		c.fail("opcode %#x (bytes at %#x: % x) is not modelled", op, start, c.mem[c.phys(start):c.phys(start)+6])
	}
}

func (c *cpu) step0F(size int) {
	op := c.fetch8()
	switch {
	case op == 0x01: // lgdt (/2)
		o, r := c.modrm()
		if r != 2 {
			c.fail("0F 01 /%d", r)
			return
		}
		c.gdtrLim = uint16(c.ld(o.addr, 2))
		c.gdtrBase = c.ld(o.addr+2, 4)
	case op == 0x06: // clts
		c.clts++
		c.cr[0] &^= 8
	case op == 0x09: // wbinvd
		c.wbinvd++
	case op == 0x20: // mov r32, crN
		o, r := c.modrm()
		c.put(o, 4, c.cr[r])
	case op == 0x22: // mov crN, r32
		o, r := c.modrm()
		c.cr[r] = c.get(o, 4)
	case op >= 0x40 && op <= 0x4F: // cmovcc
		o, r := c.modrm()
		v := c.get(o, size)
		if c.cond(uint32(op & 15)) {
			c.setReg(r, size, v)
		}
	case op >= 0x80 && op <= 0x8F:
		d := int32(c.fetch32())
		if c.cond(uint32(op & 15)) {
			c.eip = uint32(int32(c.eip) + d)
		}
	case op >= 0x90 && op <= 0x9F: // setcc
		o, _ := c.modrm()
		v := uint32(0)
		if c.cond(uint32(op & 15)) {
			v = 1
		}
		c.put(o, 1, v)
	case op == 0xAF:
		o, r := c.modrm()
		c.setReg(r, size, uint32(int32(c.reg(r, size))*int32(c.get(o, size))))
	case op == 0xB6, op == 0xB7: // movzx
		o, r := c.modrm()
		sz := 1
		if op == 0xB7 {
			sz = 2
		}
		c.setReg(r, size, c.get(o, sz))
	case op == 0xBE, op == 0xBF: // movsx
		o, r := c.modrm()
		if op == 0xBE {
			c.setReg(r, size, uint32(int32(int8(c.get(o, 1)))))
		} else {
			c.setReg(r, size, uint32(int32(int16(c.get(o, 2)))))
		}
	default:
		c.fail("0F %#x is not modelled", op)
	}
}

// run executes until stop says so, an error, or the step budget is used.
func (c *cpu) run(budget int) {
	for n := 0; n < budget && c.err == nil; n++ {
		if c.stopAt != nil && c.stopAt(c) {
			return
		}
		c.step()
	}
	if c.err == nil {
		c.fail("step budget of %d used up", budget)
	}
}

// call runs the function at entry with cdecl arguments until it returns, and gives eax.
func (c *cpu) call(entry uint32, args ...uint32) (uint32, error) {
	for i := len(args) - 1; i >= 0; i-- {
		c.push(args[i])
	}
	c.push(retMagic)
	c.eip = entry
	saved := c.stopAt
	c.stopAt = func(c *cpu) bool { return c.eip == retMagic || saved != nil && saved(c) }
	c.run(2_000_000_000)
	c.stopAt = saved
	if c.err != nil {
		return 0, c.err
	}
	c.r[esp] += uint32(4 * len(args))
	return c.r[eax], nil
}

func (c *cpu) readMem(pa uint32, n uint32) []byte { return c.mem[pa : pa+n] }
func (c *cpu) w32(pa, v uint32)                  { binary.LittleEndian.PutUint32(c.mem[pa:], v) }
func (c *cpu) r32(pa uint32) uint32              { return binary.LittleEndian.Uint32(c.mem[pa:]) }

var _ = testing.Short
