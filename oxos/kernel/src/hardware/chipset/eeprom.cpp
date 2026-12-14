// EEPROM (SMBus 0xA8): settings access (spec/stock/12); the encrypted security section is not read.
#include <hardware/chipset/chipset.h>
#include <io/io.h>
#include <core/core.h>
#include <runtime/runtime.h>
#include <crypto/crypto.h>
#include <titles/titles.h>

// Exported variables: outside the namespace, with the names titles import.
UCHAR XboxHDKey[16];     // never written: zero (D-arch-314)
UCHAR XboxEEPROMKey[16]; // never written: zero (D-arch-314)

namespace xk::hardware::chipset {

constexpr UCHAR EEPROM_ADDRESS = 0xA8;
constexpr ULONG REG_BINARY = 3, REG_DWORD = 4;
constexpr NTSTATUS STATUS_OBJECT_NAME_NOT_FOUND_ = (NTSTATUS)0xC0000034;
constexpr NTSTATUS STATUS_BUFFER_TOO_SMALL_ = (NTSTATUS)0xC0000023;
constexpr NTSTATUS STATUS_INVALID_PARAMETER_ = (NTSTATUS)0xC000000D;
constexpr NTSTATUS STATUS_DEVICE_DATA_ERROR_ = (NTSTATUS)0xC000009C;

// Setting descriptors {type, index, size, offset-in-section}; layout of the EEPROM format.
struct EEPROM_SETTING {
    UCHAR Type, Index, Size, Offset;
};
static const EEPROM_SETTING FactorySettings[] = { // section at 0x30, 0x30 bytes, index 0x100 + n
    {3, 0x00, 0x0C, 0x04}, {3, 0x01, 0x06, 0x10}, {3, 0x02, 0x10, 0x18}, {4, 0x03, 0x04, 0x28}, {3, 0xFF, 0x30, 0x00}};
static const EEPROM_SETTING UserSettings[] = { // section at 0x60, 0x60 bytes, index < 0x100
    {4, 0x00, 0x04, 0x04}, {3, 0x01, 0x04, 0x08}, {3, 0x02, 0x04, 0x18}, {4, 0x03, 0x04, 0x28}, {3, 0x04, 0x04, 0x0C},
    {3, 0x05, 0x04, 0x1C}, {4, 0x06, 0x04, 0x2C}, {4, 0x07, 0x04, 0x30}, {4, 0x08, 0x04, 0x34}, {4, 0x09, 0x04, 0x38},
    {4, 0x0A, 0x04, 0x3C}, {4, 0x0B, 0x04, 0x40}, {4, 0x0C, 0x04, 0x44}, {4, 0x0D, 0x04, 0x48}, {4, 0x0E, 0x04, 0x4C},
    {4, 0x0F, 0x04, 0x50}, {4, 0x10, 0x04, 0x54}, {4, 0x11, 0x04, 0x58}, {4, 0x12, 0x04, 0x5C}, {3, 0xFF, 0x60, 0x00}};

static UCHAR EepromImage[256];  // shadow copy
static bool EepromValid;        // the shadow copy has been read
static KEVENT EepromLock;       // one caller at a time
static bool EepromLockReady;    // the lock's event is initialised

static void LockEeprom() {
    if (!EepromLockReady) {
        KeInitializeEvent(&EepromLock, SynchronizationEvent, TRUE);
        EepromLockReady = true;
    }
    KeWaitForSingleObject(&EepromLock, Executive, KernelMode, FALSE, nullptr);
}

static void UnlockEeprom() {
    KeSetEvent(&EepromLock, 0, FALSE);
}

static NTSTATUS LoadEeprom() {
    if (EepromValid)
        return STATUS_SUCCESS;
    for (ULONG i = 0; i < 256; i++) {
        ULONG v;
        NTSTATUS status = HalReadSMBusValue(EEPROM_ADDRESS, (UCHAR)i, FALSE, &v);
        if (!NT_SUCCESS(status))
            return status;
        EepromImage[i] = (UCHAR)v;
    }
    EepromValid = true;
    return STATUS_SUCCESS;
}

// 32-bit sum with end-around carry; a section is valid when it sums to 0xFFFFFFFF.
static ULONG EepromChecksum(const UCHAR *p, ULONG n) {
    ULONG sum = 0, carry = 0;
    for (ULONG i = 0; i + 4 <= n; i += 4) {
        ULONG v = *(const ULONG *)(p + i);
        ULONG s = sum + v;
        carry += s < sum;
        sum = s;
    }
    ULONG s = sum + carry;
    return s + (s < sum);
}

static NTSTATUS WriteEeprom(ULONG offset, ULONG length, const UCHAR *data) {
#if H720_PROBE1
    // The probe kernel refuses every EEPROM write (the shadow copy stays as read); callers get STATUS_ACCESS_DENIED, a status they already handle.
    return (NTSTATUS)0xC0000022;
#endif
    for (ULONG i = 0; i < length; i += 2) {
        ULONG word = data[i] | ((ULONG)data[i + 1] << 8);
        if (EepromValid && *(USHORT *)(EepromImage + offset + i) == word)
            continue;
        NTSTATUS status = HalWriteSMBusValue(EEPROM_ADDRESS, (UCHAR)(offset + i), TRUE, word);
        if (!NT_SUCCESS(status)) {
            EepromValid = false;
            return status;
        }
        *(USHORT *)(EepromImage + offset + i) = (USHORT)word;
        KeStallExecutionProcessor(5000); // EEPROM write cycle
    }
    return STATUS_SUCCESS;
}

static const EEPROM_SETTING *FindSetting(ULONG Index, ULONG *sectionOffset, ULONG *sectionSize) {
    const EEPROM_SETTING *table;
    ULONG count;
    if (Index < 0x100) {
        table = UserSettings;
        count = 20;
        *sectionOffset = 0x60;
        *sectionSize = 0x60;
    } else if (Index < 0x200) {
        table = FactorySettings;
        count = 5;
        *sectionOffset = 0x30;
        *sectionSize = 0x30;
        Index -= 0x100;
    } else {
        return nullptr;
    }
    for (ULONG i = 0; i < count; i++) {
        if (table[i].Index == Index)
            return &table[i];
    }
    return nullptr;
}

XBAPI NTSTATUS NTAPI ExQueryNonVolatileSetting(ULONG ValueIndex, PULONG Type, PVOID Value, ULONG ValueLength, PULONG ResultLength) {
    if (ValueIndex == 0x104) { // game region (from the security section)
        if (ResultLength)
            *ResultLength = 4;
        if (ValueLength < 4)
            return STATUS_BUFFER_TOO_SMALL_;
        *Type = REG_DWORD;
        *(PULONG)Value = titles::ConsoleGameRegion;
        return STATUS_SUCCESS;
    }
    if (ValueIndex == 0xFFFF || ValueIndex == 0xFFFE) { // the whole EEPROM / its encrypted section
        ULONG n = ValueIndex == 0xFFFF ? 0x100 : 0x30;
        if (ResultLength)
            *ResultLength = n;
        if (ValueLength < n)
            return STATUS_BUFFER_TOO_SMALL_;
        *Type = REG_BINARY;
        LockEeprom();
        NTSTATUS status = LoadEeprom();
        if (NT_SUCCESS(status))
            memcpy(Value, EepromImage, n);
        UnlockEeprom();
        return status;
    }
    ULONG secOffset, secSize;
    const EEPROM_SETTING *s = FindSetting(ValueIndex, &secOffset, &secSize);
    if (!s)
        return STATUS_OBJECT_NAME_NOT_FOUND_;
    LockEeprom();
    NTSTATUS status = LoadEeprom();
    if (NT_SUCCESS(status) && EepromChecksum(EepromImage + secOffset, secSize) != 0xFFFFFFFF)
        status = STATUS_DEVICE_DATA_ERROR_;
    if (NT_SUCCESS(status)) {
        if (ValueLength < s->Size) {
            status = STATUS_BUFFER_TOO_SMALL_;
        } else {
            *Type = s->Type;
            if (ResultLength)
                *ResultLength = s->Size;
            memset(Value, 0, ValueLength);
            memcpy(Value, EepromImage + secOffset + s->Offset, s->Size);
        }
    }
    UnlockEeprom();
    return status;
}

XBAPI NTSTATUS NTAPI ExSaveNonVolatileSetting(ULONG ValueIndex, ULONG Type, PVOID Value, ULONG ValueLength) {
    LockEeprom();
    NTSTATUS status;
    if (ValueIndex == 0xFFFF) {
        status = ValueLength == 0x100 ? LoadEeprom() : STATUS_INVALID_PARAMETER_;
        if (NT_SUCCESS(status))
            status = WriteEeprom(0, 0x100, (const UCHAR *)Value);
        UnlockEeprom();
        return status;
    }
    ULONG secOffset, secSize;
    const EEPROM_SETTING *s = ValueIndex < 0x100 ? FindSetting(ValueIndex, &secOffset, &secSize) : nullptr;
    if (!s) {
        UnlockEeprom();
        return STATUS_OBJECT_NAME_NOT_FOUND_;
    }
    if (ValueLength > s->Size) {
        UnlockEeprom();
        return STATUS_INVALID_PARAMETER_;
    }
    UCHAR section[0x60];
    status = LoadEeprom();
    if (NT_SUCCESS(status)) {
        memcpy(section, EepromImage + secOffset, secSize);
        if (EepromChecksum(section, secSize) != 0xFFFFFFFF)
            memset(section, 0, secSize); // a corrupt user section starts over
        memset(section + s->Offset, 0, s->Size);
        memcpy(section + s->Offset, Value, ValueLength);
        *(ULONG *)section = 0;
        *(ULONG *)section = ~EepromChecksum(section, secSize);
        status = WriteEeprom(secOffset, secSize, section);
    }
    UnlockEeprom();
    return status;
}

// The security section (0x00-0x2F: HD key, game region) is encrypted and OXOS holds no key (D-arch-314): it is not read. The game region keeps its default.
void InitEeprom() {
    LockEeprom();
    LoadEeprom();
    UnlockEeprom();
}

// Refurbishment record in sector 3 of the disk: {'RBRF', first-boot time (8), power cycle count}.
XBAPI NTSTATUS NTAPI ExReadWriteRefurbInfo(PULONG RefurbInfo, ULONG ValueLength, BOOLEAN DoWrite) {
    if (ValueLength != 16)
        return STATUS_INVALID_PARAMETER_;
    HANDLE h;
    NTSTATUS status = io::OpenFile("\\Device\\Harddisk0\\partition0", (DoWrite ? GENERIC_WRITE : 0) | GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, 0, &h);
    if (!NT_SUCCESS(status))
        return status;
    IO_STATUS_BLOCK iosb;
    auto sector = (PULONG)ExAllocatePoolWithTag(512, 'frxE');
    if (!sector) {
        NtClose(h);
        return (NTSTATUS)0xC000009A;
    }
    memset(sector, 0, 512);
    LARGE_INTEGER offset;
    offset.QuadPart = 0x600;
#if H720_PROBE1
    if (DoWrite) { // sector 3 of the disk (the power-cycle record) is a system area: the probe kernel does not write it
        ExFreePool(sector);
        NtClose(h);
        return (NTSTATUS)0xC0000022;
    }
#endif
    if (!DoWrite) {
        status = NtReadFile(h, nullptr, nullptr, nullptr, &iosb, sector, 512, &offset);
        if (NT_SUCCESS(status)) {
            bool valid = sector[0] == 0x52465242;
            for (int i = 0; i < 4; i++)
                RefurbInfo[i] = valid ? sector[i] : 0;
        }
    } else {
        sector[0] = 0x52465242;
        for (int i = 1; i < 4; i++)
            sector[i] = RefurbInfo[i];
        status = NtWriteFile(h, nullptr, nullptr, nullptr, &iosb, sector, 512, &offset);
    }
    ExFreePool(sector);
    NtClose(h);
    return status;
}

} // namespace xk::hardware::chipset
