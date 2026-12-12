# loader

## Purpose

Standalone `.xbe` programs that are not the game: the kernel loader of #774 (start our OXOS kernel from an xbe, without flashing). Today only probe 0 (#776), which reports the host kernel's memory and bus setup and, in its jump build, does the full device quiesce and a dry jump through a trampoline (paging off) before a power cycle. Licence (owner decision D-arch-261): `loader/` is GPL-2.0-only, a separate program from the mod, with its own `loader/LICENSE`, `loader/NOTICE.md` (what is derived from OXOS v0.6.9, our changes, the font note) and an SPDX line in every file. The trampoline and the quiesce sequence are derived in part from OXOS (GPL-2.0). `tools/xbepack` holds no OXOS code and stays MIT.

## Owns

- `loader/probe0/`: C (`main.c`, `hw.c`, `gfx.c`, `probe0.h`, `font5x7.h`), one assembly file (`tramp.asm`, 158 lines with comments, 146 without, 124 instructions, 330 bytes: position-independent, no relocation, copied to the staging block), `layout.h` (every address the probe stages or avoids; the build turns it into the nasm include), `probe0.ld`.
- `tools/xbepack/` (Go, stdlib only): the xbe writer and reader, the ELF front end, the probe0 build (`xbepack probe0`) and its tests.

Outside `src/`, so release, playtest and dev stay byte-identical (the `build` check is not even selected). Release +0 B, GPU work per frame none.

## Build and run

`go run ./tools/xbepack probe0 -out builds/probe0` writes `probe0.xbe` (report only), `probe0_jump.xbe` (report, 30 s countdown, dry jump) and `SHA256SUMS`. `xbepack info FILE` prints what a loader reads. The compiler is the cross gcc with `-mno-mmx -mno-sse -mno-sse2 -mno-80387`; `xbepack` disassembles the result and refuses any x87, MMX or SSE instruction. The xbe signature is zero (like our patched game xbe it relies on a loader that does not check it); section digests are real.

## Limits the probe keeps (the test suite checks each)

- No disk, flash or EEPROM access, not even a read; no key read or shown; no kernel settings call; port 0xCF9 never named; the AC97 codec is never reset; PCI configuration only for bus 0, function 0 of devices 0 (register 0x84 only), 2, 3, 4, 5, 6 and 9, writes only the bus-master bit of the command register of 2 to 6 and 9. SMBus: the SMC (0x20) only.
- The staging block (128 KB) comes from one empty 4 MB region between 16 MB and 60 MB; the live page-directory page and the self-map are checked at run time; the first 16 MB, 0xF000, 0x10000 and the top 4 MB of a 64 MB console are never touched (`layout.h`, `tools/xbepack/layout_test.go`).
- Trigger: no pad driver (a USB pad needs an OHCI host driver, about 300 lines, untestable off the console). The stock kernel resets the console on the eject button while a title runs and powers it off on the power button, so neither can be a trigger. The jump is the file the owner starts (`probe0_jump.xbe`) plus a visible 30 s countdown; power off cancels.

## The picture (second commit of #776, after the black screen on the owner's 1.6 under Cerbios)

The kernel leaves the screen blanked after a title launch (stock spec 17 section 5: sequencer index 1 = 0x21 until option 9), and a launched title has no mode of its own, so `gfx.c` sets one the way a title does: it reads the raw mode registers first (shown on page 1, "RAW VIDEO ..."), asks the kernel for its current mode word (`AvSendTVEncoderOption` option 0x0D, changes nothing), reads the AV pack from SMC register 0x04 (not the EEPROM; option 6 of the kernel is EEPROM-based and is never called), then calls `AvSetDisplayMode(0xFD000000, 0, mode, 0x1E, width*4, our buffer)` and `AvSendTVEncoderOption(9, 0)`.
- The mode word is (1) the kernel's own current word, re-sent unchanged when the raw registers confirm a real picture (the kernel's "same mode as last time" path, spec 17 section 4: no encoder reprogramming); else (2) on the HDTV pack only, 0x88070701 = 640x480 progressive (spec 17 section 2a; OXOS `BootModeWord`), after option 0x0C so the full change runs; else (3) nothing is sent and the LED says so. Composite, S-video and SCART need the NTSC or PAL setting, which is an EEPROM value, so they are never guessed. Risk of (2): the user's 480p flag (EEPROM) is not read, so a TV that cannot show 480p shows nothing, and a PAL console on component would also get this word.
- Frame buffer: 32 bits, pitch width*4, our own contiguous block, whole block filled by the trampoline's paint (the trampoline takes its address, dword count and fill words from the stage block, so any mode that `gfx_init` set works).
- Writes this adds, all made by the kernel inside those calls, none by the probe: the video encoder on the SMBus (address 0x8A Conexant, 0xD4 Focus or 0xE0 Xcalibur, whichever the console has; the same-mode path writes the flicker and luma filter registers only, a full change writes its tables), the NV2A display registers (PRAMDAC, CRTC and VGA windows at 0xFD6xxxxx and 0xFD0Cxxxx, start address 0x600800), and ports 0x80D3, 0x80D6 and 0x80D8. The probe itself still never writes the SMBus except the SMC (0x20).
- LED signs of life, both files: G... (0x01) as the first thing the file does; GG.. (0x03) once the picture is set; ORR. (0x71) held 60 s when no safe mode word could be established (nothing was sent); R.R. (0x50) held 60 s when the frame buffer could not be allocated; then the way back to the dashboard.
- Nothing depends on the launch folder: the file reads no path, drive or partition; the own path is only read from the kernel and shown (`TestNothingDependsOnTheLaunchFolder`).

## Refusals, stops and fallbacks

- Screen could not be set up: LED R.R. (steady pattern) at entry, in both files. Any refusal before stage 1 (staging, trampoline size, no frame buffer, IDE bus-master base outside 0xFF00-0xFFF0, IDE not idle): LED OGOG, red text "REFUSED: ... NO DEVICE STOPPED.", 20 s, then the way back to the dashboard (the LED is handed back to the SMC first). After stage 1 nothing returns: IDE busy again with interrupts off, or the page-directory entry no longer empty, shows "STOPPED AFTER STAGE n", LED OGOG, and waits for power off.
- Raw registers that are not a usable mode: page 1 prints them in red ("NOT USABLE"); the mode word is then chosen as described under The picture, never a fallback guess.
- Page 1 tells the owner to leave the disc tray empty: the way back is a quick reboot, which may try a disc first.
- Waits use the PM timer with differences masked to 24 bits and chunks of at most one second, so a 24-bit or 32-bit counter both work.

## Quiesce stages (jump build)

Each stage shows an amber box (running) then a green box (done) in the bottom bar, and an SMC LED pattern (O orange, R red, G green; quarter order assumed bit 0 first). 1 raise IRQL and disable interrupts (O...); 2 mask both PICs (OO..); 3 NV2A interrupts off (OOO.); 4 both USB host controllers stopped (OOOO); 5 network chip stopped (R...); 6 AC97 and S/PDIF DMA stopped (RR..); 7 IDE bus master stopped, bus mastering off for devices 2 to 6 and 9 (RRR.); 8 GPU engines off and on (ROR O, red and orange alternating); 9 staging region identity mapped, caches written back (ORO R, the other way round); 10 entering the trampoline (G.G.). In the trampoline, after paging is off and the copy is checked: success is steady green LED and a green screen, a checksum failure steady red and a red screen, paging still on red and green halves (RRGG) and a blue screen. Held three seconds, then SMC register 2 = 0x40 (power cycle).
