#!/usr/bin/env python3
"""Read the board data UniXNU needs from *this* liuqin over adb. Read-only.

Upstream's board data was measured on one 8 GB / 128 GB tablet running V14.0.9.0.TMYCNXM.
Another unit can differ in exactly the places this collects:

  * DRAM banks       /proc/device-tree/memory*/reg, as the ABL fixed them up
                     -> scripts/gen-liuqin-memory.py --dram
  * LUN 0 GPT        every sda partition (name, start, size) and the raw primary GPT
                     -> board.toml [userdata]; a dual-boot install (yzddmr6 mainline)
                        shrinks userdata and appends linux_root/linux_home
  * panel / touch    the DSI panel the bootloader reported and the Novatek images on
                     /vendor -> liuqin_touch_fw (1 CSOT, 2 Tianma)
  * firmware build   the HyperOS/MIUI build and the ABL version the stock inputs must match

Nothing is written to the tablet. Root (Magisk/KernelSU `su`) unlocks the GPT, /proc/iomem
and /proc/cmdline; without it the script records what the shell can read and says what is
missing. Raw captures carry per-device identifiers (GPT GUIDs, serial), so they go to a
private directory outside the repository; only the redacted summary is meant to be shared.

  python3 tools/capture-liuqin-device.py                    # first adb device
  python3 tools/capture-liuqin-device.py --serial <adb-serial> --out ../liuqin-private
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import shlex
import struct
import subprocess
import sys
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROPS = [
    "ro.product.device", "ro.product.model", "ro.product.name", "ro.build.fingerprint",
    "ro.build.version.incremental", "ro.build.version.release", "ro.mi.os.version.name",
    "ro.mi.os.version.incremental", "ro.miui.ui.version.name", "ro.bootloader", "ro.boot.bootloader",
    "ro.boot.slot_suffix", "ro.boot.hwversion", "ro.boot.hwc", "ro.boot.hwlevel",
    "ro.boot.product.hardware.sku", "ro.boot.verifiedbootstate", "ro.boot.flash.locked",
    "ro.boot.vbmeta.device_state", "ro.soc.model", "ro.board.platform", "ro.boot.dtbo_idx",
    "ro.boot.dtb_idx", "ro.boot.ddr_size", "ro.boot.ddrsize", "ro.boot.ramdump",
]


class Adb:
    def __init__(self, serial: str | None):
        self.base = ["adb"] + (["-s", serial] if serial else [])
        self.root = False

    def run(self, *args: str, binary: bool = False, check: bool = False):
        r = subprocess.run(self.base + list(args), capture_output=True)
        if check and r.returncode:
            raise SystemExit(f"adb {' '.join(args)} failed: {r.stderr.decode(errors='replace').strip()}")
        return r.stdout if binary else r.stdout.decode(errors="replace").strip()

    def sh(self, command: str, binary: bool = False, root: bool = False):
        if root and self.root:
            command = "su -c " + shlex.quote(command)
        return self.run("exec-out", command, binary=binary)


def be_cells(data: bytes, cells: int) -> list[int]:
    out = []
    for i in range(0, len(data) - cells * 4 + 1, cells * 4):
        v = 0
        for c in range(cells):
            v = (v << 32) | struct.unpack(">I", data[i + 4 * c:i + 4 * c + 4])[0]
        out.append(v)
    return out


def parse_gpt(raw: bytes, sector: int = 4096) -> dict:
    """Primary GPT at LBA 1 plus its entries, CRC-checked."""
    hdr = raw[sector:sector + 92]
    if hdr[:8] != b"EFI PART":
        return {"error": "no GPT signature at LBA 1 (4 KiB sectors)"}
    size = struct.unpack_from("<I", hdr, 12)[0]
    want = struct.unpack_from("<I", hdr, 16)[0]
    h = bytearray(raw[sector:sector + size])
    h[16:20] = b"\0\0\0\0"
    first_usable, last_usable = struct.unpack_from("<QQ", hdr, 40)
    entries_lba, count, esize, ecrc = struct.unpack_from("<QIII", hdr, 72)
    table = raw[entries_lba * sector:entries_lba * sector + count * esize]
    parts = []
    for i in range(count):
        e = table[i * esize:(i + 1) * esize]
        if len(e) < 128 or e[:16] == bytes(16):
            continue
        first, last = struct.unpack_from("<QQ", e, 32)
        name = e[56:128].decode("utf-16-le").rstrip("\0")
        parts.append({"number": i + 1, "name": name, "first_lba": first, "last_lba": last,
                      "bytes": (last - first + 1) * sector})
    return {"header_crc_ok": zlib.crc32(bytes(h)) == want,
            "entries_crc_ok": len(table) == count * esize and zlib.crc32(table) == ecrc,
            "first_usable": first_usable, "last_usable": last_usable,
            "entry_count": count, "partitions": parts}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--serial")
    ap.add_argument("--out", type=Path, default=ROOT.parent / "liuqin-private",
                    help="private directory for raw captures (default ../liuqin-private, outside the repo)")
    a = ap.parse_args()

    adb = Adb(a.serial)
    state = adb.run("get-state")
    if state not in ("device", "recovery"):
        raise SystemExit(f"no adb device in Android or recovery (state: {state or 'none'})")
    out = a.out.resolve() / ("capture-" + dt.datetime.now().strftime("%Y%m%d-%H%M%S"))
    out.mkdir(parents=True, mode=0o700)
    s: dict = {"state": state, "captured": dt.datetime.now().isoformat(timespec="seconds")}

    s["props"] = {p: v for p in PROPS if (v := adb.sh(f"getprop {p}"))}
    s["meminfo_total_kib"] = int(adb.sh("grep MemTotal /proc/meminfo").split()[1])
    uid = adb.sh("su -c id 2>/dev/null")
    adb.root = "uid=0" in uid
    s["root"] = adb.root
    if not adb.root:
        print("warning: no working su; GPT, iomem and cmdline need root (Magisk/KernelSU)", file=sys.stderr)

    # DRAM banks: the ABL rewrites /memory; Linux exposes it as /proc/device-tree/memory*.
    banks = []
    nodes = adb.sh("ls -d /proc/device-tree/memory* 2>/dev/null", root=True).split()
    for node in nodes:
        reg = adb.sh(f"cat {node}/reg", binary=True, root=True)
        if reg:
            vals = be_cells(reg, 2)
            banks += [(vals[i], vals[i + 1]) for i in range(0, len(vals) - 1, 2) if vals[i + 1]]
    s["dram_banks"] = [{"base": hex(b), "size": hex(z)} for b, z in banks]
    s["dram_total_gib"] = round(sum(z for _, z in banks) / 2**30, 3)
    s["gen_liuqin_memory_dram_arg"] = ",".join(f"{b:#x}:{z:#x}" for b, z in banks)
    iomem = adb.sh("cat /proc/iomem", root=True)
    (out / "iomem.txt").write_text(iomem + "\n")
    fdt = adb.sh("cat /sys/firmware/fdt", binary=True, root=True)
    if fdt[:4] == b"\xd0\x0d\xfe\xed":
        (out / "fdt.dtb").write_bytes(fdt)
        s["fdt_bytes"] = len(fdt)

    # LUN 0 (sda): sysfs view of every partition, then the raw primary GPT.
    rows = []
    for name in adb.sh("ls /sys/class/block/ 2>/dev/null", root=True).split():
        if name.startswith("sda") and name[3:].isdigit():
            info = adb.sh(f"cat /sys/class/block/{name}/start /sys/class/block/{name}/size; "
                          f"grep PARTNAME /sys/class/block/{name}/uevent", root=True).split()
            if len(info) >= 3:
                rows.append({"node": name, "start_512": int(info[0]), "sectors_512": int(info[1]),
                             "partname": info[2].split("=", 1)[1]})
    rows.sort(key=lambda r: r["start_512"])
    s["sda_partitions"] = rows
    s["sda_total_512"] = int(adb.sh("cat /sys/class/block/sda/size", root=True) or 0)
    s["sda_logical_block"] = adb.sh("cat /sys/class/block/sda/queue/logical_block_size", root=True)
    raw = adb.sh("dd if=/dev/block/sda bs=4096 count=6 2>/dev/null", binary=True, root=True)
    if len(raw) == 6 * 4096:
        (out / "gpt-lun0-primary.bin").write_bytes(raw)
        s["gpt"] = parse_gpt(raw)
    by_name = {r["partname"]: r for r in rows}
    if "userdata" in by_name:
        u = by_name["userdata"]
        s["userdata"] = {"device": "/dev/block/" + u["node"], "first_lba": hex(u["start_512"] // 8),
                         "last_lba": hex((u["start_512"] + u["sectors_512"]) // 8 - 1),
                         "gib": round(u["sectors_512"] * 512 / 2**30, 3)}
    s["dual_boot_partitions"] = [n for n in ("linux_root", "linux_home") if n in by_name]

    # Panel and touch: the ABL names the panel on the command line.
    cmdline = adb.sh("cat /proc/cmdline", root=True)
    (out / "cmdline.txt").write_text(cmdline + "\n")
    s["panel_args"] = [w for w in cmdline.split() if "dsi" in w.lower() or "panel" in w.lower()]
    s["touch_firmware_on_vendor"] = sorted(set(adb.sh(
        "ls /vendor/firmware /vendor/firmware_mnt/image /odm/firmware 2>/dev/null | "
        "grep -iE 'novatek|nt36|m81|tp_|touch|csot|tianma'", root=True).split()))
    s["touch_dmesg"] = adb.sh("dmesg 2>/dev/null | grep -iE 'nvt|novatek|nt36532|lockdown|panel' | tail -40",
                              root=True).splitlines()
    s["by_name_slots"] = {n: adb.sh(f"readlink /dev/block/by-name/{n}") for n in
                          ("boot_a", "boot_b", "vendor_boot_a", "vendor_boot_b", "dtbo_a", "uefi_a",
                           "abl_a", "persist", "userdata", "super")}

    (out / "capture.json").write_text(json.dumps(s, indent=2) + "\n")
    # The shareable summary leaves out the serial, GUIDs and the raw tables.
    brief = {k: s.get(k) for k in ("props", "meminfo_total_kib", "root", "dram_banks", "dram_total_gib",
                                   "gen_liuqin_memory_dram_arg", "sda_total_512", "userdata",
                                   "dual_boot_partitions", "panel_args", "touch_firmware_on_vendor")}
    brief["props"] = {k: v for k, v in (brief["props"] or {}).items() if "serial" not in k}
    print(json.dumps(brief, indent=2, ensure_ascii=False))
    print(f"\nraw capture (private): {out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
