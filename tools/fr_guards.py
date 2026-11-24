"""Task 053 GUARD linker layout: bracket EVERY writable C object, including function statics.
-fdata-sections gives each object a section; preserve each section's required alignment.
The guard table is generated from the actual object, so new buffers cannot silently escape.
"""
import re
import subprocess

CANARY = 0xF17ECAFE


def linker(va, obj):
    sections = []
    for line in subprocess.check_output(['objdump', '-h', str(obj)], text=True).splitlines():
        m = re.match(r'\s*\d+\s+(\.(?:data|bss)\.\S+)\s+([0-9a-f]+)\s+\S+\s+\S+\s+\S+\s+2\*\*(\d+)', line)
        if m and int(m[2], 16):
            sections.append((m[1], max(4, 1 << int(m[3]))))
    if not sections:
        raise RuntimeError('GUARD build has no data sections')
    lines = ['SECTIONS { . = 0x%x; .all : { *(.text*) *(.rodata*)' % va]
    for i, (name, alignment) in enumerate(sections):
        lines.append('. = ALIGN(%d); . += %d; fr_pre_%d = .; LONG(0x%x); *(%s) fr_post_%d = .; LONG(0x%x);' %
                     (alignment, alignment-4, i, CANARY, name, i, CANARY))
    lines.append('*(.data*) *(.bss*) *(COMMON) . = ALIGN(4); fr_guard_table = .;')
    for i in range(len(sections)):
        lines.append('LONG(fr_pre_%d); LONG(fr_post_%d); LONG(fr_pre_%d + 4);' % (i, i, i))
    lines.append('fr_guard_end = .; } /DISCARD/ : { *(.comment) *(.note*) *(.eh_frame*) } }')
    return '\n'.join(lines) + '\n'
