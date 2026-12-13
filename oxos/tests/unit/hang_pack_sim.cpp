// Host check of the hang samples' CMOS packing (kernel/src/diagnostics/hang_pack.h: the very code boot_marks.cpp runs): real addresses, every single bit of both
// samples in both slots, and the documented loss (the module range 0xB0000000 reads back as 0x80000000, bits 27 to 30 and 28 to 30 are not kept).
// Built like disk_write_sim.cpp (tools/hosttest/main.go): a Windows console program, no C library.
#include <diagnostics/hang_pack.h>

using namespace xk::diagnostics;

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

static void roundTrip(unsigned long e0, unsigned long e1, unsigned long want0, unsigned long want1) {
    u8 cmos[7];
    HangPackSamples(e0, e1, cmos);
    unsigned long r0, r1;
    HangUnpackSamples(cmos, &r0, &r1);
    CHECK(r0 == want0, "older sample");
    CHECK(r1 == (want1 & ~3ul), "older sample's second (26 bits: its two lowest bits are not kept)");
    CHECK(!(cmos[5] & 0xC0), "bits 6 and 7 of the byte for CMOS 0x7D are never used");
}

extern "C" void Start() {
    // the real addresses: Halo's graphics wait loop (0x18CC52 was read back as 0x10CC52 once: bit 19), a kernel address, a module address (documented loss)
    roundTrip(0x0018CC52, 0x0018CC74, 0x0018CC52, 0x0018CC74);
    roundTrip(0x0018CC74, 0x0018CC52, 0x0018CC74, 0x0018CC52);
    roundTrip(0x0018CC52, 0x0018CC52, 0x0018CC52, 0x0018CC52);
    roundTrip(0x8002A516, 0x0018CC52, 0x8002A516, 0x0018CC52);
    roundTrip(0x0018CC52, 0x8002A516, 0x0018CC52, 0x8002A516);
    roundTrip(0xB0012345, 0xB0012345, 0x80012345, 0x80012345); // the module range: bits 28 to 30 are not kept
    roundTrip(0x0018CC52, 0xB0012345, 0x0018CC52, 0x80012345);
    roundTrip(0, 0, 0, 0);
    roundTrip(0x07FFFFFF, 0x07FFFFFF, 0x07FFFFFF, 0x07FFFFFF);
    roundTrip(0x87FFFFFF, 0x87FFFFFF, 0x87FFFFFF, 0x87FFFFFF);
    // every bit alone, in both slots, with the other slot holding a pattern that must stay as it is
    for (int bit = 0; bit < 32; bit++) {
        unsigned long v = 1ul << bit, kept = (bit <= 26 || bit == 31) ? v : 0;
        roundTrip(v, 0x0018CC52, kept, 0x0018CC52);
        roundTrip(0x0018CC52, v, 0x0018CC52, kept);
        roundTrip(v, 0x87654321 & 0x87FFFFFF, kept, 0x87654321 & 0x87FFFFFF);
        roundTrip(0x07A5A5A5, v, 0x07A5A5A5, kept);
    }
    // 54 of the 56 bits of the 7 CMOS bytes are used (all but bits 6 and 7 of the byte for 0x7D, record bits 46 and 47): setting each alone gives a different
    // pair that packs back to the same bytes; bits 46 and 47 alone unpack to nothing
    for (int bit = 0; bit < 56; bit++) {
        u8 c[7] = {0, 0, 0, 0, 0, 0, 0};
        c[bit >> 3] = (u8)(1u << (bit & 7));
        unsigned long a, b;
        HangUnpackSamples(c, &a, &b);
        u8 back[7];
        HangPackSamples(a, b, back);
        bool same = true;
        for (int i = 0; i < 7; i++) same &= back[i] == c[i];
        if (bit == 46 || bit == 47) {
            CHECK(a == 0 && b == 0, "bits 46 and 47 are not part of any sample");
            continue;
        }
        CHECK(same, "the 54 used bits of the record come back");
    }
    {   // every input bit pattern that could set it: all ones in both samples
        u8 c[7];
        HangPackSamples(0xFFFFFFFFul, 0xFFFFFFFFul, c);
        CHECK(!(c[5] & 0xC0), "all ones: bits 6 and 7 of the byte for 0x7D stay 0");
    }
    // IRQL and the idle flag: IRQL 0 to 31 and the flag come back, bit 7 and bit 6 are never set
    for (unsigned irql = 0; irql < 32; irql++) {
        for (int idle = 0; idle < 2; idle++) {
            u8 p = HangPackIrql((u8)irql, idle != 0);
            CHECK(HangUnpackIrql(p) == irql && HangUnpackIdle(p) == idle, "IRQL and the idle flag come back");
            CHECK(!(p & 0xC0), "bits 6 and 7 of CMOS 0x7C are never used");
        }
    }
    // the layout table: seven different bytes below 0x80, outside the bytes the other records of the tick use (0x70 to 0x72, 0x78 to 0x7C, 0x7F)
    for (int i = 0; i < 7; i++) {
        unsigned c = HANG_SAMPLE_CMOS[i];
        CHECK(c >= 0x73 && c <= 0x7E && !(c >= 0x78 && c <= 0x7C), "CMOS places of the older samples");
        for (int j = 0; j < i; j++) CHECK(HANG_SAMPLE_CMOS[j] != c, "CMOS places differ");
    }
    outn("failures: ", (u64)failures);
    out(failures ? "FAIL\n" : "PASS\n");
    ExitProcess(failures ? 1 : 0);
}
