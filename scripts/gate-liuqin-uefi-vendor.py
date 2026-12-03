#!/usr/bin/env python3
"""Gate the Qualcomm vendor DXE modules of a uefi-liuqin checkout behind LIUQIN_VENDOR_HW.

On this tablet (OS2.0.6.0.VMYCNXM) neither vendor driver set gets through DXE when
the firmware is started with fastboot boot. With Binaries/pong (run 47038756949)
PmicDxe took a synchronous external abort in SPMI.dll. With Binaries/liuqin
(run 47125530534) the panel went black while the backlight stayed on, right after
DXE loaded ClockDxe; nothing reached USB afterwards. UniXNU's sheng firmware
documents the same blackout after ClockDxe and defaults to SHENG_VENDOR_HW = 0:
Mu drivers only, SimpleFbDxe on the frame buffer ABL keeps scanning out. This
script gives liuqinPkg the same switch:

* every active `INF Binaries/$(BINARIES_DEVICE)/...` line of Include/APRIORI.inc
  and Include/DXE.inc, and all of Include/RAW.inc (raw files only the vendor
  drivers read), go under `!if $(LIUQIN_VENDOR_HW) == 1`;
* liuqin.dsc defaults LIUQIN_VENDOR_HW to 0, refuses the stock display chain
  without the vendor drivers, and with 0 maps
  - PlatformPeiLib to SiliciumNullPkg's PlatformPeiLibNull, which only builds the
    FV HOB: QcomPkg's version scans the stock UEFI left in "FD Reserved" and calls
    its scheduler protocol, for HOBs that only vendor drivers read (sheng sets
    PcdBuildXblHobs to FALSE for this; this tree has no such PCD);
  - RamManagerLib to LiuqinFirmwarePkg's FdtRamManagerLib: RamManagerDxe adds
    DRAM from ABL's /memory banks instead of the vendor RAM partition protocol.
    Without it the map holds only the static regions and DarwinBoot finds no
    window.

board.toml [firmware.defines] passes LIUQIN_VENDOR_HW. With 1 the firmware packs
the same modules in the same order as the ungated tree; this script checks that,
and that 0 leaves no Binaries reference active, before the build starts.

Runs as a board.toml [firmware] preflight (UNIXNU_UEFI is the checkout) after the
package.yml step that imports Binaries/liuqin; a checkout that is already gated is
checked again and left as it is.

  python3 scripts/gate-liuqin-uefi-vendor.py [--uefi ../uefi-liuqin]
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

PKG = Path("Platforms/Xiaomi/liuqinPkg")
SWITCH = "LIUQIN_VENDOR_HW"
OPEN = f"!if $({SWITCH}) == 1"
VENDOR = re.compile(r"^\s*INF\s+Binaries/\$\(BINARIES_DEVICE\)/")
DSC_DEFINE = [
    "  #",
    f"  # {SWITCH}: 1 = also pack the Qualcomm vendor DXE modules of Binaries/<BINARIES_DEVICE>.",
    "  # 0 = Mu and Silicium modules only (UniXNU-liuqin scripts/gate-liuqin-uefi-vendor.py):",
    "  # SimpleFbDxe keeps ABL's frame buffer, RamManagerDxe takes DRAM from the boot device",
    "  # tree. Both vendor sets stop in DXE on OS2.0.6.0 (pong: PmicDxe abort; liuqin: the",
    "  # panel goes black at ClockDxe).",
    "  #",
    f"!ifndef {SWITCH}",
    f"  DEFINE {SWITCH} = 0",
    "!endif",
]
DSC_ERROR = [
    "",
    f"!if ($(USE_CUSTOM_DISPLAY_DRIVER) == 1) && ($({SWITCH}) == 0)",
    f"  !error The stock DisplayDxe chain needs {SWITCH} = 1",
    "!endif",
]
DSC_LIBRARIES = [
    f"!if $({SWITCH}) == 0",
    "  # No vendor driver reads the XBL HOBs; do not scan or call the stock UEFI left in FD Reserved.",
    "  PlatformPeiLib|SiliciumNullPkg/Library/PlatformPeiLibNull/PlatformPeiLibNull.inf",
    "  # DRAM from ABL's /memory banks instead of the vendor RAM partition protocol.",
    "  RamManagerLib|LiuqinFirmwarePkg/Library/FdtRamManagerLib/FdtRamManagerLib.inf",
    "!endif",
]


def read(path: Path) -> tuple[list[str], str]:
    data = path.read_bytes().decode("ascii")
    newline = "\r\n" if "\r\n" in data else "\n"
    lines = data.split(newline)
    if any("\r" in line for line in lines):
        raise SystemExit(f"{path}: mixed line endings")
    return lines, newline


def write(path: Path, lines: list[str], newline: str) -> None:
    path.write_bytes(newline.join(lines).encode("ascii"))


def gate_inc(lines: list[str]) -> tuple[list[str], int]:
    """Wrap every run of active vendor INF lines in the switch."""
    out, run, gated = [], [], 0
    for line in lines + [None]:
        if line is not None and VENDOR.match(line):
            run.append(line)
            continue
        if run:
            out += [OPEN, *run, "!endif"]
            gated += len(run)
            run = []
        if line is not None:
            out.append(line)
    return out, gated


def gate_whole(lines: list[str]) -> list[str]:
    body = lines[:-1] if lines and lines[-1] == "" else lines
    return [OPEN, *body, "!endif", ""]


def insert_after(lines: list[str], anchor: str, block: list[str], what: str) -> list[str]:
    hits = [i for i, line in enumerate(lines) if line.strip() == anchor]
    if len(hits) != 1:
        raise SystemExit(f"liuqin.dsc: expected one '{anchor}' line for {what}, found {len(hits)}")
    return lines[: hits[0] + 1] + block + lines[hits[0] + 1:]


def gate_dsc(lines: list[str]) -> list[str]:
    starts = [i for i, line in enumerate(lines) if line.strip() == "!ifndef LIUQIN_INITRD_DISK_ENABLED"]
    if len(starts) != 1 or lines[starts[0] + 2].strip() != "!endif":
        raise SystemExit("liuqin.dsc: the LIUQIN_INITRD_DISK_ENABLED default block moved")
    at = starts[0] + 3
    lines = lines[:at] + DSC_DEFINE + lines[at:]
    lines = insert_after(lines, "!include PalimaPkg/PalimaPkg.dsc.inc", DSC_ERROR, "the display check")
    return insert_after(lines, "ConfigurationMapLib|liuqinPkg/Library/ConfigurationMapLib/ConfigurationMapLib.inf",
                        DSC_LIBRARIES, "the library overrides")


TOKEN = re.compile(r"\s*(\$\(\w+\)|&&|\|\||==|!=|\(|\)|\"[^\"]*\"|[\w.]+)")


def condition(expression: str, defines: dict[str, str]) -> bool:
    """The !if forms these files use: value == value (or !=), joined by && and ||, with parentheses."""
    tokens, at = [], 0
    while at < len(expression.rstrip()):
        match = TOKEN.match(expression, at)
        if not match:
            raise SystemExit(f"unsupported condition: {expression}")
        tokens.append(match.group(1))
        at = match.end()
    position = 0

    def take() -> str:
        nonlocal position
        if position >= len(tokens):
            raise SystemExit(f"unsupported condition: {expression}")
        position += 1
        return tokens[position - 1]

    def value() -> str:
        token = take()
        if token.startswith("$("):
            return defines[token[2:-1]]
        if token in ("&&", "||", "==", "!=", "(", ")"):
            raise SystemExit(f"unsupported condition: {expression}")
        return token.strip('"')

    def atom() -> bool:
        if tokens[position:position + 1] == ["("]:
            take()
            result = either()
            if take() != ")":
                raise SystemExit(f"unsupported condition: {expression}")
            return result
        left, operator, right = value(), take(), value()
        if operator not in ("==", "!="):
            raise SystemExit(f"unsupported condition: {expression}")
        return (left == right) == (operator == "==")

    def both() -> bool:
        result = atom()
        while tokens[position:position + 1] == ["&&"]:
            take()
            result = atom() and result
        return result

    def either() -> bool:
        result = both()
        while tokens[position:position + 1] == ["||"]:
            take()
            result = both() or result
        return result

    result = either()
    if position != len(tokens):
        raise SystemExit(f"unsupported condition: {expression}")
    return result


def active(lines: list[str], defines: dict[str, str]) -> list[str]:
    """Lines an EDK II preprocessor keeps for these defines (directives removed)."""
    stack, kept = [], []
    for line in lines:
        s = line.strip()
        if s.startswith("!if ") or s.startswith("!ifdef ") or s.startswith("!ifndef "):
            word, rest = s.split(None, 1)
            value = (condition(rest, defines) if word == "!if"
                     else (rest in defines) == (word == "!ifdef"))
            parent = all(taken for taken, _ in stack)
            stack.append((parent and value, parent and not value))
        elif s == "!else":
            _, otherwise = stack.pop()
            stack.append((otherwise, False))
        elif s == "!endif":
            stack.pop()
        elif s.startswith("!") and not s.startswith(("!include", "!error")):
            raise SystemExit(f"unsupported directive: {s}")
        elif all(taken for taken, _ in stack) and s and not s.startswith("#"):
            kept.append(s)
    if stack:
        raise SystemExit("unbalanced !if/!endif")
    return kept


def check(original: dict[str, list[str]], gated: dict[str, list[str]]) -> None:
    for device in ("pong", "liuqin"):
        base = {"USE_CUSTOM_DISPLAY_DRIVER": "0", "BINARIES_DEVICE": device}
        for name in gated:
            off = active(gated[name], {**base, SWITCH: "0"})
            stray = [line for line in off if "Binaries/" in line]
            if stray:
                raise SystemExit(f"{name}: {SWITCH} = 0 still packs {stray[0]}")
            on = active(gated[name], {**base, SWITCH: "1"})
            if on != active(original[name], base):
                raise SystemExit(f"{name}: {SWITCH} = 1 no longer packs what the ungated file packs ({device})")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--uefi", type=Path, default=os.environ.get("UNIXNU_UEFI"), help="uefi-liuqin checkout")
    args = ap.parse_args()
    if args.uefi is None:
        raise SystemExit("give --uefi or set UNIXNU_UEFI")
    pkg = args.uefi.resolve() / PKG
    incs = {name: pkg / "Include" / name for name in ("APRIORI.inc", "DXE.inc", "RAW.inc")}
    dsc = pkg / "liuqin.dsc"
    texts = {name: read(path) for name, path in {**incs, "liuqin.dsc": dsc}.items()}
    marked = [name for name, (lines, _) in texts.items() if any(SWITCH in line for line in lines)]
    if marked and len(marked) != len(texts):
        raise SystemExit(f"partly gated checkout: {SWITCH} in {', '.join(marked)} only")

    if marked:
        for name in incs:
            if any("Binaries/" in line for line in active(texts[name][0], {"USE_CUSTOM_DISPLAY_DRIVER": "0",
                                                                           "BINARIES_DEVICE": "liuqin", SWITCH: "0"})):
                raise SystemExit(f"{name}: gated, but {SWITCH} = 0 still packs a vendor file")
        print(f"uefi-liuqin already gated by {SWITCH}")
        return 0

    original = {name: texts[name][0] for name in incs}
    gated = {}
    for name in ("APRIORI.inc", "DXE.inc"):
        gated[name], count = gate_inc(original[name])
        print(f"{name}: {count} vendor INF lines under {OPEN}")
    gated["RAW.inc"] = gate_whole(original["RAW.inc"])
    print(f"RAW.inc: all raw files under {OPEN}")
    check(original, gated)
    dsc_lines = gate_dsc(texts["liuqin.dsc"][0])

    for name, path in incs.items():
        write(path, gated[name], texts[name][1])
    write(dsc, dsc_lines, texts["liuqin.dsc"][1])
    print(f"liuqin.dsc: {SWITCH} defaults to 0; with 0, PlatformPeiLibNull and FdtRamManagerLib")
    apriori = active(gated["APRIORI.inc"], {"USE_CUSTOM_DISPLAY_DRIVER": "0", "BINARIES_DEVICE": "liuqin", SWITCH: "0"})
    print(f"APRIORI with {SWITCH} = 0: " + ", ".join(line.split("/")[-1].removesuffix(".inf") for line in apriori
                                                    if line.startswith("INF ")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
