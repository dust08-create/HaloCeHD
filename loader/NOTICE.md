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

`loader/probe0/font5x7.h` holds the 5x7 dot-matrix letter shapes of the classic glcdfont table (Adafruit GFX Library, BSD licence), written out from memory. Licence of that table:

```
Software License Agreement (BSD License)

Copyright (c) 2012 Adafruit Industries.  All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:

- Redistributions of source code must retain the above copyright notice,
  this list of conditions and the following disclaimer.
- Redistributions in binary form must reproduce the above copyright notice,
  this list of conditions and the following disclaimer in the documentation
  and/or other materials provided with the distribution.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE
ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE
LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR
CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF
SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS
INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN
CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE)
ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE
POSSIBILITY OF SUCH DAMAGE.
```

The copyright line and wording above are quoted from memory of the upstream notice and were not checked against the upstream file in this environment; verify them against the Adafruit GFX Library before release.
