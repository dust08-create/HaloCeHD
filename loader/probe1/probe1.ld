/* SPDX-License-Identifier: GPL-2.0-only
 * probe1 link: as probe0 (text and read-only data, then a page-aligned writable data and bss; the kernel's import thunk table lives in .data),
 * plus symbols that bound the loader's own memory, so the run-time layout check can keep the staging block away from it. */
ENTRY(_start)
PHDRS
{
    text PT_LOAD FLAGS(5);
    data PT_LOAD FLAGS(6);
}
SECTIONS
{
    . = 0x11000;
    .text : { *(.text .text.*) *(.rodata .rodata.*) } :text
    . = ALIGN(0x1000);
    .data : { *(.data .data.*) } :data
    .bss : { *(.bss .bss.* COMMON) } :data
    __loader_end = ALIGN(0x1000);
    /DISCARD/ : { *(.comment) *(.note*) *(.eh_frame*) *(.gnu*) }
}
