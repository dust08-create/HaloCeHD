// H720 #805: where the kernel's system time starts from. Pure functions on plain integers, so the kernel (core/clock.cpp) and the host test
// (tests/unit/system_time_sim.cpp) compile the same code. Times are 100 ns units since 1601-01-01 (the NT time, KeSystemTime's unit).
//
// The sources, in order: the time a quick restart kept (the clock tick saves it in the persisted section), the host kernel's time from the hand-over record
// (version 4), the clock chip, the date and time the kernel was built. The first one that is a plausible date (year 2020 to 2099) is taken; the build's date
// is always plausible, and the last resort is the start of 2020, so the time is never 0. The clock chip is only read.
#pragma once

// The build's date and time, in the form of the compiler's __DATE__ / __TIME__. A fixed text, not the compiler's clock, so two builds of the same source are
// byte-identical (reproducible build). Move it by hand when the kernel is worth a later last-resort clock value, or pass -DXK_BUILD_DATE / -DXK_BUILD_TIME.
#ifndef XK_BUILD_DATE
#define XK_BUILD_DATE "Dec 14 2026"
#endif
#ifndef XK_BUILD_TIME
#define XK_BUILD_TIME "00:00:00"
#endif

namespace xk::core {

constexpr long long SYSTEM_TIME_2020 = 132223104000000000LL; // 2020-01-01 00:00:00
constexpr long long SYSTEM_TIME_2100 = 157469184000000000LL; // 2100-01-01 00:00:00 (the first instant that is no longer plausible)

constexpr unsigned char TIME_FROM_KEPT = 1, TIME_FROM_RECORD = 2, TIME_FROM_CHIP = 3, TIME_FROM_BUILD = 4, TIME_FROM_FLOOR = 5;
constexpr unsigned char TIME_OK_KEPT = 1, TIME_OK_RECORD = 2, TIME_OK_CHIP = 4, TIME_OK_BUILD = 8; // which of the candidates were plausible

static inline bool SystemTimePlausible(long long T) {
    return T >= SYSTEM_TIME_2020 && T < SYSTEM_TIME_2100;
}

// The NT time of a calendar date (proleptic Gregorian, no leap seconds); 0 for fields out of range.
static inline long long SystemTimeFromDate(int Year, int Month, int Day, int Hour, int Minute, int Second) {
    if (Year < 1601 || Year > 9999 || Month < 1 || Month > 12 || Day < 1 || Day > 31 || Hour < 0 || Hour > 23 || Minute < 0 || Minute > 59 || Second < 0 || Second > 59)
        return 0;
    long long y = Year - (Month <= 2), era = y / 400, yoe = y - era * 400;
    long long doy = (153 * (Month + (Month > 2 ? -3 : 9)) + 2) / 5 + Day - 1;
    long long doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    long long days = era * 146097 + doe - 719468; // days since 1970-01-01
    return ((days + 134774) * 86400 + Hour * 3600 + Minute * 60 + Second) * 10000000LL;
}

// The compiler's __DATE__ ("Dec 12 2026", the day padded with a space) and __TIME__ ("20:24:31"); 0 when either is not in that form.
static inline long long SystemTimeFromBuild(const char *Date, const char *Time) {
    static const char months[] = "JanFebMarAprMayJunJulAugSepOctNovDec";
    int month = 0;
    for (int m = 0; m < 12 && !month; m++) {
        if (Date[0] == months[m * 3] && Date[1] == months[m * 3 + 1] && Date[2] == months[m * 3 + 2])
            month = m + 1;
    }
    auto digit = [](char c) { return c >= '0' && c <= '9' ? c - '0' : -1; };
    int d1 = Date[4] == ' ' ? 0 : digit(Date[4]), d2 = digit(Date[5]);
    int y1 = digit(Date[7]), y2 = digit(Date[8]), y3 = digit(Date[9]), y4 = digit(Date[10]);
    int h1 = digit(Time[0]), h2 = digit(Time[1]), i1 = digit(Time[3]), i2 = digit(Time[4]), s1 = digit(Time[6]), s2 = digit(Time[7]);
    if (!month || Date[3] != ' ' || Date[6] != ' ' || Time[2] != ':' || Time[5] != ':' || d1 < 0 || d2 < 0 || y1 < 0 || y2 < 0 || y3 < 0 || y4 < 0 || h1 < 0 || h2 < 0 ||
        i1 < 0 || i2 < 0 || s1 < 0 || s2 < 0)
        return 0;
    return SystemTimeFromDate(y1 * 1000 + y2 * 100 + y3 * 10 + y4, month, d1 * 10 + d2, h1 * 10 + h2, i1 * 10 + i2, s1 * 10 + s2);
}

struct SYSTEM_TIME_CHOICE {
    long long Time;
    unsigned char Source; // TIME_FROM_*
    unsigned char Flags;  // TIME_OK_*: the candidates that were plausible
};

// Kept: the time a quick restart kept (0 = none). Record: the host kernel's, from the hand-over record (0 = none). Chip: the clock chip's (0 = its fields were no
// date). Build: the build's date.
static inline SYSTEM_TIME_CHOICE ChooseSystemTime(long long Kept, long long Record, long long Chip, long long Build) {
    SYSTEM_TIME_CHOICE c = {0, 0, 0};
    c.Flags = (SystemTimePlausible(Kept) ? TIME_OK_KEPT : 0) | (SystemTimePlausible(Record) ? TIME_OK_RECORD : 0) | (SystemTimePlausible(Chip) ? TIME_OK_CHIP : 0) |
              (SystemTimePlausible(Build) ? TIME_OK_BUILD : 0);
    if (c.Flags & TIME_OK_KEPT) {
        c.Time = Kept;
        c.Source = TIME_FROM_KEPT;
    } else if (c.Flags & TIME_OK_RECORD) {
        c.Time = Record;
        c.Source = TIME_FROM_RECORD;
    } else if (c.Flags & TIME_OK_CHIP) {
        c.Time = Chip;
        c.Source = TIME_FROM_CHIP;
    } else if (c.Flags & TIME_OK_BUILD) {
        c.Time = Build;
        c.Source = TIME_FROM_BUILD;
    } else {
        c.Time = SYSTEM_TIME_2020;
        c.Source = TIME_FROM_FLOOR;
    }
    return c;
}

// The time a quick restart kept: the clock tick saved Time at the PM timer reading SavedPm (3.375 MHz, 32 bits); the restart reads the timer again (NowPm) and the
// time between the two is added when it is under 5 minutes (the timer wraps after 21 minutes, so a longer gap cannot be told from a shorter one).
static inline long long KeptSystemTime(long long Time, unsigned long SavedPm, unsigned long NowPm) {
    unsigned long elapsed = NowPm - SavedPm;
    if (elapsed < 0x40000000UL)
        Time += (long long)elapsed * 80 / 27; // 10^7 / 3375000 = 80 / 27 units of 100 ns per tick
    return Time;
}

} // namespace xk::core
