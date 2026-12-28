"""Buat file BIN contoh (simulasi) yang valid untuk definisi DEMO_Generic_Keihin_64K.

Jalankan:
    py -3.12 samples/make_demo_rom.py

Output: samples/demo_stock.bin (65536 byte, checksum 8-bit Honda valid).
File ini HANYA untuk latihan offline / pengujian aplikasi.
"""

from __future__ import annotations

import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from honda_remap.checksum import patch_checksum
from honda_remap.definitions import load_definition

SIZE = 65536


def build() -> bytearray:
    rom = bytearray(SIZE)
    for i in range(SIZE):
        rom[i] = (i * 7 + 0x3D) & 0xFF  # isi latar yang menyerupai flash terpakai

    # Axis RPM: 2000..10000 step 533 RPM (disimpan 16-bit BE = RPM*2)
    for c in range(16):
        rpm = 2000 + c * 533
        struct.pack_into(">H", rom, 0x1F00 + c * 2, rpm * 2)
    # Axis TPS: 0..93.75% (disimpan 8-bit = TPS/6.25)
    for r in range(16):
        rom[0x1F20 + r] = r * 16

    # Fuel map: 16x16, raw = us/20, naik bersama TPS & RPM
    for r in range(16):
        for c in range(16):
            us = 900 + r * 180 + c * 95 + (r * c) // 6
            rom[0x2000 + r * 16 + c] = max(0, min(255, int(round(us / 20))))

    # Ignition map: 16x16, raw = (deg + 5) / 0.5
    for r in range(16):
        for c in range(16):
            deg = 8 + c * 1.4 - r * 0.35
            rom[0x2200 + r * 16 + c] = max(0, min(255, int(round((deg + 5) / 0.5))))

    struct.pack_into(">H", rom, 0x1A20, 10500)  # RPM limiter
    struct.pack_into(">H", rom, 0x1B00, 1600)   # Target idle

    definition = load_definition(ROOT / "definitions" / "demo_generic_keihin.json")
    result = patch_checksum(rom, definition.checksum)
    assert result.valid, result
    return rom


if __name__ == "__main__":
    out = Path(__file__).resolve().parent / "demo_stock.bin"
    out.write_bytes(build())
    print(f"Dibuat: {out} ({out.stat().st_size} byte)")
