// Host check of the UDMA mode request's choices (kernel/src/hardware/ide/disk_udma.h: the very code hard_disk.cpp runs): which sector counts of SET FEATURES
// transfer mode a title may send, against IDENTIFY word 88 (every one of the 256 counts, several words), and when interface CRC errors step the drive down.
// Built like the other sims (tools/hosttest/main.go): a Windows console program, no C library.
#define H720_PROBE1 1
#include <hardware/ide/disk_udma.h>

typedef unsigned char u8;
typedef unsigned short u16;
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

static void choice() {
    // a drive that lists UDMA 0-5 (word 88 low byte 0x3F; the selected mode in the high byte does not matter), 0-2, 0-4, 0-6, and none
    const u16 words[] = {0x3F, 0x0407, 0x1F, 0x7F, 0x203F, 0x0000, 0xFF00, 0x0004, 0x0020};
    for (u16 w : words) {
        for (u32 count = 0; count < 256; count++) {
            bool want = count >= 0x40 && count <= 0x46 && ((w >> (count - 0x40)) & 1);
            CHECK(UdmaCountAllowed((u8)count, w) == want, "the count is allowed exactly when it is UDMA 0-6 and listed");
        }
    }
    CHECK(UdmaCountAllowed(0x45, 0x3F) && UdmaCountAllowed(0x42, 0x3F), "UDMA 5 and 2 on a UDMA 5 drive");
    CHECK(!UdmaCountAllowed(0x45, 0x1F), "UDMA 5 on a UDMA 4 drive");
    CHECK(UdmaCountAllowed(0x40, 0x3F) && UdmaCountAllowed(0x41, 0x3F), "UDMA 0 and 1 are allowed on a drive that lists them");
    CHECK(UdmaCountAllowed(0x46, 0x7F) && !UdmaCountAllowed(0x46, 0x3F) && !UdmaCountAllowed(0x47, 0xFF) && !UdmaCountAllowed(0x40, 0x3E), "UDMA 6 only on a UDMA 6 drive, UDMA 7 never, UDMA 0 only if listed");
    CHECK(!UdmaCountAllowed(0x0C, 0x3F) && !UdmaCountAllowed(0x20, 0x3F) && !UdmaCountAllowed(0x00, 0x3F), "PIO and MWDMA counts are not UDMA requests");
    CHECK(!UdmaCountAllowed(0xC5, 0x3F) && !UdmaCountAllowed(0x85, 0x3F), "a count with other bits is no UDMA 5");
}

static void stepDown() {
    CHECK(!UdmaStepDown(0, 5) && !UdmaStepDown(1, 5), "the first interface CRC error only retries");
    CHECK(UdmaStepDown(2, 5) && UdmaStepDown(2, 3) && UdmaStepDown(200, 4), "the second steps down, and later ones too");
    CHECK(!UdmaStepDown(2, 2) && !UdmaStepDown(255, 2) && !UdmaStepDown(2, 1) && !UdmaStepDown(9, 0), "no step below UDMA 2, none from UDMA 0 or 1");
    CHECK(UdmaStepDown(2, 6), "a UDMA 6 drive steps down too");
    // a run: errors come, the mode follows the decision
    u8 mode = 5, icrc = 0, asks = 0;
    for (int i = 0; i < 6; i++) { icrc++; if (UdmaStepDown(icrc, mode)) { mode = 2; asks++; } }
    CHECK(mode == 2 && asks == 1 && icrc == 6, "five errors after the step make no further request");
}

extern "C" void Start() {
    choice();
    stepDown();
    outn("failures: ", (u64)failures);
    out(failures ? "FAIL\n" : "PASS\n");
    ExitProcess(failures ? 1 : 0);
}
