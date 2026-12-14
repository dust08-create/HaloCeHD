# Licence notice for loader/

Everything under `loader/` is free software under the GNU General Public License, version 2 only (`SPDX-License-Identifier: GPL-2.0-only`); the full text is in [`LICENSE`](LICENSE). It is a separate program from the Halo720 mod: the rest of this repository stays MIT (see the root `LICENSE` and `README.md`), and nothing under `loader/` is linked into or copied into the mod's images (owner decision D-arch-261, 12-12).

"Only" and not "or later": OXOS states "GPL-2.0" and ships the version 2 text, and its own files carry no "any later version" grant (only the Cromwell files it bundles do), so the same wording is used here.

## What is derived from OXOS

- Project: OXOS, https://github.com/kooscode/oxos, version v0.6.9 (the clone used was the fork at commit 71037e2, "v0.6.9-2-g71037e2"). Licence: GPL-2.0, text in its `LICENSE`.
- Copyright: OXOS carries no copyright line of its own in `LICENSE`, `README.md` or its source files (the `LICENSE` file's only copyright line is the Free Software Foundation's, for the licence text). Its commits are by kooscode (Koos du Preez); copyright in OXOS is held by its authors. The file `THIRD_PARTY_NOTICES.md` of OXOS credits, for its Kernel From Disk code, The PhoeniX Project's Phoenix Bios Loader (2003), rmenhal's PBL Metoo Edition (2004), Xbox-Linux's xbeboot, Cromwell's Xromwell and XBlast OS; this work inherits those credits through OXOS.
- Derived in part from OXOS's `kernel/src/arch/kernel_from_disk.S` and `kernel/src/titles/kernel_from_disk.cpp` (the hand-over trampoline: own GDT, paging off, copy, call) and from `kernel/src/hardware/chipset/chipset.cpp` and `smbus.cpp` (the device quiesce order and register sequences, the polled SMC access and the SMC power-cycle write). These were read while writing `loader/probe0/tramp.asm` and the quiesce and SMC code in `loader/probe0/main.c` and `hw.c`; the code is rewritten, not copied, but follows them closely and is treated as a derived work.

## Changes made (GPL-2.0 section 2a)

These files were written new for the Halo720 project on 2026-12-12 (ticket #776, "probe 0" of #774) by dust08-create's agent, derived as above, and not taken as files from OXOS: a standalone xbe probe that reports the host kernel's memory setup and, in its jump build, quiesces the devices and does a dry jump through a trampoline. Changed from the OXOS originals: the trampoline copies a test block instead of a kernel, checks it, paints a colour and power-cycles; paging is switched off from a block allocated through the kernel's contiguous allocator; the quiesce is split into ten visible stages; the PM-timer waits are masked for a 24- or 32-bit counter; and everything is a freestanding C program with one assembly file for the trampoline, built by `tools/xbepack` (MIT, no OXOS code in it).

## Font

`loader/common/font5x7.h` is a 5x7 block-letter set drawn for this project (written as rows of `#` and `.`), not taken from any other font table. By owner decision D-arch-334 it is licensed `MIT OR GPL-2.0-only` (the rest of `loader/` stays GPL-2.0-only), so the game's MIT code (`src/dev/swap_hw.c`) may carry the same glyphs. (An earlier draft used letter shapes written from memory of the Adafruit glcdfont table; that table and its BSD notice were removed so nothing rests on memory.)

## probe1 (#780)

`loader/probe1/` and `loader/common/` (check, quiesce, text, the imports) are GPL-2.0-only like the rest of `loader/`. `loader/probe1/tramp.asm` is derived in part from OXOS's kernel-from-disk trampoline (as probe 0's: own GDT, paging off, copies, the 2BL's page directory at 0xF000, CR4/CR3/CR0 as the 2BL sets them, the call with `'OXOS'`, a zero key argument and the record), and the device quiesce, moved to `loader/common/quiesce.h` and `quiesce_stages.inc`, is probe 0's, derived as described above. Changes from the OXOS originals: the loader reads its kernel from a file with the running kernel's calls and checks size, header and SHA-256 first; the copy list is data, with a checksum and a page-2 zero check before the call; signs (LED, screen colour) before the call and on failure. `loader/common/check.c` (SHA-256 from FIPS 180-4) is new work. The kernel file is not in this repository and are not part of this licence notice.
