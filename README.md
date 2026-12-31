# Halo CE HD

Original Xbox Halo: Combat Evolved 720p mod, tools, and embedded **OXOS** kernel integration.

## Licence

- Everything in this repository is **MIT** (see [`LICENSE`](LICENSE)) except:
  - **`oxos/`** — **GNU General Public License v2.0** (see [`oxos/LICENSE`](oxos/LICENSE) and [`oxos/THIRD_PARTY_NOTICES.md`](oxos/THIRD_PARTY_NOTICES.md)).
  - **`loader/`** — **GNU General Public License v2.0 only** (see [`loader/LICENSE`](loader/LICENSE) and [`loader/NOTICE.md`](loader/NOTICE.md)), a separate program not linked into the mod's MIT images.
- The build tool `tools/xbepack` that packs the loader holds no GPL code and stays **MIT**.

## Credits & Third-Party Acknowledgements

Huge thanks to the open-source projects and authors whose work makes this project possible:

- **OXOS** by **Koos du Preez (`kooscode`)** — [github.com/kooscode/oxos](https://github.com/kooscode/oxos) (**GPL-2.0**). The embedded Original Xbox kernel in `oxos/` and the kernel-from-disk handoff / device quiesce sequences in `loader/` are built on and derived from OXOS.
- **Xbox-Linux (`xbeboot`), Cromwell (`Xromwell`), The PhoeniX Project (Phoenix BIOS Loader), rmenhal (`PBL Metoo` / IGR), XBlast OS, and Intel CPU Microcode** — inherited through OXOS as detailed in [`oxos/THIRD_PARTY_NOTICES.md`](oxos/THIRD_PARTY_NOTICES.md) and [`loader/NOTICE.md`](loader/NOTICE.md).

## Support

Appreciate any support to keep projects flowing! [Support on Ko-fi](https://ko-fi.com/dust08)
