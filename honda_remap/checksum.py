"""Kalkulasi & validasi checksum ROM Honda Keihin/PGM-FI.

Checksum yang salah adalah penyebab paling umum ECU tidak menyala (brick)
setelah edit BIN. Modul ini menyediakan beberapa algoritma yang dipakai
berbagai generasi ECU Honda, serta verifikasi sebelum/ sesudah patch.

Algoritma `honda8` diambil dari eculib/honda.py (HondaECU-1):
    checksum8bitHonda(data) = ((sum(data) ^ 0xFF) + 1) & 0xFF
    frame/ROM valid bila checksum8bitHonda(seluruh data) == 0
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Iterable

from .definitions import ChecksumSpec

ALGORITHMS = {
    "honda8": "Honda 8-bit two's complement (M16C / PGM-FI lama)",
    "add16_be": "Additive 16-bit sum, big-endian",
    "add16_le": "Additive 16-bit sum, little-endian",
    "twos16_be": "16-bit two's complement sum, big-endian",
    "twos16_le": "16-bit two's complement sum, little-endian",
    "crc16_ibm": "CRC-16/IBM-SDLC / ARC (poly 0x8005 reflected, init 0x0000)",
    "shindengen32": "Shindengen V850 32-bit LE word-sum two's complement",
    "unknown": "Belum teridentifikasi (read-only / dilarang flash)",
}


@dataclass
class ChecksumResult:
    valid: bool
    algorithm: str
    offset: int
    stored: int
    calculated: int
    message: str

    def __str__(self) -> str:
        status = "VALID" if self.valid else "TIDAK VALID"
        return (f"[{status}] {self.algorithm} @ 0x{self.offset:04X}: "
                f"tersimpan=0x{self.stored:04X}, dihitung=0x{self.calculated:04X}")


def _payload(rom: bytes | bytearray, spec: ChecksumSpec) -> tuple[bytes, int]:
    end = spec.range_end(len(rom))
    start = max(0, min(spec.start, len(rom)))
    end = max(start, min(end, len(rom)))
    slot_end = spec.offset + spec.size
    chunks = [bytes(rom[start:min(spec.offset, end)])]
    if slot_end < end:
        chunks.append(bytes(rom[max(slot_end, start):end]))
    return b"".join(chunks), start


_SHINDENGEN_SIG = bytes([0x11, 0x12, 0x13, 0x14, 0x15, 0x15, 0x17])


def find_shindengen_checksum_offset(data: bytes | bytearray) -> int | None:
    """Temukan slot checksum 4-byte Shindengen V850 lewat signature & marker.

    Referensi: josave-tuner/honda_flash.py (fix_shindengen_checksum).
    Signature `11 12 13 14 15 15 17`, lalu marker `D0 07`, dibulatkan ke
    batas 4 byte; checksum berada 4 byte sebelum marker tersebut.
    """
    pos = bytes(data).find(_SHINDENGEN_SIG)
    if pos < 0:
        return None
    loc2 = pos + len(_SHINDENGEN_SIG)
    while loc2 < len(data) - 6:
        if data[loc2] == 0xD0 and data[loc2 + 1] == 0x07:
            found = loc2 - (loc2 % 4)
            ck = found - 4
            if 0 <= ck and ck + 4 <= len(data):
                return ck
            return None
        loc2 += 1
    return None


def shindengen32_checksum(data: bytes | bytearray, start: int = 0,
                          end: int | None = None, slot: int | None = None) -> int:
    """Two's complement dari jumlah word 32-bit little-endian (slot dikecualikan)."""
    stop = len(data) if end is None else min(end, len(data))
    total = 0
    i = start
    while i + 4 <= stop:
        if slot is None or not (slot <= i < slot + 4):
            total = (total + int.from_bytes(data[i:i + 4], "little")) & 0xFFFFFFFF
        i += 4
    return (-total) & 0xFFFFFFFF


def crc16_ibm(data: bytes, crc: int = 0) -> int:
    """CRC-16/IBM-SDLC (sama dengan CRC-16/ARC): poly 0x8005 reflected 0xA001, init 0x0000.

    Nilai check untuk "123456789" = 0xBB3D.
    """
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ (0xA001 if crc & 1 else 0)
    return crc & 0xFFFF


def calculate_checksum(rom: bytes | bytearray, spec: ChecksumSpec) -> int:
    payload, _ = _payload(rom, spec)
    alg = spec.algorithm.lower()
    if alg == "honda8":
        return ((sum(payload) ^ 0xFF) + 1) & 0xFF
    if alg in ("add16_be", "add16_le", "twos16_be", "twos16_le"):
        total = sum(payload) & 0xFFFF
        if alg.startswith("twos16"):
            total = (-total) & 0xFFFF
        return total
    if alg == "crc16_ibm":
        return crc16_ibm(payload)
    if alg == "shindengen32":
        slot = spec.offset if spec.offset else find_shindengen_checksum_offset(rom)
        if slot is None:
            raise ValueError("Signature/checksum Shindengen V850 tidak ditemukan")
        return shindengen32_checksum(rom, spec.start, spec.range_end(len(rom)), slot)
    raise ValueError(f"Algoritma checksum tidak dikenal: {spec.algorithm}")


def _resolve_spec(rom: bytes | bytearray, spec: ChecksumSpec) -> ChecksumSpec:
    if spec.algorithm.lower() == "shindengen32" and not spec.offset:
        off = find_shindengen_checksum_offset(rom)
        if off is not None:
            return replace(spec, offset=off, size=4)
    return spec


def verify_checksum(rom: bytes | bytearray, spec: ChecksumSpec) -> ChecksumResult:
    spec = _resolve_spec(rom, spec)
    if spec.offset < 0 or spec.offset + spec.size > len(rom):
        return ChecksumResult(
            False, spec.algorithm, spec.offset, 0, 0,
            f"Offset checksum 0x{spec.offset:X} di luar batas ROM ({len(rom)} byte)",
        )
    endian = "little" if spec.algorithm.lower() == "shindengen32" else "big"
    stored = int.from_bytes(rom[spec.offset:spec.offset + spec.size], endian)
    if spec.algorithm.lower() == "unknown":
        return ChecksumResult(
            False, spec.algorithm, spec.offset, stored, 0,
            "Algoritma checksum belum diketahui untuk ECU ini — jangan flash",
        )
    calculated = calculate_checksum(rom, spec)
    _, start = _payload(rom, spec)
    end = spec.range_end(len(rom))
    valid = stored == calculated
    return ChecksumResult(
        valid, spec.algorithm, spec.offset, stored, calculated,
        (f"Checksum valid (rentang 0x{start:04X}..0x{end:04X}, "
         f"slot 0x{spec.offset:04X}, {spec.size} byte)")
        if valid else
        (f"Checksum tidak cocok — perlu patch sebelum flash "
         f"(tersimpan=0x{stored:X}, harusnya=0x{calculated:X})"),
    )


def patch_checksum(rom: bytearray, spec: ChecksumSpec) -> ChecksumResult:
    """Hitung ulang checksum dan tulis ke slot checksum. Mengubah `rom` in-place."""
    spec = _resolve_spec(rom, spec)
    if spec.offset < 0 or spec.offset + spec.size > len(rom):
        return verify_checksum(rom, spec)
    value = calculate_checksum(rom, spec)
    endian = "little" if spec.algorithm.lower() == "shindengen32" else "big"
    rom[spec.offset:spec.offset + spec.size] = value.to_bytes(spec.size, endian)
    return verify_checksum(rom, spec)


def validate_honda8_frame(data: bytes | bytearray) -> bool:
    """Validasi checksum bingkai protokol Honda (eculib)."""
    if not data:
        return False
    return ((sum(data) ^ 0xFF) + 1) & 0xFF == 0


def load_checksum_database(path: str | Path) -> list[dict]:
    path = Path(path)
    if not path.is_file():
        return []
    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    return raw.get("entries", raw if isinstance(raw, list) else [])


def find_checksum_entry(entries: Iterable[dict], rom_id: str) -> dict | None:
    needle = rom_id.strip().lower()
    for e in entries:
        for key in ("pn", "rom_id", "keihin_code", "ecu_id"):
            if str(e.get(key, "")).lower() == needle:
                return e
    return None
