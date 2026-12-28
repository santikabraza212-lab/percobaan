"""Pemetaan region & pencarian kandidat tabel 2D pada BIN ECU (read-only, HEURISTIK).

Hasilnya HIPOTESIS untuk riset — bukan definisi terverifikasi. Jangan dipakai
untuk flash sebelum divalidasi terhadap perubahan data / tool referensi.
"""

from __future__ import annotations

import math
import sys
from pathlib import Path


def entropy(block: bytes) -> float:
    counts = [0] * 256
    for b in block:
        counts[b] += 1
    n = len(block)
    return -sum((c / n) * math.log2(c / n) for c in counts if c)


def block_map(data: bytes, step: int = 0x1000) -> None:
    print("\n-- Peta blok 4KB (non-FF% / entropy) --")
    for off in range(0, len(data), step):
        blk = data[off:off + step]
        used = sum(1 for b in blk if b != 0xFF) / len(blk) * 100
        if used > 0.5 or off < 0x2000 or off >= len(data) - 0x1000:
            print(f"  0x{off:06X}: {used:5.1f}%  H={entropy(blk):.2f}")


def table_score(vals: list[int], bits: int) -> tuple[float, int, int] | None:
    if any(v == 0xFFFF or v == 0xFF for v in vals) if bits == 16 else any(v == 0xFF for v in vals):
        return None
    lo, hi = min(vals), max(vals)
    if hi - lo < 4:
        return None
    # Smoothness: rata-rata selisih absolut tetangga dibanding rentang
    diffs = []
    for r in range(16):
        for c in range(16):
            v = vals[r * 16 + c]
            if c + 1 < 16:
                diffs.append(abs(v - vals[r * 16 + c + 1]))
            if r + 1 < 16:
                diffs.append(abs(v - vals[(r + 1) * 16 + c]))
    avg = sum(diffs) / len(diffs)
    smoothness = avg / (hi - lo)
    if smoothness > 0.20:
        return None
    # Skor: deretan halus & rentang bermakna
    score = (1 - smoothness) * math.log2(hi - lo + 1)
    return score, lo, hi


def find_grids(data: bytes, bits: int, stride: int, step: int = 2) -> list[tuple]:
    n = 256 * stride
    out = []
    for off in range(0, len(data) - n, step):
        if bits == 8:
            vals = list(data[off:off + 256])
        else:
            try:
                vals = list(struct.unpack("<256H", data[off:off + 512]))
            except struct.error:
                break
        res = table_score(vals, bits)
        if res:
            score, lo, hi = res
            out.append((score, off, lo, hi))
    out.sort(reverse=True)
    return out[:15]


def main() -> None:
    import struct
    globals()["struct"] = struct
    path = Path(sys.argv[1])
    data = path.read_bytes()
    print(f"File: {path} ({len(data)} byte)")
    block_map(data)
    for bits, stride in ((8, 1), (16, 2)):
        print(f"\n-- Kandidat grid 16x16, {bits}-bit (HIPOTESIS) --")
        for score, off, lo, hi in find_grids(data, bits, stride, step=4):
            print(f"  0x{off:06X}: skor={score:.2f}, min={lo}, max={hi}")


if __name__ == "__main__":
    main()
