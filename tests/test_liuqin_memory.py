"""Run with: python3 -m unittest discover -s tests"""
from pathlib import Path
import runpy
import unittest


memory = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'scripts/gen-liuqin-memory.py'))


class MemoryRanges(unittest.TestCase):
    def test_12gb_adt_uses_the_whole_high_span(self):
        banks = memory['DRAM_12GB']
        runs = memory['contiguous_runs'](banks)
        self.assertEqual(sum(n for _, n in runs), sum(n for _, n in banks))
        block = memory['dts_block'](runs, [])
        self.assertIn('memory@840000000 { device_type = "memory"; reg = <0x8 0x40000000 0x2 0x40000000>', block)
        self.assertEqual(block.count('dram-bank-'), 4)
        self.assertNotRegex(block, r'dram-bank-\d+@(?:840000000|900000000)\b')

    def test_gap_and_reserved_hole_are_not_usable(self):
        runs = memory['contiguous_runs']([(0x3000, 0x3000), (0, 0x2000), (0x6000, 0x2000)])
        self.assertEqual(runs, [(0, 0x2000), (0x3000, 0x5000)])
        self.assertEqual(memory['subtract'](runs, [('hole', 0x5000, 0x2000)]),
                         [(0, 0x2000), (0x3000, 0x2000), (0x7000, 0x1000)])

    def test_overlapping_banks_rejected(self):
        with self.assertRaises(ValueError):
            memory['contiguous_runs']([(0, 0x2000), (0x1000, 0x3000)])
