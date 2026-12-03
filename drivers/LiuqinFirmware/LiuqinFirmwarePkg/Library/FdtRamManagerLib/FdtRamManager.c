/** @file
  RamManagerLib for liuqin when the firmware carries no Qualcomm vendor driver.

  With LIUQIN_VENDOR_HW = 0 no QcomPkg DXE binary runs, so the RAM partition
  protocol that QcomPkg's RamManagerLib reads does not exist. ABL writes the
  device tree's /memory node from the same RAM partition table and passes the
  tree in x0; Silicium's SEC keeps that address in gSiliciumEntryArgHobGuid.
  This library reads the tree instead.

  Usable = /memory banks minus every /reserved-memory reg range, every
  memreserve entry, the tree itself and the initrd (/chosen linux,initrd-start
  and linux,initrd-end): PongBootMemoryDxe copies the PONGFAT1 payload out of
  the initrd only at ReadyToBoot, after RamManagerDxe has run. Banks are
  narrowed and cuts widened to whole pages, and pieces under 2 MiB are dropped.
  RamManagerDxe then maps what the firmware's own memory map does not already
  describe as EfiConventionalMemory, as it does with the vendor protocol.

  A missing or malformed tree, or more ranges than the tables hold, returns an
  error and no range. RamManagerDxe then adds no memory and DarwinBoot reports
  NO WINDOW, rather than the firmware handing out memory another owner uses.

  Copyright (c) 2026, UniXNU-liuqin contributors. All rights reserved.
  SPDX-License-Identifier: BSD-2-Clause-Patent
**/

#include <PiDxe.h>
#include <Library/ArmMmuLib.h>
#include <Library/BaseLib.h>
#include <Library/BaseMemoryLib.h>
#include <Library/DebugLib.h>
#include <Library/FdtLib.h>
#include <Library/HobLib.h>
#include <Library/MemoryAllocationLib.h>
#include <Library/RamManagerLib.h>

#define LIUQIN_MAX_BANKS   32
#define LIUQIN_MAX_CUTS    256
#define LIUQIN_MAX_PIECES  255          // RangeCount is a UINT8
#define LIUQIN_MAX_FDT     SIZE_2MB
#define LIUQIN_MIN_PIECE   SIZE_2MB
#define LIUQIN_PAGE_MASK   ((UINT64)EFI_PAGE_SIZE - 1)

typedef struct {
  UINT64    Base;
  UINT64    End;                        // exclusive
} LIUQIN_RANGE;

STATIC LIUQIN_RANGE  mBanks[LIUQIN_MAX_BANKS];
STATIC LIUQIN_RANGE  mCuts[LIUQIN_MAX_CUTS];
STATIC LIUQIN_RANGE  mPieces[LIUQIN_MAX_PIECES];
STATIC LIUQIN_RANGE  mScratch[LIUQIN_MAX_PIECES];

//
// The tree ABL placed need not lie inside the firmware's static map. AT reports
// a translation fault without touching the address; PongBootMemoryDxe maps the
// same tree the same way later.
//
STATIC
EFI_STATUS
MapForRead (
  IN UINT64  Address,
  IN UINT64  Size
  )
{
  UINT64  Base;
  UINT64  End;
  UINT64  Page;
  UINT64  El;
  UINT64  Par;

  if ((Address < SIZE_1MB) || (Size == 0) || (Size > LIUQIN_MAX_FDT) ||
      (Address >= LShiftU64 (1, 48)) || (Size > LShiftU64 (1, 48) - Address))
  {
    return EFI_INVALID_PARAMETER;
  }

  Base = Address & ~LIUQIN_PAGE_MASK;
  End  = ALIGN_VALUE (Address + Size, EFI_PAGE_SIZE);
  __asm__ volatile ("mrs %0, CurrentEL" : "=r" (El));
  for (Page = Base; Page < End; Page += EFI_PAGE_SIZE) {
    if (El == 4) {
      __asm__ volatile ("at s1e1r, %1; isb; mrs %0, par_el1" : "=r" (Par) : "r" (Page) : "memory");
    } else if (El == 8) {
      __asm__ volatile ("at s1e2r, %1; isb; mrs %0, par_el1" : "=r" (Par) : "r" (Page) : "memory");
    } else {
      return EFI_UNSUPPORTED;
    }

    if ((Par & 1) != 0) {
      return ArmSetMemoryAttributes (Base, End - Base, EFI_MEMORY_WB | EFI_MEMORY_XP, 0);
    }
  }

  return EFI_SUCCESS;
}

STATIC
EFI_STATUS
AddRange (
  IN OUT LIUQIN_RANGE  *Table,
  IN OUT UINTN         *Count,
  IN     UINTN         Max,
  IN     UINT64        Base,
  IN     UINT64        Size
  )
{
  if (Size == 0) {
    return EFI_SUCCESS;
  }

  if ((Base > MAX_UINT64 - Size) || (*Count >= Max)) {
    return EFI_BUFFER_TOO_SMALL;
  }

  Table[*Count].Base = Base;
  Table[*Count].End  = Base + Size;
  (*Count)++;
  return EFI_SUCCESS;
}

STATIC
UINT64
ReadCells (
  IN CONST UINT8  *Data,
  IN UINT32       Cells
  )
{
  if (Cells == 2) {
    return Fdt64ToCpu (ReadUnaligned64 ((CONST UINT64 *)Data));
  }

  return Fdt32ToCpu (ReadUnaligned32 ((CONST UINT32 *)Data));
}

STATIC
UINT32
GetCells (
  IN CONST VOID   *Fdt,
  IN INT32        Node,
  IN CONST CHAR8  *Name,
  IN UINT32       Default
  )
{
  CONST VOID  *Prop;
  INT32       Length;

  Prop = FdtGetProp (Fdt, Node, Name, &Length);
  if ((Prop == NULL) || (Length != sizeof (UINT32))) {
    return Default;
  }

  return Fdt32ToCpu (ReadUnaligned32 ((CONST UINT32 *)Prop));
}

//
// A node without reg (a reserved-memory pool placed by size and alloc-ranges)
// fixes no address and adds nothing.
//
STATIC
EFI_STATUS
CollectReg (
  IN     CONST VOID    *Fdt,
  IN     INT32         Node,
  IN     UINT32        AddressCells,
  IN     UINT32        SizeCells,
  IN OUT LIUQIN_RANGE  *Table,
  IN OUT UINTN         *Count,
  IN     UINTN         Max
  )
{
  CONST UINT8  *Reg;
  INT32        Length;
  UINT32       Entry;
  UINT32       Offset;
  EFI_STATUS   Status;

  if ((AddressCells < 1) || (AddressCells > 2) || (SizeCells < 1) || (SizeCells > 2)) {
    return EFI_UNSUPPORTED;
  }

  Reg = FdtGetProp (Fdt, Node, "reg", &Length);
  if (Reg == NULL) {
    return EFI_SUCCESS;
  }

  Entry = (AddressCells + SizeCells) * sizeof (UINT32);
  if ((Length < 0) || (((UINT32)Length % Entry) != 0)) {
    return EFI_COMPROMISED_DATA;
  }

  for (Offset = 0; Offset < (UINT32)Length; Offset += Entry) {
    Status = AddRange (
               Table,
               Count,
               Max,
               ReadCells (Reg + Offset, AddressCells),
               ReadCells (Reg + Offset + AddressCells * sizeof (UINT32), SizeCells)
               );
    if (EFI_ERROR (Status)) {
      return Status;
    }
  }

  return EFI_SUCCESS;
}

STATIC
BOOLEAN
ReadChosenAddress (
  IN  CONST VOID   *Fdt,
  IN  INT32        Chosen,
  IN  CONST CHAR8  *Name,
  OUT UINT64       *Value
  )
{
  CONST VOID  *Prop;
  INT32       Length;

  Prop = FdtGetProp (Fdt, Chosen, Name, &Length);
  if ((Prop == NULL) || ((Length != 4) && (Length != 8))) {
    return FALSE;
  }

  *Value = ReadCells (Prop, (UINT32)Length / sizeof (UINT32));
  return TRUE;
}

STATIC
EFI_STATUS
LocateEntryFdt (
  OUT CONST VOID  **Fdt
  )
{
  EFI_HOB_GUID_TYPE  *Hob;
  UINT64             Address;
  EFI_STATUS         Status;

  Hob = GetFirstGuidHob (&gSiliciumEntryArgHobGuid);
  if ((Hob == NULL) || (GET_GUID_HOB_DATA_SIZE (Hob) < sizeof (Address))) {
    return EFI_NOT_FOUND;
  }

  CopyMem (&Address, GET_GUID_HOB_DATA (Hob), sizeof (Address));
  if ((Address == 0) || (Address > MAX_UINTN) || ((Address & 3) != 0)) {
    return EFI_NOT_FOUND;
  }

  Status = MapForRead (Address, 40);
  if (EFI_ERROR (Status)) {
    return Status;
  }

  if ((FdtCheckHeader ((VOID *)(UINTN)Address) != 0) || (FdtTotalSize ((VOID *)(UINTN)Address) > LIUQIN_MAX_FDT)) {
    return EFI_COMPROMISED_DATA;
  }

  Status = MapForRead (Address, FdtTotalSize ((VOID *)(UINTN)Address));
  if (EFI_ERROR (Status)) {
    return Status;
  }

  *Fdt = (CONST VOID *)(UINTN)Address;
  return EFI_SUCCESS;
}

STATIC
EFI_STATUS
CollectRanges (
  IN  CONST VOID  *Fdt,
  OUT UINTN       *BankCount,
  OUT UINTN       *CutCount
  )
{
  INT32        Root;
  INT32        Node;
  INT32        Reserved;
  INT32        Chosen;
  INT32        Length;
  CONST UINT8  *Type;
  UINT32       AddressCells;
  UINT32       SizeCells;
  INTN         Index;
  INTN         Entries;
  UINT64       Base;
  UINT64       End;
  EFI_STATUS   Status;

  *BankCount = 0;
  *CutCount  = 0;

  Root = FdtPathOffset (Fdt, "/");
  if (Root < 0) {
    return EFI_COMPROMISED_DATA;
  }

  // Devicetree specification defaults: #address-cells 2, #size-cells 1.
  AddressCells = GetCells (Fdt, Root, "#address-cells", 2);
  SizeCells    = GetCells (Fdt, Root, "#size-cells", 1);
  for (Node = FdtFirstSubnode (Fdt, Root); Node >= 0; Node = FdtNextSubnode (Fdt, Node)) {
    Type = FdtGetProp (Fdt, Node, "device_type", &Length);
    if ((Type == NULL) || (Length != sizeof ("memory")) || (CompareMem (Type, "memory", sizeof ("memory")) != 0)) {
      continue;
    }

    Status = CollectReg (Fdt, Node, AddressCells, SizeCells, mBanks, BankCount, LIUQIN_MAX_BANKS);
    if (EFI_ERROR (Status)) {
      return Status;
    }
  }

  Reserved = FdtPathOffset (Fdt, "/reserved-memory");
  if (Reserved >= 0) {
    UINT32  ReservedAddressCells = GetCells (Fdt, Reserved, "#address-cells", AddressCells);
    UINT32  ReservedSizeCells    = GetCells (Fdt, Reserved, "#size-cells", SizeCells);

    for (Node = FdtFirstSubnode (Fdt, Reserved); Node >= 0; Node = FdtNextSubnode (Fdt, Node)) {
      Status = CollectReg (Fdt, Node, ReservedAddressCells, ReservedSizeCells, mCuts, CutCount, LIUQIN_MAX_CUTS);
      if (EFI_ERROR (Status)) {
        return Status;
      }
    }
  }

  Entries = FdtGetNumberOfReserveMapEntries (Fdt);
  for (Index = 0; Index < Entries; Index++) {
    if (FdtGetReserveMapEntry (Fdt, Index, &Base, &End) != 0) {
      return EFI_COMPROMISED_DATA;
    }

    // End holds the size here.
    Status = AddRange (mCuts, CutCount, LIUQIN_MAX_CUTS, Base, End);
    if (EFI_ERROR (Status)) {
      return Status;
    }
  }

  Status = AddRange (mCuts, CutCount, LIUQIN_MAX_CUTS, (UINT64)(UINTN)Fdt, FdtTotalSize (Fdt));
  if (EFI_ERROR (Status)) {
    return Status;
  }

  Chosen = FdtPathOffset (Fdt, "/chosen");
  if ((Chosen >= 0) &&
      ReadChosenAddress (Fdt, Chosen, "linux,initrd-start", &Base) &&
      ReadChosenAddress (Fdt, Chosen, "linux,initrd-end", &End) &&
      (End > Base))
  {
    Status = AddRange (mCuts, CutCount, LIUQIN_MAX_CUTS, Base, End - Base);
    if (EFI_ERROR (Status)) {
      return Status;
    }
  }

  return (*BankCount == 0) ? EFI_NOT_FOUND : EFI_SUCCESS;
}

STATIC
EFI_STATUS
SubtractCuts (
  IN  UINTN  BankCount,
  IN  UINTN  CutCount,
  OUT UINTN  *PieceCount
  )
{
  UINTN   Count;
  UINTN   Out;
  UINTN   Index;
  UINTN   Cut;
  UINT64  CutBase;
  UINT64  CutEnd;
  UINT64  Base;
  UINT64  End;

  Count = 0;
  for (Index = 0; Index < BankCount; Index++) {
    Base = ALIGN_VALUE (mBanks[Index].Base, EFI_PAGE_SIZE);
    End  = mBanks[Index].End & ~LIUQIN_PAGE_MASK;
    if (End <= Base) {
      continue;
    }

    if (Count >= LIUQIN_MAX_PIECES) {
      return EFI_BUFFER_TOO_SMALL;
    }

    mPieces[Count].Base = Base;
    mPieces[Count].End  = End;
    Count++;
  }

  for (Cut = 0; Cut < CutCount; Cut++) {
    CutBase = mCuts[Cut].Base & ~LIUQIN_PAGE_MASK;
    CutEnd  = (mCuts[Cut].End > MAX_UINT64 - LIUQIN_PAGE_MASK) ? MAX_UINT64 : ALIGN_VALUE (mCuts[Cut].End, EFI_PAGE_SIZE);
    Out     = 0;
    for (Index = 0; Index < Count; Index++) {
      Base = mPieces[Index].Base;
      End  = mPieces[Index].End;
      if ((CutEnd <= Base) || (CutBase >= End)) {
        if (Out >= LIUQIN_MAX_PIECES) {
          return EFI_BUFFER_TOO_SMALL;
        }

        mScratch[Out++] = mPieces[Index];
        continue;
      }

      if (Base < CutBase) {
        if (Out >= LIUQIN_MAX_PIECES) {
          return EFI_BUFFER_TOO_SMALL;
        }

        mScratch[Out].Base = Base;
        mScratch[Out].End  = CutBase;
        Out++;
      }

      if (CutEnd < End) {
        if (Out >= LIUQIN_MAX_PIECES) {
          return EFI_BUFFER_TOO_SMALL;
        }

        mScratch[Out].Base = CutEnd;
        mScratch[Out].End  = End;
        Out++;
      }
    }

    CopyMem (mPieces, mScratch, Out * sizeof (LIUQIN_RANGE));
    Count = Out;
  }

  Out = 0;
  for (Index = 0; Index < Count; Index++) {
    if (mPieces[Index].End - mPieces[Index].Base >= LIUQIN_MIN_PIECE) {
      mPieces[Out++] = mPieces[Index];
    }
  }

  *PieceCount = Out;
  return EFI_SUCCESS;
}

/**
  This Function returns the Memory Ranges that are Usable by UEFI & the OS.

  @param[out] Range                        - The usable Memory Ranges.
  @param[out] RangeCount                   - The Amount of Memory Ranges.
**/
EFI_STATUS
GetUsableMemoryRanges (
  OUT EFI_MEMORY_RANGE  **Range,
  OUT UINT8             *RangeCount
  )
{
  CONST VOID        *Fdt;
  EFI_MEMORY_RANGE  *Ranges;
  UINTN             BankCount;
  UINTN             CutCount;
  UINTN             PieceCount;
  UINTN             Index;
  UINT64            Bytes;
  EFI_STATUS        Status;

  *Range      = NULL;
  *RangeCount = 0;
  Fdt         = NULL;
  BankCount   = 0;
  CutCount    = 0;
  PieceCount  = 0;

  Status = LocateEntryFdt (&Fdt);
  if (!EFI_ERROR (Status)) {
    Status = CollectRanges (Fdt, &BankCount, &CutCount);
  }

  if (!EFI_ERROR (Status)) {
    Status = SubtractCuts (BankCount, CutCount, &PieceCount);
  }

  if (!EFI_ERROR (Status) && (PieceCount == 0)) {
    Status = EFI_NOT_FOUND;
  }

  if (EFI_ERROR (Status)) {
    DEBUG ((DEBUG_ERROR, "LIUQINRAM: no usable DRAM from the boot device tree: %r\n", Status));
    return Status;
  }

  for (Index = 0; Index < BankCount; Index++) {
    DEBUG ((DEBUG_ERROR, "LIUQINRAM: bank 0x%lx-0x%lx\n", mBanks[Index].Base, mBanks[Index].End));
  }

  Ranges = AllocateZeroPool (sizeof (EFI_MEMORY_RANGE) * PieceCount);
  if (Ranges == NULL) {
    return EFI_OUT_OF_RESOURCES;
  }

  Bytes = 0;
  for (Index = 0; Index < PieceCount; Index++) {
    Ranges[Index].Address = mPieces[Index].Base;
    Ranges[Index].Length  = mPieces[Index].End - mPieces[Index].Base;
    Bytes                += Ranges[Index].Length;
    DEBUG ((DEBUG_ERROR, "LIUQINRAM: usable 0x%lx-0x%lx\n", mPieces[Index].Base, mPieces[Index].End));
  }

  DEBUG ((
    DEBUG_ERROR,
    "LIUQINRAM: %u banks, %u cuts, %u usable ranges, 0x%lx bytes (tree at 0x%lx)\n",
    (UINT32)BankCount,
    (UINT32)CutCount,
    (UINT32)PieceCount,
    Bytes,
    (UINT64)(UINTN)Fdt
    ));

  *Range      = Ranges;
  *RangeCount = (UINT8)PieceCount;
  return EFI_SUCCESS;
}
