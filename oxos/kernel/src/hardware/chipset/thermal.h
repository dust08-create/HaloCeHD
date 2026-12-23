// Custom OXOS thermal telemetry & fan curve (CPU 60 C, board 55 C, HDD 50 C, 40% floor).
// Pure integer logic so kernel and host unit tests compile the exact same curve and SMART parser.
#pragma once
#include <runtime/types.h>

namespace xk::hardware::chipset {

constexpr ULONG H720_THERMAL_MAGIC = 0x31543748; // "H7T1"

struct H720_THERMAL_BLOCK {
    ULONG Magic;        // 0x00 'H7T1'
    ULONG Size;         // 0x04 sizeof(H720_THERMAL_BLOCK) = 0x30 (48 B)
    UCHAR CpuC;         // 0x08 latest CPU die temp (C; ADM1032 0x98/0x01 or SMC 0x20/0x09; 0 = unread)
    UCHAR BoardC;       // 0x09 latest board/ambient temp (C; ADM1032 0x98/0x00 or SMC 0x20/0x0A)
    UCHAR HddC;         // 0x0A latest ATA SMART 194/190 temp (C; 0 = unread/unsupported)
    UCHAR FanRead;      // 0x0B SMC 0x10 readback duty (0..50 -> 0..100%)
    UCHAR FanCmd;       // 0x0C commanded SMC 0x06 duty (0..50 -> 0..100%)
    UCHAR TargetCpuC;   // 0x0D default 60 C (mod menu / pokeable)
    UCHAR TargetBoardC; // 0x0E default 55 C (mod menu / pokeable)
    UCHAR TargetHddC;   // 0x0F default 50 C (mod menu / pokeable)
    UCHAR FloorDuty;    // 0x10 default 20 (40%, SMC 2% steps 10..50; mod menu / pokeable)
    UCHAR Mode;         // 0x11 1 = active curve, 0 = stock SMC auto, 2 = failsafe 100%
    UCHAR SmartState;   // 0x12 0 = pending, 1 = ok, 2 = unsupported, 3 = disabled_err, 4 = busy_skip
    UCHAR ConsecErrs;   // 0x13 consecutive SMBus read errors
    UCHAR PeakCpuC;     // 0x14 session peak CPU C
    UCHAR PeakBoardC;   // 0x15 session peak board C
    UCHAR PeakHddC;     // 0x16 session peak HDD C
    UCHAR PeakFanCmd;   // 0x17 session peak commanded duty (0..50)
    ULONG Samples;      // 0x18 total thermal ticks completed
    ULONG SmartSamples; // 0x1C successful ATA SMART temp reads
    ULONG SmartFails;   // 0x20 failed ATA SMART reads
    ULONG SmbErrors;    // 0x24 total SMBus thermal errors
    ULONG BusySkips;    // 0x28 SMBus-busy skips
    ULONG Flags;        // 0x2C bit 0 = valid temp, bit 1 = valid SMART, bit 2 = failsafe seen, bit 3 = ADM1032 (0x98)
};
static_assert(sizeof(H720_THERMAL_BLOCK) == 0x30);

static inline UCHAR ThermalClampU8(UCHAR v, UCHAR lo, UCHAR hi) {
    return v < lo ? lo : v > hi ? hi : v;
}

// Linear ramp from floor at (target - 6 C) to 100% (duty 50) at (target + 6 C), reaching midpoint (70% for 40% floor) at target.
static inline UCHAR ThermalSensorDemand(UCHAR temp, UCHAR target, UCHAR floor) {
    if (!temp)
        return floor;
    ULONG start = target > 6 ? (ULONG)(target - 6) : 0;
    ULONG full = (ULONG)target + 6;
    if (temp <= start)
        return floor;
    if (temp >= full)
        return 50;
    ULONG span = full - start;
    return (UCHAR)(floor + ((ULONG)(temp - start) * (50u - floor) + span / 2) / span);
}

// Compute next commanded SMC duty (0..50) with immediate ramp-up, 2 C / 4% hysteresis, and -2% per tick ramp-down.
static inline UCHAR ThermalComputeDuty(H720_THERMAL_BLOCK &b, UCHAR cpuC, UCHAR boardC, UCHAR hddC) {
    UCHAR floor = ThermalClampU8(b.FloorDuty ? b.FloorDuty : 20, 10, 50);
    UCHAR tCpu = ThermalClampU8(b.TargetCpuC ? b.TargetCpuC : 60, 40, 75);
    UCHAR tBoard = ThermalClampU8(b.TargetBoardC ? b.TargetBoardC : 55, 35, 70);
    UCHAR tHdd = ThermalClampU8(b.TargetHddC ? b.TargetHddC : 50, 35, 60);
    bool crit = b.ConsecErrs >= 5 || (cpuC && cpuC >= tCpu + 12) || (boardC && boardC >= tBoard + 10) || (hddC && hddC >= tHdd + 10);
    if (crit) {
        b.Mode = 2;
        b.Flags |= 4u;
        return 50;
    }
    if (b.Mode == 2 && b.ConsecErrs == 0 && cpuC < tCpu + 8 && boardC < tBoard + 6 && hddC < tHdd + 6)
        b.Mode = 1;
    UCHAR dCpu = ThermalSensorDemand(cpuC, tCpu, floor);
    UCHAR dBoard = ThermalSensorDemand(boardC, tBoard, floor);
    UCHAR dHdd = ThermalSensorDemand(hddC, tHdd, floor);
    UCHAR want = dCpu > dBoard ? dCpu : dBoard;
    if (dHdd > want)
        want = dHdd;
    if (want < floor)
        want = floor;
    UCHAR prev = b.FanCmd;
    UCHAR next = (prev < floor || want > prev) ? want : (want + 2 <= prev ? (UCHAR)(prev - 1) : prev);
    return ThermalClampU8(next, floor, 50);
}

// Parse 512-byte ATA SMART READ DATA (0xB0/0xD0) sector: verify checksum mod 256 == 0, prefer attr 194 (0xC2), fallback 190 (0xBE).
static inline UCHAR SmartParseTempC(const UCHAR sector[512]) {
    UCHAR sum = 0;
    for (ULONG i = 0; i < 512; i++)
        sum = (UCHAR)(sum + sector[i]);
    if (sum != 0)
        return 0;
    UCHAR t194 = 0, t190 = 0;
    for (ULONG i = 0; i < 30; i++) {
        const UCHAR *e = sector + 2 + i * 12;
        UCHAR id = e[0], raw = e[5];
        if (id == 194 && raw >= 10 && raw <= 85)
            t194 = raw;
        else if (id == 190 && raw >= 10 && raw <= 85)
            t190 = raw;
    }
    return t194 ? t194 : t190;
}

} // namespace xk::hardware::chipset
