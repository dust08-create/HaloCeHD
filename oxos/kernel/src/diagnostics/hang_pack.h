// H720 #780: the two older hang samples in the clock tick's CMOS record (diagnostics/boot_marks.cpp). Pure functions on 32-bit integers, so the kernel and the host
// test (tests/unit/hang_pack_sim.cpp) compile the same code.
//
// A sample is an EIP. Kernel and title addresses are below 0x08000000 or 0x80000000 + that; the module range 0xB0000000 reads as 0x80000000. So a sample packs into
// 28 bits: the low 27 bits and bit 31 as bit 27. Two samples take 7 bytes: the older one's 28 bits in bytes 0 to 2 and the low nibble of byte 3, the other one's in
// the high nibble of byte 3 and bytes 4 to 6. The bytes live in CMOS 0x73 to 0x77, 0x7D and 0x7E (HANG_SAMPLE_CMOS).
#pragma once

namespace xk::diagnostics {

constexpr unsigned char HANG_SAMPLE_CMOS[7] = {0x73, 0x74, 0x75, 0x76, 0x77, 0x7D, 0x7E};

static inline unsigned long HangPack28(unsigned long E) {
    return (E & 0x07FFFFFF) | (E >> 31) << 27;
}

static inline unsigned long HangUnpack28(unsigned long V) {
    return (V & 0x07FFFFFF) | (V >> 27 & 1) << 31;
}

// E0 and E1 into Out[7] (only 32-bit shifts: no 64-bit arithmetic on the way).
static inline void HangPackSamples(unsigned long E0, unsigned long E1, unsigned char *Out) {
    unsigned long a = HangPack28(E0), b = HangPack28(E1);
    Out[0] = (unsigned char)a;
    Out[1] = (unsigned char)(a >> 8);
    Out[2] = (unsigned char)(a >> 16);
    Out[3] = (unsigned char)((a >> 24 & 0x0F) | (b & 0x0F) << 4);
    Out[4] = (unsigned char)(b >> 4);
    Out[5] = (unsigned char)(b >> 12);
    Out[6] = (unsigned char)(b >> 20);
}

static inline void HangUnpackSamples(const unsigned char *In, unsigned long *E0, unsigned long *E1) {
    unsigned long a = In[0] | (unsigned long)In[1] << 8 | (unsigned long)In[2] << 16 | (unsigned long)(In[3] & 0x0F) << 24;
    unsigned long b = (unsigned long)(In[3] >> 4) | (unsigned long)In[4] << 4 | (unsigned long)In[5] << 12 | (unsigned long)In[6] << 20;
    *E0 = HangUnpack28(a);
    *E1 = HangUnpack28(b);
}

} // namespace xk::diagnostics
