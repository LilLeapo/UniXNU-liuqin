#!/usr/bin/env python3
"""Switch a uefi-liuqin checkout from the pong QcomPkg modules to Binaries/liuqin.

uefi-liuqin's liuqin.dsc defaults to BINARIES_DEVICE = pong, the Nothing Phone (2)
modules of Project Silicium's Device-Binaries. On this tablet (OS2.0.6.0.VMYCNXM)
that firmware stopped in DXE on its first fastboot boot (run 47038756949): pong's
PmicDxe called SPMI.dll, whose read of 0xC717008 (SPMI channel 0x217, STATUS) took
a synchronous external abort. SPMIDxe is the same code in both builds; PmicDxe is
not. The fix is the one uefi-liuqin provides: scripts/import-liuqin-binaries.py
fills Binaries/liuqin from the tablet's own uefi.elf, and BINARIES_DEVICE becomes
liuqin. Run this after that import, on the same checkout.

Two FREEFORM files of liuqinPkg/Include/RAW.inc are panel tables that the
OS2.0.6.0 uefi.elf does not carry (the V14 one did). They describe other panels;
this tablet has a Tianma NT36532. Their FILE blocks are removed, and only these
two: any other module or file that Binaries/liuqin lacks stops the build here,
before EDK II would.

  python3 scripts/use-liuqin-uefi-binaries.py --uefi ../uefi-liuqin
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

PKG = Path("Platforms/Xiaomi/liuqinPkg")
# FFS GUID -> file name of the RAW.inc blocks the OS2.0.6.0 uefi.elf has no file for.
DROPPABLE_RAW = {
    "C8081E7D-3EF8-4AFE-ABE1-798C3624DB82": "Panel_rm692e5_fhd_plus_120hz_dsc_cmd.xml",
    "0608A581-F550-4062-A769-C81E75A50430": "Panel_nt37705_fhd_plus_120hz_dsc_cmd.xml",
}
# Modules the import may miss: guarded by !if pong, or not referenced by liuqinPkg.
TOLERATED_MODULES = {"BootloaderLoggingDxe", "I2CHapticDxe", "NT_DeviceInfoDxeDriver"}
REF = re.compile(r"Binaries/\$\(BINARIES_DEVICE\)/(\S+)")


def drop_raw_blocks(raw_inc: Path, missing_raw: dict[str, str]) -> None:
    text = raw_inc.read_text()
    for guid, name in sorted(missing_raw.items()):
        block = re.compile(
            r"^  FILE FREEFORM = " + re.escape(guid) + r" \{\n(?:    [^\n]*\n)+?  \}\n(?:\n)?",
            re.MULTILINE | re.IGNORECASE)
        found = block.findall(text)
        if len(found) != 1 or name not in found[0]:
            raise SystemExit(f"{raw_inc}: expected one FILE FREEFORM block {guid} ({name}), found {len(found)}")
        text = block.sub("", text, count=1)
        print(f"RAW.inc: dropped {guid} {name}")
    raw_inc.write_text(text)


def switch_dsc(dsc: Path) -> None:
    data = dsc.read_bytes()
    pattern = re.compile(rb"^(  BINARIES_DEVICE +=) pong(\r?)$", re.MULTILINE)
    new, count = pattern.subn(rb"\1 liuqin\2", data)
    if count != 1:
        raise SystemExit(f"{dsc}: expected one 'BINARIES_DEVICE = pong' line, found {count}")
    dsc.write_bytes(new)
    print("liuqin.dsc: BINARIES_DEVICE = liuqin")


def referenced(include: Path) -> list[str]:
    """Binaries/ paths an .inc file references, outside comments and !if pong blocks."""
    refs, skip = [], 0
    for line in include.read_text().splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        if skip:
            if stripped.startswith("!if"):
                skip += 1
            elif stripped.startswith("!endif"):
                skip -= 1
            continue
        if re.match(r"!if\s+\$\(BINARIES_DEVICE\)\s*==\s*pong\b", stripped):
            skip = 1
            continue
        refs.extend(REF.findall(line))
    return refs


def check_references(uefi: Path) -> None:
    binaries = uefi / "Binaries" / "liuqin"
    missing = []
    for include in sorted((uefi / PKG / "Include").glob("*.inc")):
        for rel in referenced(include):
            path = binaries / rel
            if not path.is_file():
                missing.append(f"{include.name}: {rel}")
                continue
            if path.suffix == ".inf":
                section = False
                for line in path.read_text().splitlines():
                    s = line.strip()
                    if s.startswith("["):
                        section = s.lower().startswith("[binaries")
                    elif section and "|" in s:
                        name = s.split("|")[1]
                        if not (path.parent / name).is_file():
                            missing.append(f"{rel}: {name}")
    if missing:
        raise SystemExit("Binaries/liuqin lacks:\n  " + "\n  ".join(missing))
    print("every Binaries/$(BINARIES_DEVICE) reference resolves under Binaries/liuqin")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--uefi", required=True, type=Path, help="uefi-liuqin checkout")
    args = ap.parse_args()
    uefi = args.uefi.resolve()
    manifest = json.loads((uefi / "Binaries" / "liuqin" / "manifest.json").read_text())
    missing_raw = {}
    for miss in manifest["missing"]:
        if "raw" in miss:
            guid = miss["guid"].upper()
            if guid not in DROPPABLE_RAW:
                raise SystemExit(f"uefi.elf lacks raw file {miss}: not one this script may drop")
            missing_raw[guid] = DROPPABLE_RAW[guid]
        elif miss.get("name") not in TOLERATED_MODULES:
            raise SystemExit(f"uefi.elf lacks module {miss}")
    print(f"Binaries/liuqin: {len(manifest['modules'])} modules, {len(manifest['raw'])} raw files "
          f"from uefi.elf {manifest['uefi_elf_sha256']}")
    drop_raw_blocks(uefi / PKG / "Include" / "RAW.inc", missing_raw)
    switch_dsc(uefi / PKG / "liuqin.dsc")
    check_references(uefi)
    return 0


if __name__ == "__main__":
    sys.exit(main())
