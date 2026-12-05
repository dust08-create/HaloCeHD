#!/usr/bin/env bash
# Builds the i686-elf cross toolchain (gcc 13.3.0 + binutils 2.42, C only, no libc) for the Halo720 C module.
# Windows host, MSYS2 UCRT64. Run from any shell:
#   C:\msys64\usr\bin\env.exe MSYSTEM=UCRT64 /usr/bin/bash -lc "<repo>/tools/toolchain/build_cross.sh"
# Prefix: <project>/toolchain (H720_TOOLCHAIN overrides). Result: $PREFIX/bin/i686-elf-{gcc,ld,objcopy,nm,ar,...}.exe. Re-running skips finished stages.
set -euo pipefail

# <project> is the Halo720Project folder above this checkout (HaloCeHD or wt/<n>)
PROJECT=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
while [ "$(basename "$PROJECT")" != Halo720Project ] && [ "$PROJECT" != / ]; do PROJECT=$(dirname "$PROJECT"); done
[ "$PROJECT" != / ] || { echo "run this script from inside the Halo720Project folder" >&2; exit 1; }
PREFIX=${H720_TOOLCHAIN:-$PROJECT/toolchain}
WORK=${H720_TC_WORK:-$PROJECT/tc_build} # sources and build trees, deletable after the install
TARGET=i686-elf
BINUTILS=binutils-2.42
GCC=gcc-13.3.0
BINUTILS_SHA256=f6e4d41fd5fc778b06b7891457b3620da5ecea1006c6a4a41ae998109f85a800
GCC_SHA256=0845e9621c9543a13f484e94584a49ffc0129970e9914624235fc1d061a0c083
SRC_M=$(cygpath -m "$WORK")/src # native tools (gengtype) cannot open /c/... paths, so configure gets C:/... paths
JOBS=${JOBS:-$(nproc)}

mkdir -p "$PREFIX" "$WORK/src" "$WORK/build-binutils" "$WORK/build-gcc"
export PATH="$PREFIX/bin:/ucrt64/bin:/usr/bin"

echo "== deps"
pacman -S --needed --noconfirm base-devel \
    mingw-w64-ucrt-x86_64-gcc mingw-w64-ucrt-x86_64-gmp mingw-w64-ucrt-x86_64-mpfr \
    mingw-w64-ucrt-x86_64-mpc mingw-w64-ucrt-x86_64-isl mingw-w64-ucrt-x86_64-zlib \
    mingw-w64-ucrt-x86_64-zstd texinfo

fetch() { # name sha256
    local f="$WORK/src/$1.tar.xz"
    local url
    case $1 in binutils*) url=https://ftp.gnu.org/gnu/binutils/$1.tar.xz ;; *) url=https://ftp.gnu.org/gnu/gcc/$1/$1.tar.xz ;; esac
    [ -f "$f" ] || curl -fSL -o "$f" "$url"
    echo "$2 *$f" | sha256sum -c -
    [ -f "$WORK/src/$1.done" ] || { rm -rf "$WORK/src/$1"; tar -C "$WORK/src" -xf "$f"; touch "$WORK/src/$1.done"; }
}
echo "== sources"
fetch $BINUTILS $BINUTILS_SHA256
fetch $GCC $GCC_SHA256
# gcc needs gmp/mpfr/mpc/isl from the host; none are fetched from the network.

COMMON="--build=x86_64-w64-mingw32 --host=x86_64-w64-mingw32 --target=$TARGET --prefix=$(cygpath -m "$PREFIX") --disable-nls --disable-werror --disable-multilib"

if [ ! -x "$PREFIX/bin/$TARGET-ld.exe" ]; then
    echo "== binutils"
    cd "$WORK/build-binutils"
    "$SRC_M/$BINUTILS/configure" $COMMON --disable-gdb --disable-sim --disable-gprof \n        --enable-deterministic-archives
    make -j"$JOBS"
    make install
fi

if [ ! -x "$PREFIX/bin/$TARGET-gcc.exe" ]; then
    echo "== gcc (C only, no libc)"
    cd "$WORK/build-gcc"
    if [ ! -f Makefile ]; then # a failed configure leaves a stale cache: delete build-gcc by hand to redo it
    # the host g++ defaults to C++20 / C23, which gcc 13 sources do not build under
    CFLAGS="-O2 -g0 -std=gnu17" CXXFLAGS="-O2 -g0 -std=gnu++11" \
    "$SRC_M/$GCC/configure" $COMMON --enable-languages=c --without-headers --with-newlib --with-arch=i686 --with-tune=generic \
        --disable-shared --disable-threads --disable-libssp --disable-libgomp --disable-libquadmath \
        --disable-libatomic --disable-libstdcxx --disable-bootstrap --disable-libcc1 --disable-plugin \
        --with-gmp=/ucrt64 --with-mpfr=/ucrt64 --with-mpc=/ucrt64 --with-isl=/ucrt64
    fi
    make -j"$JOBS" all-gcc MAKEINFO=true WINDRES="windres --use-temp-file" # no info docs
    make install-gcc MAKEINFO=true WINDRES="windres --use-temp-file"
    # libgcc is not built: the C module links no libgcc (-ffreestanding, no helper calls); check_link fails loudly if one is needed.
fi
# cc1 and the drivers need the MSYS2 runtime DLLs next to them, so the toolchain runs from any shell (no MSYS2 on PATH)
for d in "$PREFIX/bin" "$PREFIX/libexec/gcc/$TARGET/13.3.0"; do
    for l in libgmp-10 libiconv-2 libisl-23 libmpc-3 libmpfr-6 libwinpthread-1 zlib1 libzstd libgcc_s_seh-1; do
        cp -u /ucrt64/bin/$l.dll "$d/"
    done
done
"$PREFIX/bin/$TARGET-gcc.exe" --version | head -1
"$PREFIX/bin/$TARGET-ld.exe" --version | head -1
