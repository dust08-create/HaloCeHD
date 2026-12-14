// Host check of where the system time starts from (kernel/src/core/system_time.h: the very code core/clock.cpp runs): the date arithmetic against known NT times,
// the build's date text, the plausible range, the order of the sources, the gap added after a quick restart, and that the result is never 0. H720 #805.
// Built like the other sims (tools/hosttest/main.go): a Windows console program, no C library.
#include <core/system_time.h>

typedef unsigned char u8;
typedef unsigned int u32;
typedef unsigned long long u64;
extern "C" {
__declspec(dllimport) void *__stdcall GetStdHandle(u32);
__declspec(dllimport) int __stdcall WriteFile(void *, const void *, u32, u32 *, void *);
__declspec(dllimport) void __stdcall ExitProcess(u32);
}
static void out(const char *s) { u32 n = 0, w; while (s[n]) n++; WriteFile(GetStdHandle((u32)-11), s, n, &w, nullptr); }
static void outn(const char *label, u64 v) {
    char b[24]; int i = 23; b[i] = 0; if (!v) b[--i] = '0'; while (v) { b[--i] = (char)('0' + v % 10); v /= 10; }
    out(label); out(b + i); out("\n");
}
static int failures;
#define CHECK(c, label) do { if (!(c)) { failures++; if (failures < 12) outn("FAIL " label " line ", __LINE__); } } while (0)

using namespace xk::core;
typedef long long i64;

static void dates() {
    // 1601-01-01 is 0; 1970-01-01 is 116444736000000000 (the NT epoch offset every FILETIME conversion uses)
    CHECK(SystemTimeFromDate(1601, 1, 1, 0, 0, 0) == 0 + 0, "1601-01-01 is time 0 (below the floor, but the arithmetic is right)");
    CHECK(SystemTimeFromDate(1970, 1, 1, 0, 0, 0) == 116444736000000000LL, "1970-01-01");
    CHECK(SystemTimeFromDate(2020, 1, 1, 0, 0, 0) == SYSTEM_TIME_2020, "2020-01-01 is the lower bound constant");
    CHECK(SystemTimeFromDate(2100, 1, 1, 0, 0, 0) == SYSTEM_TIME_2100, "2100-01-01 is the upper bound constant");
    CHECK(SystemTimeFromDate(2000, 3, 1, 0, 0, 0) - SystemTimeFromDate(2000, 2, 28, 0, 0, 0) == 2 * 86400 * 10000000LL, "2000 is a leap year");
    CHECK(SystemTimeFromDate(2100, 3, 1, 0, 0, 0) - SystemTimeFromDate(2100, 2, 28, 0, 0, 0) == 1 * 86400 * 10000000LL, "2100 is not");
    CHECK(SystemTimeFromDate(2026, 12, 12, 20, 24, 31) - SystemTimeFromDate(2026, 12, 12, 0, 0, 0) == (20 * 3600 + 24 * 60 + 31) * 10000000LL, "time of day");
    // 2024-02-29 12:00 is 1520.5 days after 2020-01-01 (366 + 365 * 3 days, then 31 + 28)
    CHECK(SystemTimeFromDate(2024, 2, 29, 12, 0, 0) == SYSTEM_TIME_2020 + 15205LL * 86400 * 1000000LL, "2024-02-29 12:00");
    CHECK(SystemTimeFromDate(2020, 0, 1, 0, 0, 0) == 0 && SystemTimeFromDate(2020, 13, 1, 0, 0, 0) == 0 && SystemTimeFromDate(2020, 1, 0, 0, 0, 0) == 0 &&
          SystemTimeFromDate(2020, 1, 32, 0, 0, 0) == 0 && SystemTimeFromDate(2020, 1, 1, 24, 0, 0) == 0 && SystemTimeFromDate(2020, 1, 1, 0, 60, 0) == 0 &&
          SystemTimeFromDate(2020, 1, 1, 0, 0, 60) == 0 && SystemTimeFromDate(1500, 1, 1, 0, 0, 0) == 0, "fields out of range give 0");
    // day by day over several years: each day is exactly one day after the one before (the month lengths the function does not check are skipped by Day <= 28)
    i64 prev = SystemTimeFromDate(2019, 12, 31, 0, 0, 0);
    bool ok = true;
    for (int y = 2020; y <= 2030; y++) {
        for (int m = 1; m <= 12; m++) {
            static const int len[12] = {31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};
            int n = len[m - 1] + (m == 2 && ((y % 4 == 0 && y % 100 != 0) || y % 400 == 0));
            for (int d = 1; d <= n; d++) {
                i64 t = SystemTimeFromDate(y, m, d, 0, 0, 0);
                if (t - prev != 86400 * 10000000LL) ok = false;
                prev = t;
            }
        }
    }
    CHECK(ok, "every day from 2020 to 2030 follows the one before by exactly one day");
}

static void build() {
    CHECK(SystemTimeFromBuild("Dec 12 2026", "20:24:31") == SystemTimeFromDate(2026, 12, 12, 20, 24, 31), "the build's text");
    CHECK(SystemTimeFromBuild("Jan  5 2027", "00:00:00") == SystemTimeFromDate(2027, 1, 5, 0, 0, 0), "a day padded with a space");
    CHECK(SystemTimeFromBuild("Feb 29 2028", "23:59:59") == SystemTimeFromDate(2028, 2, 29, 23, 59, 59), "a leap day");
    static const char *names[12] = {"Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"};
    for (int m = 0; m < 12; m++) {
        char text[12] = {names[m][0], names[m][1], names[m][2], ' ', '1', '5', ' ', '2', '0', '2', '6', 0};
        CHECK(SystemTimeFromBuild(text, "01:02:03") == SystemTimeFromDate(2026, m + 1, 15, 1, 2, 3), "each month's name");
    }
    CHECK(SystemTimeFromBuild("Xyz 12 2026", "20:24:31") == 0 && SystemTimeFromBuild("Dec 12 2026", "20-24-31") == 0 && SystemTimeFromBuild("Dec-12-2026", "20:24:31") == 0 &&
          SystemTimeFromBuild("Dec 1x 2026", "20:24:31") == 0 && SystemTimeFromBuild("Dec 12 2026", "2a:24:31") == 0 && SystemTimeFromBuild("Dec 32 2026", "20:24:31") == 0, "a malformed text gives 0");
}

static void choice() {
    const i64 build = SystemTimeFromDate(2026, 12, 12, 20, 0, 0), chip = SystemTimeFromDate(2026, 12, 13, 8, 0, 0), rec = SystemTimeFromDate(2026, 12, 14, 9, 0, 0),
              kept = SystemTimeFromDate(2026, 12, 15, 10, 0, 0);
    SYSTEM_TIME_CHOICE c = ChooseSystemTime(kept, rec, chip, build);
    CHECK(c.Source == TIME_FROM_KEPT && c.Time == kept && c.Flags == 15, "a kept time first");
    c = ChooseSystemTime(0, rec, chip, build);
    CHECK(c.Source == TIME_FROM_RECORD && c.Time == rec && c.Flags == (TIME_OK_RECORD | TIME_OK_CHIP | TIME_OK_BUILD), "then the host's time");
    c = ChooseSystemTime(0, 0, chip, build);
    CHECK(c.Source == TIME_FROM_CHIP && c.Time == chip, "then the clock chip");
    c = ChooseSystemTime(0, 0, 0, build);
    CHECK(c.Source == TIME_FROM_BUILD && c.Time == build, "then the build's date");
    c = ChooseSystemTime(0, 0, 0, 0);
    CHECK(c.Source == TIME_FROM_FLOOR && c.Time == SYSTEM_TIME_2020 && c.Flags == 0, "then the floor");
    // an implausible candidate is passed over, whatever it is
    const i64 bad[] = {0, 1, SYSTEM_TIME_2020 - 1, SYSTEM_TIME_2100, SYSTEM_TIME_2100 + 1, -5, 0x7FFFFFFFFFFFFFFFLL, SystemTimeFromDate(2001, 1, 1, 0, 0, 0), SystemTimeFromDate(2019, 12, 31, 23, 59, 59)};
    for (i64 b : bad) {
        c = ChooseSystemTime(b, b, b, build);
        CHECK(c.Source == TIME_FROM_BUILD && c.Time == build, "an implausible time is not taken");
        c = ChooseSystemTime(kept, b, b, b);
        CHECK(c.Source == TIME_FROM_KEPT, "kept alone");
        c = ChooseSystemTime(b, rec, b, b);
        CHECK(c.Source == TIME_FROM_RECORD, "record alone");
        c = ChooseSystemTime(b, b, chip, b);
        CHECK(c.Source == TIME_FROM_CHIP, "chip alone");
        c = ChooseSystemTime(b, b, b, b);
        CHECK(c.Source == TIME_FROM_FLOOR && c.Time != 0, "nothing plausible: the floor, not 0");
    }
    CHECK(SystemTimePlausible(SYSTEM_TIME_2020) && SystemTimePlausible(SYSTEM_TIME_2100 - 1) && !SystemTimePlausible(SYSTEM_TIME_2020 - 1) && !SystemTimePlausible(SYSTEM_TIME_2100), "the range is [2020, 2100)");
    // never 0, over a sweep of every kind of input
    bool never0 = true;
    const i64 all[] = {0, build, chip, bad[3], -1, SYSTEM_TIME_2020, SYSTEM_TIME_2100 - 1};
    for (i64 a : all) for (i64 b : all) for (i64 d : all) for (i64 e : all)
        if (ChooseSystemTime(a, b, d, e).Time == 0 || !SystemTimePlausible(ChooseSystemTime(a, b, d, e).Time)) never0 = false;
    CHECK(never0, "the chosen time is always a plausible date");
}

static void kept() {
    const i64 t = SystemTimeFromDate(2026, 12, 12, 20, 0, 0);
    CHECK(KeptSystemTime(t, 1000, 1000) == t, "no gap");
    CHECK(KeptSystemTime(t, 1000, 1000 + 3375000) == t + 10000000LL, "one second is 10^7 units");
    CHECK(KeptSystemTime(t, 0xFFFFFF00UL, 0x00000100UL) == t + 512LL * 80 / 27, "the 32-bit timer wrapping between the two");
    CHECK(KeptSystemTime(t, 1000, 1000 + 0x3FFFFFFFUL) > t + 3000000000LL, "a gap just under 5 minutes is added");
    CHECK(KeptSystemTime(t, 1000, 1000 + 0x40000000UL) == t, "a gap of 5 minutes or more is not added");
    CHECK(KeptSystemTime(t, 1000, 999) == t, "a timer that went backwards (reset) adds nothing");
}

extern "C" void Start() {
    dates();
    build();
    choice();
    kept();
    outn("failures: ", (u64)failures);
    out(failures ? "FAIL\n" : "PASS\n");
    ExitProcess(failures ? 1 : 0);
}
