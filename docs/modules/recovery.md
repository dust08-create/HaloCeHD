# recovery

## Purpose

The console-side half of the crash-proof recovery work (#763, design attempt 3). Today it holds only the H0 probe harness (#764), dev flavour only (D-arch-245: nothing in release or playtest, release bytes 0). The recovery slices (S1 to S9 of #763) add their code here.

## Owns

`src/dev/rl.c`. One call site in `src/pf.c` (`pf_pmc_boot` calls `rl_boot`: the only dev-only function that kernel_init reaches, before `install_cold_boot_handler` overwrites HalReturnToFirmware) and one in `src/dev/telem.c` (`telem_net_tick` calls `rl_service` when `rl_req` is set). No asm (D-arch-129).

## Rules

- D-arch-248 (#764): `xbx relaunch [XBE]` is a permanent dev-build feature, the way agents deploy a build (`xbx put`, then `xbx relaunch NAME --tag TAG`). Dev only. The request is poked cells, not an xl op: `rl_name` (xbe path relative to the running image's folder, so `h720dev\xbx\x.xbe` works, empty = ourselves, a leading backslash = absolute device path), `rl_mask`, `rl_drill`, and `rl_req` written last (1 relaunch, 2 snapshot now). The game thread builds a LaunchDataPage (persisted 4 KB page from `dv_contig_alloc`, taken at request time, never at boot: #668's boot arena hung a quick reboot), puts HalReturnToFirmware's stock six bytes back (saved by `rl_boot` before the cold-boot trap) and calls it with routine 2. Never the kernel restart 0x8001DF90 (#668 drill 3b locked). Refusals set `rl_st=2` and `rl_err` (3 profiler IDT hook on, 4 slow-disk hook on, 2 bytes not saved, 6 no page); xbx reads them when the old boot is still answering after 2 s.
- Why the trap restore is safe: the "patched memory setup" is (a) the XBE-side patches (PATCH_MEM_HANDLER and the rest), which a new image reloads, and (b) the MmAllocateContiguousMemory limit constant in the kernel (`patch_mem_limit_signature`), which survives a quick reboot (the kernel image does) and is skipped when found already widened (#669 read 0x7FCF live). Cold boots still refuse allocations above 64 MB until the patch runs; a quick reboot keeps them allowed. The quick reboot ran under the production path in #668 (KeBugCheck patch at kernel_init, arena at 76 MB, video and game fine).
- The LaunchData area (+0x400 of the page): magic `H7RL`, drill, snapshot mask, relaunch count. A page without the magic (dashboard) gives the defaults (mask 0: no register is read; drill 0).
- Snapshot page `rl_snap` (peekable by symbol: `xbx peek rl_snap:128`): `[0]` 'SNAP' (written last), version, group mask, entries, TSC cycles, 0 = kernel_init / 1 = poke, then (address, value) pairs. Opt-in (t764dev2 froze at the menu load with the groups on by default, so the default mask is 0 and a normal boot reads no register): `xbx relaunch --snap` asks for APU, NIC, OHCI x2, AC97 at the next boot; NV2A only when the mask asks (`xbx relaunch --snap-gpu` or `rl_mask=0x1F` then `rl_req=2` with the GPU known alive). Plain loads of registers with no read side effects; no PCI config access (never 00:00.1 / .2).
- Drill selector: `rl_drill` rides to the next boot in the LaunchData area; `rl_boot` reads it into `rl_drill_in` and switches on it (no drill yet).
- Cost: dev image +2240 B (static snapshot page and code); release 0, playtest 0. Boot: about 50 volatile loads. SIMD n/a (boot-time reads, a relaunch).
