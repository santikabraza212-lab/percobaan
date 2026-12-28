"""Dokumen ROM .bin: baca/tulis tabel, undo/redo, diff, dan ekspor aman."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .checksum import ChecksumResult, patch_checksum, verify_checksum
from .definitions import (
    Definition,
    TableDef,
    compile_math,
    read_int,
    solve_raw,
    write_int,
)


@dataclass
class ChangeRange:
    start: int
    end: int          # eksklusif
    count: int


class RomDocument:
    def __init__(self, data: bytes | bytearray, definition: Definition | None = None,
                 path: str | Path | None = None):
        self.original = bytes(data)
        self.data = bytearray(data)
        self.definition = definition
        self.path = Path(path) if path else None
        self.undo_stack: list[list[tuple[int, bytes]]] = []
        self.redo_stack: list[list[tuple[int, bytes]]] = []
        self.max_undo = 100

    @classmethod
    def load(cls, path: str | Path, definition: Definition | None = None) -> "RomDocument":
        path = Path(path)
        return cls(path.read_bytes(), definition, path)

    @property
    def size(self) -> int:
        return len(self.data)

    @property
    def dirty(self) -> bool:
        return self.data != self.original

    def checksum_status(self) -> ChecksumResult | None:
        if self.definition is None:
            return None
        return verify_checksum(self.data, self.definition.checksum)

    def apply_patch(self, changes: list[tuple[int, bytes]]) -> None:
        """Terapkan perubahan byte sebagai satu langkah undo.

        `changes`: daftar (offset, byte_baru) dengan panjang sama dengan lama.
        """
        if not changes:
            return
        undo: list[tuple[int, bytes]] = []
        for offset, new_bytes in changes:
            if offset < 0 or offset + len(new_bytes) > len(self.data):
                raise ValueError(f"Patch 0x{offset:X} (+{len(new_bytes)}) di luar batas ROM")
            undo.append((offset, bytes(self.data[offset:offset + len(new_bytes)])))
            self.data[offset:offset + len(new_bytes)] = new_bytes
        self.undo_stack.append(undo)
        if len(self.undo_stack) > self.max_undo:
            self.undo_stack.pop(0)
        self.redo_stack.clear()

    def undo(self) -> bool:
        if not self.undo_stack:
            return False
        patch = self.undo_stack.pop()
        redo: list[tuple[int, bytes]] = []
        for offset, old in patch:
            redo.append((offset, bytes(self.data[offset:offset + len(old)])))
            self.data[offset:offset + len(old)] = old
        self.redo_stack.append(redo)
        return True

    def redo(self) -> bool:
        if not self.redo_stack:
            return False
        patch = self.redo_stack.pop()
        undo: list[tuple[int, bytes]] = []
        for offset, new in patch:
            undo.append((offset, bytes(self.data[offset:offset + len(new)])))
            self.data[offset:offset + len(new)] = new
        self.undo_stack.append(undo)
        return True

    # ------------------------------------------------------------------
    # Akses tabel
    # ------------------------------------------------------------------

    def _cell_raw(self, table: TableDef, row: int, col: int) -> int:
        return read_int(
            self.data,
            table.cell_offset(row, col),
            table.element_bits,
            table.little_endian,
            table.signed,
        )

    def read_cell(self, table: TableDef, row: int, col: int) -> float:
        return compile_math(table.equation)(self._cell_raw(table, row, col))

    def read_table(self, table: TableDef) -> list[list[float]]:
        fn = compile_math(table.equation)
        result: list[list[float]] = []
        for r in range(table.rows):
            row = []
            for c in range(table.cols):
                row.append(fn(self._cell_raw(table, r, c)))
            result.append(row)
        return result

    def raw_table(self, table: TableDef) -> list[list[int]]:
        return [[self._cell_raw(table, r, c) for c in range(table.cols)]
                for r in range(table.rows)]

    def solve_cell_raw(self, table: TableDef, value: float) -> int:
        fn = compile_math(table.equation)
        return solve_raw(fn, value, table.element_bits, table.signed)

    def write_cell(self, table: TableDef, row: int, col: int, value: float) -> tuple[int, float]:
        """Tulis satu sel (nilai fisik) dan kembalikan (raw, nilai_fisik_aktual)."""
        raw = self.solve_cell_raw(table, value)
        return self.write_cell_raw(table, row, col, raw)

    def write_cell_raw(self, table: TableDef, row: int, col: int, raw: int) -> tuple[int, float]:
        offset = table.cell_offset(row, col)
        old = bytes(self.data[offset:offset + table.element_bytes])
        buf = bytearray(table.element_bytes)
        write_int(buf, 0, raw, table.element_bits, table.little_endian, table.signed)
        if bytes(buf) == old:
            return raw, compile_math(table.equation)(raw)
        self.apply_patch([(offset, bytes(buf))])
        return raw, compile_math(table.equation)(raw)

    def write_table(self, table: TableDef, matrix: list[list[float]]) -> int:
        """Tulis seluruh tabel sebagai satu langkah undo. Return jumlah byte berubah."""
        if len(matrix) != table.rows or any(len(r) != table.cols for r in matrix):
            raise ValueError(f"Ukuran matriks tidak cocok untuk {table.title} "
                             f"({table.rows}x{table.cols})")
        changes: list[tuple[int, bytes]] = []
        for r in range(table.rows):
            for c in range(table.cols):
                raw = self.solve_cell_raw(table, matrix[r][c])
                offset = table.cell_offset(r, c)
                buf = bytearray(table.element_bytes)
                write_int(buf, 0, raw, table.element_bits, table.little_endian, table.signed)
                if bytes(buf) != self.data[offset:offset + table.element_bytes]:
                    changes.append((offset, bytes(buf)))
        self.apply_patch(changes)
        return len(changes)

    def scale_table(self, table: TableDef, factor: float) -> int:
        matrix = [[v * factor for v in row] for row in self.read_table(table)]
        if table.min is not None or table.max is not None:
            matrix = [[max(table.min or -1e9, min(table.max or 1e9, v)) for v in row]
                      for row in matrix]
        return self.write_table(table, matrix)

    def smooth_table(self, table: TableDef, strength: float = 0.5) -> int:
        """Rata-rata 3x3 (bobot `strength`) untuk menghaluskan transisi peta."""
        src = self.read_table(table)
        out = [row[:] for row in src]
        for r in range(table.rows):
            for c in range(table.cols):
                vals = []
                for dr in (-1, 0, 1):
                    for dc in (-1, 0, 1):
                        rr, cc = r + dr, c + dc
                        if 0 <= rr < table.rows and 0 <= cc < table.cols:
                            vals.append(src[rr][cc])
                avg = sum(vals) / len(vals)
                out[r][c] = src[r][c] * (1 - strength) + avg * strength
        return self.write_table(table, out)

    def reset_table(self, table: TableDef) -> int:
        """Kembalikan byte tabel ke nilai BIN asli saat dokumen dibuka."""
        changes: list[tuple[int, bytes]] = []
        for r in range(table.rows):
            for c in range(table.cols):
                off = table.cell_offset(r, c)
                new = self.original[off:off + table.element_bytes]
                if self.data[off:off + table.element_bytes] != new:
                    changes.append((off, bytes(new)))
        self.apply_patch(changes)
        return len(changes)

    def reset_all(self) -> bool:
        if not self.dirty:
            return False
        self.apply_patch([(0, self.original)])
        return True

    # ------------------------------------------------------------------
    # Diff & ekspor
    # ------------------------------------------------------------------

    def changed_ranges(self) -> list[ChangeRange]:
        ranges: list[ChangeRange] = []
        cur_start: int | None = None
        count = 0
        for i, (a, b) in enumerate(zip(self.original, self.data)):
            if a != b:
                if cur_start is None:
                    cur_start = i
                    count = 1
                else:
                    count += 1
            elif cur_start is not None:
                ranges.append(ChangeRange(cur_start, i, count))
                cur_start = None
                count = 0
        if cur_start is not None:
            ranges.append(ChangeRange(cur_start, len(self.data), count))
        return ranges

    def changed_count(self) -> int:
        return sum(1 for a, b in zip(self.original, self.data) if a != b)

    def apply_checksum(self) -> ChecksumResult | None:
        if self.definition is None:
            return None
        return patch_checksum(self.data, self.definition.checksum)

    def export(self, path: str | Path, fix_checksum: bool = True) -> ChecksumResult | None:
        """Simpan BIN hasil edit; checksum diperbaiki otomatis secara default."""
        out = bytearray(self.data)
        result = None
        if fix_checksum and self.definition is not None:
            result = patch_checksum(out, self.definition.checksum)
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(out)
        return result

    def save_backup(self, path: str | Path) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(self.original)
        return path
