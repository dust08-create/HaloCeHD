# Stock EP (Encode Processor) program map

Ticket #605 (S-RE1), parent #604, grandparent #593. Written 12-08 from a read of `base/defaultHaloCE.xbe`, section `DOLBY`
(VA 0x3A5FA0, size 0x6D98), and of the DSOUND code that loads it. Prose and pseudo-code only: no bytes, no listing.
The bytes are extracted to the gitignored `re/ep/local/` by `re ep` (tools/re/ep.go); disassembly was done with
`dsp56300-disasm` 1.0.0 (MIT) installed under `toolchain/bin`.

Evidence level: the stereo path, the loader, the frame loop and the CPU-side init are read end to end. The AC-3 overlays
(1 to 3) are only characterised, not reversed. Unknowns are listed at the end. xemu (hw/xbox/mcpx/apu/dsp) is the
reference for the register and DMA meanings; it is not vendored.

## 1. What the EP is on this console

- A DSP56300-class core with 24-bit words. EP memory: P 4096 words, X 3072 words (0xC00), Y 256 words (xemu: EPPMEM 0x1000,
  EPXMEM 0xC00, EPYMEM 0x100). The CPU sees them at 0xFE850000 (X), 0xFE856000 (Y), 0xFE85A000 (P) and the reset register
  EPRST at 0xFE85FFFC (bit 0 and bit 1 both set = running). Each word is a 32-bit dword on the CPU side.
- The EP runs one **EP frame** per 256 audio samples (5.33 ms at 48 kHz); xemu runs it every 8th GP frame (a GP frame is 32 samples).
- Scratch: the EP reads and writes main RAM through a scratch scatter-gather table (EPSADDR 0xFE802048, max entry 0xFE8020DC)
  as one linear "scratch" address space, and its two output FIFOs through a second table (EPFADDR 0xFE80204C, max entry 0xFE8020E0).
  Scratch is addressed in bytes by the DMA engine and in 32-bit words by the loader.

## 2. Boot and the image layout

The CPU (0x19C487, `ep_image_load`) fills EP scratch, words counted from scratch word 0:

| Scratch (words) | Size | Source in the XBE | What |
|---|---|---|---|
| 0x000 to 0x0C7 | 200 w (0x320 B) | 0x3A5FA0 | boot code: reset vector, frame loop |
| 0x100 to 0x11D | 30 w | built on the CPU stack | the EP table (section 4) |
| 0x180 to 0x2DF | 352 w (0x580 B) | 0x3A62C0 | DMA loader and command dispatcher |
| 0x300 on | 6 overlays back to back | table at 0x19C2EB | overlay images, 6435 words in all |
| after the overlays | 24 w (0x60 B) | 0x3ACCD8 | config block |
| 0x4000 to 0x4BFF | 3 pages of 0x1000 B | not loaded | the input ring (scratch byte 0x10000) |

The EP boot ROM (xemu `dsp_c.c`, bootstrap) then copies **scratch words 0..0x7FF into P memory 0..0x7FF** when EPRST goes
from held to run. So after boot P:0..0xC7 is the boot code, P:0x100..0x11D the table, P:0x180..0x2DF the loader. Words
0x300 and up are not in P yet: the overlays are pulled in on demand by the loader. Nothing is signed or checksummed: the
CPU copy is a plain `rep movs` and the EP never verifies an image. (Each overlay starts with 4 header words: a constant,
its size in words, an index word and one more word; nothing reads them. The entry point of an overlay is its word 4, P:0x304.)

Overlay table (0x19C2EB), XBE address and size in words, and their roles:

| Index | XBE VA | Words | Role |
|---|---|---|---|
| 0 | 0x3A6840 | 691 | AC-3 mode init: clears and primes X state, reads the 5 input channels once |
| 1 | 0x3A7310 | 2116 | AC-3 stage 1 (reads the 5 input channels each frame, large transform stage) |
| 2 | 0x3A9420 | 1618 | AC-3 stage 2 |
| 3 | 0x3AAD68 | 1747 | AC-3 stage 3: builds the S/PDIF burst (the IEC 61937 preamble words are in its code) and writes FIFO 1 |
| 4 | 0x3AC8B8 | 125 | **mono downmix** |
| 5 | 0x3ACAB0 | 138 | **stereo downmix** (the stock stereo path) |

The loader command numbers are the overlay index + 1: command 1 loads overlay 0 ... command 6 loads overlay 5.
Overlays run in the window P:0x300 up (the largest, overlay 1, ends at 0xB43). A load copies exactly the overlay's words,
so anything resident above the loaded overlay's end survives; in stereo only overlay 5 (to P:0x389) is ever loaded,
leaving P:0x38A..0xFFF free.

## 3. Memory use

**P memory** (variables live in P words, written with `movem`):

| P address | Use |
|---|---|
| 0x0000 | reset vector, branches to 0x0008 |
| 0x0001 | frame phase counter, 0..5, wraps at 6 (an AC-3 frame is 6 EP frames of 256 samples) |
| 0x0002 | first-run flag handed to overlay 0 (1 at boot, 0 after the first call) |
| 0x0003 | handed to overlays 1 to 3 (and cleared after them) |
| 0x0004 | cycles used by the last frame, an unsigned difference of the timer: a CPU-visible load figure |
| 0x0005 | timer value at the frame start |
| 0x0006 | 0xBBBBBB written when a frame overran, then the EP parks in a loop |
| 0x0007 | frame counter, incremented once per frame (CPU-visible heartbeat) |
| 0x0008..0x00C7 | boot code and the frame loop |
| 0x0100..0x011D | the EP table (section 4) |
| 0x011C, 0x011D | heap base and size (words) of the scratch allocator, copied to 0x019A / 0x019B by command 0 |
| 0x0116 | ring half selector, 0 or 0x100 words, toggled once per frame (bit 8) |
| 0x0180..0x02DF | DMA loader and dispatcher |
| 0x019E..0x01A4 | the one DMA descriptor, rebuilt for every transfer |
| 0x0300..0x0B43 | overlay window |

**X memory:** X:0x000..0x4FF are five 256-word channel buffers (the stereo overlay reads the 5 ring channels here, channel n at X:0x100 x n).
X:0x500 and X:0x600 are the two 256-word output buffers of the downmix. X:0x700 holds the config pointer that overlays save on entry.
X:0xBC0..0xBD7 is the **config mirror**: the frame loop re-reads the 24 config words from scratch into it every 6th frame. The AC-3
overlays use X:0x600 to 0xB50 for tables and state. The stack pointer starts at 0, size 0x20, and the extended pointer register is set to X:0xBE0.

**Y memory:** the downmix overlays keep their coefficient table at Y:0..9 (stereo) or Y:0..4 (mono).

**Peripherals** (X:0xFFFFxx, as xemu models them, the stock code uses only these):

| Address | Role |
|---|---|
| 0xFFFFB0 / B1 / B2 | timer set-up written at boot (1, 1, 0xFFFFFF; their bit meanings are not decoded) |
| 0xFFFFB3 | free-running timer read (one tick per DSP cycle, 133 MHz class); used for the overrun test |
| 0xFFFFC4 | write 1: end of frame work, halt until the next frame |
| 0xFFFFC5 | interrupt flags: bit 1 = start of frame (written 2 to acknowledge), bit 7 = DMA end-of-list (written 0x80 to clear), bit 10 = DMA error (the loader parks forever if it sees it while waiting) |
| 0xFFFFD4 | DMA next-block pointer (address of the descriptor, P space = 0x2800 + P address) |
| 0xFFFFD5 | DMA start block (the loader writes 0x4000 at init) |
| 0xFFFFD6 | DMA control: write 1 = start; bit 4 reads as busy |
| 0xFFFFD7 | DMA configuration (written 0 at init) |

## 4. The EP table (P:0x100..0x11D) and the config block

The CPU builds a 30-word table at scratch byte 0x400 (word 0x100) and then patches some words after it
(`ep_ring_setup` 0x19C3A3, `ep_set_fifo0_table` 0x19C41A, `ep_set_fifo1_table` 0x19C442):

| Word | Value | Meaning |
|---|---|---|
| 0 | 0x1E | length of the table |
| 1 | 6 | overlay count |
| 2..13 | pairs | per overlay: scratch word offset, size in words (offsets start at 0x300) |
| 14 | 0x4000 | input ring base, in words (scratch byte 0x10000) |
| 15 | 0x600 | set with the ring; not used by the stereo path |
| 16 | 0 | FIFO index of the PCM output (FIFO 0) |
| 17 | 0x800 | PCM FIFO size in words (0x2000 bytes) |
| 18 | 1 | FIFO index of the S/PDIF output (FIFO 1) |
| 19 | 0x1000 | S/PDIF FIFO size in words (0x4000 bytes) |
| 20, 21 | offset, 0x18 | config block position and length |
| 22 | 0 | the ring half selector (toggled by the EP) |
| 28, 29 | end of config, 0x2000 | scratch heap base and size, words |

Words 14..19 are not set in the stack copy (the loader leaves them as stack leftovers); the three patch calls above overwrite them in scratch afterwards
(the EP init calls them with the FIFO sizes). Commands 7 to 9 and 0xA read words 14 to 21.

The 24-word config block, mirrored to X:0xBC0:

| Word | X address | Stock image | Role |
|---|---|---|---|
| 0 | 0xBC0 | 0x18 | length |
| 1 | 0xBC1 | 1 | **init request**: nonzero: every frame the loop loads and runs overlay 0 (b = first-run flag P:2) |
| 2 | 0xBC2 | 1 | **encode run**: nonzero runs overlays 1, 2, 3 every frame |
| 3 | 0xBC3 | 0 | **downmix mode**: 0 none, 1 mono (overlay 4), 2 stereo (overlay 5) |
| 5, 7, 8, 15, 18 | | 7, 0x1F, 9, 0xEF, 2 | AC-3 encoder parameters (not decoded) |
| 16 | 0xBD0 | 0 | downmix gain enable (nonzero scales the matrix) |
| 17 | 0xBD1 | about 0.79 (0x65AC8C) | downmix gain factor, about -2 dB |

**In stereo the CPU (0x19A935) rewrites the live config copy to word 1 = 0, word 2 = 0, word 3 = 2** (mono: word 3 = 1). It does
this unless the output mode is surround (flags low word 2) or Dolby Digital is on (flags & 0x80010000 equals 0x10000). So in stereo the
EP never runs overlays 0 to 3: only the downmix overlay and the output DMA run.

## 5. The frame loop (boot code)

Once at reset: clear P:4 and P:5, set the timer, point the stack and extended pointer, set P:1 = 0, P:2 = 1, P:3 = 1,
run loader command 0 (init the heap).

Every EP frame:

```
ack start-of-frame; P7 += 1
halt until the next frame (C4 = 1)          # hardware starts the next frame
spin counting until C5 bit 1 is set          # start-of-frame flag
P5 = timer
ack start-of-frame
if P1 == 0:  command 0xA: read the 24 config words from scratch into X:0xBC0
if X[BC1] != 0:                              # AC-3 mode init
    command 1 (load overlay 0); call P:0x304 with b = P2, r0 = 0xBC0; P2 = 0
else if X[BC3] in {1, 2}:                    # downmix
    command 5 (mono) or 6 (stereo) loads the overlay; call P:0x304 with r0 = 0xBC0
if X[BC2] != 0:                              # encode
    command 2, call P:0x304 (b = P3, x0 = P1);  command 3, call;  command 4, call;  P3 = 0
P1 = (P1 + 1) mod 6
command 0xB: toggle the ring half (P:0x116 ^= 0x100)
P4 = timer - P5
if P4 (unsigned) >= 0xACDA0 (708000 ticks, one frame at 133 MHz): P6 = 0xBBBBBB; park forever
else loop
```

A nonzero loader result (heap exhausted) abandons the frame and jumps back to the top of the loop. A DMA error flag parks the EP for good.

## 6. The DMA loader and command dispatcher (P:0x180..0x2DF)

Calling convention: `a` = command number; r0 = X/Y/P address, n0 = word count, n1 = channel index, b = sub-command; result in `a` (0 ok, 4 = heap exhausted).
Each command builds one descriptor at P:0x19E, starts the DMA (D4 = 0x2800 + descriptor address, D6 = 1), waits for the busy bit to clear and,
except for command 0xC, waits for the end-of-list flag.

Descriptor (xemu `dsp_dma.c`, 5 words used): `[0]` next pointer with the EOL bit 0x4000 set, `[1]` control, `[2]` count, `[3]` DSP-side address, `[4]` scratch byte offset.
Control bits as used: bit 1 = direction (1: DSP memory to buffer), bit 0 = interleave, bits 5..8 = buffer id (0xF linear scratch, 0..3 FIFO number),
bits 10..12 = format (6 = 24-bit word in a 32-bit slot, 1 = 16-bit), bits 14 and up = the DSP-side step.

| Command | Does |
|---|---|
| 0 | init: copy P:0x11C / 0x11D to the heap pointers 0x19A / 0x19B, clear 0x24 words from P:0x11C |
| 1..6 | load overlay a-1 into P at r0 (scratch to P, count from the table) |
| 7 | read n0 words of ring channel n1 into X (or Y, P) at r0: scratch word = table[14] + (n1 << 9) + P:0x116 |
| 8 | **PCM out**: only when n1 = 0; interleaved 16-bit write of 2 channels of n0 samples, FIFO = table[16], DSP step n0, from r0 |
| 9 | mono 16-bit write of n0 words to the FIFO in table[18] |
| 0xA | read the config block (24 words) from scratch to X at r0 |
| 0xB | toggle the ring half |
| 0xC, 0xD | like 9 with a different offset / without waiting for the end of list |
| 0xE and up | named scratch buffers allocated at runtime: sub-command b = 0 allocates n0 words from the heap (table entry gets base and size), b = 1..6 reads or writes that buffer to X, Y or P |

Before each transfer the loader waits for the previous one to stop and clears the end-of-list flag (writes 0x80 to C5). P:0x19A / 0x19B are the heap base and remaining size.

## 7. Input ring, FIFO formats and GP sync

**Input ring (scratch byte 0x10000, 3 pages).** Five channels of 512 words, 2 x 256-word halves each. Channel n, half h:
scratch word = 0x4000 + 0x200 x n + 0x100 x h. Each word is a 24-bit sample in the low 24 bits of a 32-bit slot (format 6). The EP reads half P:0x116
this frame and toggles it at the frame end, so the producer fills the other half. The channel order read by the stereo matrix
is **ch0 = L, ch1 = C, ch2 = R, ch3 = Ls, ch4 = Rs** (derived from the coefficients below; the LFE is not read by the downmix).
The producer is the GP (its effects image DMAs the mixbin results into this ring); that side was not reversed in this ticket.

**FIFO 0 (PCM).** Written by command 8: one DMA per EP frame, interleaved L R, 16-bit signed, 256 frames = 1024 bytes
(the 24-bit value shifted right by 8: the top 16 bits, truncated, no dither). Descriptor count = (256 << 4) | 1.
This feeds ACI channel 0 (CPU side `aci_init` 0x19AAD0). xemu asserts the same length (1024 B) for this write.

**FIFO 1 (S/PDIF).** Only overlay 3 (AC-3) writes it, with 16-bit words of the IEC 61937 burst (preamble words 0xF872, 0x4E1F in its code).
Not written in stereo or mono (the stereo and mono overlays only call command 8).

**Sync with the GP.** There is no handshake. Both run from the same audio frame clock; the only coupling is the ring half selector (the EP
flips its read half once per EP frame) and the fixed 256-sample frame. The EP's frame budget is 0xACDA0 timer ticks and it parks if it overruns.

## 8. The stereo path (overlay 5, 138 words)

Entry at P:0x304 with r0 = config pointer (0xBC0). In order:

```
save config pointer to X:0x700
for n in 0..4:  command 7 (r0 = 0x100*n, n0 = 0x100, n1 = n): X[0x100*n .. +255] = ring channel n   # 5 x 256 samples
Y[0]=1.0  Y[1]=0      Y[2]=0.7071  Y[3]=0.7071   Y[4]=0
Y[5]=1.0  Y[6]=0.7071 Y[7]=0       Y[8]=0       Y[9]=0.7071
if X[cfg+16] != 0:  for i in 0..9: Y[i] = round(Y[i] * X[cfg+17])          # optional gain; 0 in the image, so off
for i in 0..255:
    L[i] = sum_{n=0..4} Y[2n]   * ch_n[i]
    R[i] = sum_{n=0..4} Y[2n+1] * ch_n[i]
X[0x500+i] = L[i];  X[0x600+i] = R[i]         # stored through the limiter
command 8 (r0 = 0x500, n0 = 0x100, n1 = 0): interleaved 16-bit write of L, R to FIFO 0
command 8 (r0 = 0x600, n0 = 0x100, n1 = 1): returns at once (command 8 acts only for n1 = 0)
```

In formulas, with c = 0.7071 (0x5A8279, exactly 0.70710671 in 24-bit fraction):

```
L' = 1.0 * L  +  c * C  +  c * Ls
R' = 1.0 * R  +  c * C  +  c * Rs
```

This is the standard 5-channel stereo fold-down (centre and surrounds at -3 dB); the LFE is dropped. If the gain flag at config word 16 is set, all ten
coefficients are first multiplied by the gain at word 17 (about 0.794, -2 dB); the stock image has the flag at 0 and the CPU stereo set-up does not
set it, so the stock stereo output has unity gain.

Arithmetic: each output is a 56-bit accumulation of five 24x24 fractional products with the last product rounded (the DSP `macr`; convergent
rounding to 24 bits), stored into a 24-bit word through the limiter (saturation at plus/minus full scale), then truncated to 16 bits by the DMA (`>> 8`).
A host model: `acc = sum(c_k * x_k)` in exact integers, `y24 = sat24(round_nearest_even(acc))`, `y16 = y24 >> 8` (arithmetic shift).

**Mono (overlay 4, 125 words):** the same five channels, one accumulator with Y[0..4] = 0.5, 0.7071, 0.5, 0.3536, 0.3536
(L, C, R, Ls, Rs), the result written to both X:0x500 and X:0x600, the same command 8 write. The same optional gain rule applies (5 coefficients).

## 9. What a replacement must reproduce

- the per-frame start/halt handshake (C4 write, C5 bit 1);
- read the 5 input channels from ring half P:0x116, flip the half once per frame;
- the matrix above (formulas; coefficients as 24-bit fractions) and the 16-bit truncating interleaved FIFO 0 write of 1024 bytes per frame;
- the mailbox words the CPU may peek: P:4 (frame cycles), P:7 (frame counter), P:6 (overrun marker), the config mirror in X:0xBC0..;
- FIFO 1 untouched, or filled with silence of its own.

## 10. Forcing stereo: order of the stores (item 5)

- `0x1AECB0` (`g_dsound_audio_flags_override`) is in the writable DSOUND section; the image holds 0xFFFFFFFF; its only access in the whole XBE is the read at
  0x193E84 in the settings constructor 0x193E74. Nothing stock writes it.
- The constructor runs from 0x194993, which is called by DirectSoundCreate (0x194A9F). DirectSoundCreate is called by the sound init 0x29F10 at 0x29F3F. 0x29F10 is
  reached only through a data pointer (0x1F356C): Halo game start-up code, long after the XBE entry.
- The dev hooks run at the XBE entry: `kernel_init` (the single entry hook, docs/modules/build.md, D-arch-3) calls `ini_load`, which calls `hg_boot` first
  (`src/dev/hang.c`: "from asm ini_load: kernel_init ... before any D: I/O"), then `fx_ini_load` / `hg_ini`. All of that precedes Halo's main, hence 0x29F10.
- So a C store of 0 to 0x1AECB0 from `hg_boot` / `hg_ini` (or any C function reached from `ini_load`) lands before the settings constructor reads it. Not in asm:
  `kernel_init` and `ini_load` are asm-frozen (hang.c line 52). Value 0 gives flags 0: stereo, no Dolby Digital, no DTS, so the EP config is rewritten to mode 2 (section 4).
- When the override is valid XGetAudioFlags is skipped entirely, so the mono / stereo / AC-3 bits come only from the stored value (the AV pack adjustment is not applied).

## 11. A or B (recommendation)

**Recommend B: our own clean EP image that reimplements the stereo path.** Reasons:

1. The stereo path is small and fully read: one 138-word overlay plus a short frame loop and a loader subset (commands 0, 7, 8, 0xA, 0xB). A host model with a +-1 LSB check
   (S2) is easy to write from section 8.
2. Source we write can be committed, assembled with `dsp56300-asm` (MIT), and tested on the host with the `dsp56300-core` emulator in CI. Option A (patching the stock image) needs
   the stock bytes to test, and those can never be in the repo or in CI.
3. Free space in B is the whole of P (4096 words): the witness (heartbeat, font, modem) sits next to a ~250-word stereo path. In A the free P is the overlay window
   above P:0x38A (about 3.4k words) plus 56 words at P:0xC8..0xFF, and every witness call needs a patch of stock words and a hash check of the target.
4. B does not depend on any stock address, the stock timer budget (0xACDA0) or the AC-3 parts we will never run in dev and playtest.
5. The CPU can load B by writing EP P memory directly (0xFE85A000) after DirectSoundCreate, with EPRST held, as the design planned.

What B must keep from stock (section 9): the frame handshake, the ring half protocol, the 16-bit interleaved FIFO 0 write of 1024 bytes per frame, the matrix. The risk is the unseen GP
side of the ring (section 12): S1 should confirm on hardware that ring halves and FIFO 0 behave as read here, with a silence-only image first. A is the fallback if the ring protocol
turns out to have a hidden dependency: replace one instruction of the frame loop (section 5) by a jump to a stub in P:0xC8..0xFF that calls our witness code in P:0x400 and then runs the replaced
instruction; the stock stereo path stays untouched.

## 12. Unknowns (not read in #605)

- The GP side of the ring: which GP code writes the five channels and when it flips halves (Halo's effects image is 0x3A5C bytes at .rdata 0x1DCA38, loaded at 0x2A02E).
- Whether the CPU or the GP image ever writes config words 16 and 17 at run time (the EP init does not).
- The AC-3 overlays (0..3) and the encoder parameter words; the LFE routing in AC-3 mode.
- The meaning of bit 10 of C5 (polled by the loader's wait) and of table word 15.
- Whether the EP reaches main RAM through DMA while the CPU is wedged on an NV2A read (S0 / S7 in #604 test this).

## 13. Real-silicon DSP2420 measurements & safety rules (2026-12-19, #763)

Prose and summary measurements only (zero stock Dolby/Microsoft microcode bytes).

| Property | Real-silicon value | Basis / Notes |
| --- | --- | --- |
| EP core identity | Parthus MediaStream `DSP2420` ("Mozart") | DSP56300-compatible 24-bit core |
| Confirmed EP clock | **133.31 MHz** | 9/11 live reads of `P:0x0004`/`0x0005`/`0x0007` locked at `711,000.0 ± 0.4` cycles/frame × `187.5 Hz` (matches `0xACDA0 = 708,000` overrun guard in §5; corrects XboxDevWiki's 160 MHz figure) |
| Live 5.1 AC3 total EP load | `~609,000 / 711,000` cycles/frame (**`~85.6%`**) | Owner-confirmed 5.1 AC3: stock mixing/effects + Dolby Digital 5.1 AC3 encoder combined; leaves **`~102,000` cycles/frame (`~14.4%` spare headroom)** |
| Co-host watchdog overhead | `~70` cycles/frame (**`0.0098%`**) | Runs once per `5.33 ms` EP frame (>1,400× margin against spare headroom); Stereo baseline delta TBD |
| `P:` memory | 4,096w RW SRAM (`0xFE85A000..0xFE85DFFC`) | `P:$012E..$017F` = 82w zero RW cave (`0xFE85A4B8..0xFE85A5FC`); `P:$0171..$017F` = writable P-RAM mailbox/save via `movem`; `P:$01A3..$02DF` = 317w immutable kernel span (excl. hook CRC-32 `0xA14F63EC`) |
| `X:` memory | 3,072w max `0xBFF` | `X:$0FC0..$0FFF` **does not exist / is non-writable** on silicon (co-host mailbox relocated to `P:$0171..$017F` via `movem`) |
| `Y:` memory | 256w | Unchanged |

### Verified Hook & Reset Safety Rules
- **Never assert AC'97 codec cold reset** on a running codec (causes a freeze requiring physical cold power-cycle).
- **Never poke `EPRST = 0` over Wi-Fi** (desyncs the 5.1 AC3 decoder and requires a cold power-cycle).
- **Boot ROM overwrite warning (§2):** `EPRST = 0 -> 3` runs the EP boot ROM, which copies scratch words `0..0x7FF` into `P:0..0x7FF`, overwriting live-patched `P:$012E..$017F` caves and trampolines. This explains why live `EPRST = 0 -> 3` splice tests rolled back cleanly with `P_EP_TICKS == 0`.
- **Verified 1-word hook sites:** `P:$002B` (`P7 += 1`, 187.5 Hz frame loop) and `P:$0008` (reset entry) are verified 1-word, non-branch, non-PC-relative, non-SR/stack instructions identical across Stereo and 5.1 AC3 snapshots. Lock-free single-word splice at `P:$002B` (without touching `EPRST`) is verified live on silicon (`31,254` ticks, owner 5.1 AC3 listen PASS, stall latch PASS).

### GP vs EP Real-Silicon Comparison (2026-12-19, #763)

Measured live on retail Xbox silicon using a non-blocking `rts`-returning trampoline at `GP P:0x0164` (immediately after `X:$FFFFC5` SOF ack; `5,744` clean ticks, 8/8 samples locked, zero jitter, restored & wiped with zero audio break).

| Property | GP (`0xFE830000`) | EP (`0xFE850000`) | Notes / Ratio |
| --- | --- | --- | --- |
| Confirmed clock | **133.314 MHz** | **133.31 MHz** | `frame_delta` via `X:$FFFFB3` locked at `88,874..88,878` (median `88,876`) vs EP `711,000 / 8 = 88,875` (**8:1** lockstep to 1 cycle; disproves XboxDevWiki's 160 MHz figure for both GP and EP) |
| Core-vs-timer self-check | `rep #2000; nop` = **`2,013` ticks** (8/8, zero jitter) | Matches `0xACDA0 = 708,000` guard | ~13 cycles overhead confirms **1:1 core-to-timer ratio** (160 MHz core vs 133 MHz timer would read `~1,678`) |
| Audio block cadence | 32 samples / `1,500 Hz` (`666.7 µs`) | 256 samples / `187.5 Hz` (`5.33 ms`) | Fixed `48 kHz` MCPX APU hardware cadence, unrelated to video FPS (1 AC-3 frame = 6 EP frames = 1,536 samples = `32 ms`) |
| `X:` RAM | `0x0000..0x0FFF` (**4,096w**, 16 KB) + live audio window `0x1400..0x15FF` (`0xFE835000`) | `0x0000..0x0BFF` (**3,072w**, 12 KB) | **GP +33% `X:`** |
| `Y:` RAM | `0x0000..0x07FF` (**2,048w**, 8 KB) | `0x0000..0x00FF` (**256w**, 1 KB) | **GP 8× `Y:`** |
| `P:` RAM | `0x0000..0x0FFF` (**4,096w**, 16 KB) | `0x0000..0x0FFF` (**4,096w**, 16 KB) | GP has a zero RW cave at `P:0x0700..0x07FF` |
| Peripherals | `GPRST=0xFE83FFFC` = `3`, SOF `X:$FFFFC5`, timer `X:$FFFFB3` | `EPRST=0xFE85FFFC` = `3`, SOF `X:$FFFFC5`, timer `X:$FFFFB3` | Identical polarity and offsets |

### Additional GP & Recovery-Role Safety Rules
- **Never park the GP in an infinite loop** (blocks Halo/MCPX sync and hard-locks the console; always use a returning trampoline).
- **EP is a witness, not a recovery actuator** (`task-280` audit): EP microcode has no SMI/NMI/reset/SMBus path; APU IRQ is line 5 (masked under `cli`).
