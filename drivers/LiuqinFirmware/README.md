# LiuqinFirmware

liuqin（小米平板 6 Pro，SM8475）UEFI 固件里由设备仓库自己提供的 EDK II 模块。目前只有一个库。

## FdtRamManagerLib

`RamManagerLib` 的实现，给不带高通厂商 DXE 驱动的固件用（`board.toml` `[firmware.defines]` `LIUQIN_VENDOR_HW = "0"`）。

- 为什么需要：QcomPkg 的 `RamManagerLib` 从厂商 RAM 分区协议读 DRAM 区间，那个协议由厂商驱动提供。厂商驱动不加载时，固件只剩静态内存表（DXE 堆约 124 MiB），DarwinBoot 申请不到 4 GiB 引导窗口。
- 做法：从 ABL 经 x0 传入的设备树读取 DRAM。Silicium 的 SEC 把这个地址存在 `gSiliciumEntryArgHobGuid` HOB 里。可用区间等于 `/memory` 的各个 bank，减去 `/reserved-memory` 的每个 reg、memreserve 表、设备树本身和 `/chosen` 的 initrd，再按页对齐，丢弃小于 2 MiB 的碎片。剩下的区间交给 Silicium 的 `RamManagerDxe`，由它扣掉固件内存表已经描述过的部分，再映射成 `EfiConventionalMemory`。
- 出错时：设备树缺失或格式不对，或者区间数量超出表的容量，就返回错误，不给任何区间。这时 DarwinBoot 报 `NO WINDOW`，不会把可能有其他所有者的内存交给内核。
- 日志：每个 bank 和每个可用区间各打一行 `LIUQINRAM:`，最后打一行汇总。

## 接入方式

- `board.toml` `[firmware] packages` 列出 `{tree}/drivers/LiuqinFirmware`；`scripts/prepare-liuqin-firmware-packages.py` 把本目录复制进构建树。
- `scripts/gate-liuqin-uefi-vendor.py`（`[firmware] preflight`）在 `LIUQIN_VENDOR_HW == 0` 时，把 `liuqin.dsc` 的 `RamManagerLib` 指向本库，把 `PlatformPeiLib` 指向 `SiliciumNullPkg` 的 `PlatformPeiLibNull`，并让 `APRIORI.inc`、`DXE.inc`、`RAW.inc` 里所有 `Binaries/` 模块都不加载。

## 验证情况

- 主机测试：用 libfdt 在主机上编译本库。在镜像打包的设备树里写入 ABL 的 6 个 bank，算出的区间跟 Python 模型逐条一致。在原厂系统里抓到的 ABL 设备树上，也读到了同样的 6 个 bank。
- 上机：尚未上机。
