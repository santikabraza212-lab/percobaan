r"""Analisis statis BIN ECU (read-only): string, struktur, dan kandidat checksum.

Contoh:
    py -3.12 tools\analyze_bin.py "D:\...\30400-K81H-N52.bin"
"""

from __future__ import annotations

import math
import re
import struct
import sys
import zlib
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from honda_remap.checksum import crc16_ibm


def strings(data: bytes, min_len: int = 4, limit: int = 60) -> list[tuple[int, str]]:
    out = []
    for m in re.finditer(rb"[ -~]{%d,}" % min_len, data):
        out.append((m.start(), m.group().decode("ascii", "replace")))
    return out[:limit]


def crc16_ccitt(data: bytes) -> int:
    crc = 0xFFFF
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def checksum_scan(data: bytes) -> None:
    n = len(data)
    total = sum(data)
    print(f"\n-- Info checksum --")
    print(f"  sum semua byte = 0x{total:08X} (mod16=0x{total & 0xFFFF:04X}, "
          f"twos16=0x{(-total) & 0xFFFF:04X}, mod32=0x{total & 0xFFFFFFFF:08X}, "
          f"twos32=0x{(-total) & 0xFFFFFFFF:08X})")
    print(f"  crc16_ibm={crc16_ibm(data):04X}, crc16_ccitt={crc16_ccitt(data):04X}, "
          f"crc32={zlib.crc32(data) & 0xFFFFFFFF:08X}")

    # Kandidat slot: 64 byte terakhir + 32 byte pertama + area vektor
    candidates = set(range(max(0, n - 64), n - 3)) | set(range(0, 32))
    hits = []
    for off in sorted(candidates):
        for size, endian in ((2, "big"), (2, "little"), (4, "big"), (4, "little")):
            if off + size > n:
                continue
            stored = int.from_bytes(data[off:off + size], endian)
            payload = data[:off] + data[off + size:]
            s = sum(payload)
            vals = {
                "sum": s & ((1 << (size * 8)) - 1),
                "twos": (-s) & ((1 << (size * 8)) - 1),
            }
            if size == 2:
                vals["crc16_ibm"] = crc16_ibm(payload)
                vals["crc16_ccitt"] = crc16_ccitt(payload)
            elif size == 4:
                vals["crc32"] = zlib.crc32(payload) & 0xFFFFFFFF
            for alg, calc in vals.items():
                if calc == stored:
                    hits.append((off, size, endian, alg, stored))
    print("  Kandidat cocok (offset, size, endian, algoritma, nilai):")
    for h in hits[:40]:
        print("   ", f"0x{h[0]:06X}, {h[1]}B, {h[2]}, {h[3]}, 0x{h[4]:X}")
    if not hits:
        print("    (tidak ada kecocokan pada slot umum; checksum mungkin mencakup rentang "
              "tertentu atau memakai algoritma Shindengen khusus)")


def main() -> None:
    path = Path(sys.argv[1])
    data = path.read_bytes()
    n = len(data)
    counts = Counter(data)
    ff = counts[0xFF] / n * 100
    ent = -sum((c / n) * math.log2(c / n) for c in counts.values())
    print(f"File: {path}")
    print(f"Ukuran: {n} byte ({n/1024:.0f} KB), entropy={ent:.2f} bit/byte, 0xFF={ff:.1f}%")

    # Blok terakhir yang tidak seluruhnya 0xFF
    last = n - 1
    while last > 0 and data[last] == 0xFF:
        last -= 1
    print(f"Byte bukan-0xFF terakhir: 0x{last:06X}")
    print("32 byte terakhir:", data[-32:].hex(" "))

    # String ASCII
    strs = strings(data, min_len=5, limit=80)
    print(f"\n-- String ASCII (menampilkan {len(strs)} pertama dari {len(strs)}) --")
    for off, s in strs:
        print(f"  0x{off:06X}: {s[:100]}")

    checksum_scan(data)


if __name__ == "__main__":
    main()
