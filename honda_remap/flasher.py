"""Sesi baca/flash ECU dengan pengaman berlapis (anti-brick)."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from .checksum import patch_checksum, verify_checksum
from .definitions import Definition, safe_filename
from .protocol import ECUSTATE, HondaECU, ProgressCb
from .rom import RomDocument

logger = logging.getLogger("honda_remap.flasher")

CONFIRM_WORD = "FLASH"
MIN_BATTERY_V = 12.5


class FlashError(RuntimeError):
    pass


@dataclass
class PreflightResult:
    ok: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def __str__(self) -> str:
        lines = ["PRE-FLIGHT CHECKLIST " + ("LULUS" if self.ok else "GAGAL")]
        lines += [f"  [X] {e}" for e in self.errors]
        lines += [f"  [!] {w}" for w in self.warnings]
        if self.ok and not self.warnings:
            lines.append("  Semua pemeriksaan wajib terpenuhi.")
        return "\n".join(lines)


class FlashSession:
    def __init__(self, ecu: HondaECU, rom: RomDocument, definition: Definition,
                 backup_dir: str | Path | None = None):
        self.ecu = ecu
        self.rom = rom
        self.definition = definition
        self.backup_dir = Path(backup_dir) if backup_dir else Path("backups")
        self.log: list[str] = []
        self.last_backup: Path | None = None
        self.dry_run = False

    def _log(self, msg: str, level: int = logging.INFO) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        line = f"[{stamp}] {msg}"
        self.log.append(line)
        logger.log(level, msg)

    def make_backup(self) -> Path:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        name = f"{safe_filename(self.definition.name)}_{stamp}_stock.bin"
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        path = self.backup_dir / name
        self.rom.save_backup(path)
        self.last_backup = path
        self._log(f"Backup ROM asli disimpan: {path} ({len(self.rom.original)} byte)")
        return path

    def preflight(self, battery_voltage: float, confirm_word: str,
                  require_backup: bool = True, mock: bool = False) -> PreflightResult:
        errors: list[str] = []
        warnings: list[str] = []

        if self.definition.rom_size and len(self.rom.data) != self.definition.rom_size:
            errors.append(f"Ukuran BIN {len(self.rom.data)} byte tidak cocok dengan "
                          f"definisi {self.definition.rom_size} byte")
        if not mock and battery_voltage < MIN_BATTERY_V:
            errors.append(f"Tegangan baterai {battery_voltage:.1f}V < {MIN_BATTERY_V}V — "
                          "cas/ganjal aki dulu sebelum flash")
        if confirm_word.strip().upper() != CONFIRM_WORD:
            errors.append(f"Konfirmasi harus diketik persis: {CONFIRM_WORD}")

        # Uji checksum pada salinan (tidak mengubah dokumen working)
        candidate = bytearray(self.rom.data)
        cs = patch_checksum(candidate, self.definition.checksum)
        if not cs.valid:
            errors.append(f"Checksum tidak dapat diperbaiki: {cs.message}")
        elif cs.stored != verify_checksum(self.rom.data, self.definition.checksum).stored:
            warnings.append("Checksum akan diperbarui otomatis sebelum flash")

        if require_backup:
            if self.last_backup is None or not self.last_backup.is_file():
                errors.append("Backup BIN asli belum dibuat")
            elif self.last_backup.read_bytes() != self.rom.original:
                errors.append("Isi file backup tidak sama dengan BIN asli")

        if self.rom.definition is None:
            warnings.append("Dokumen ROM tidak terikat definisi")
        if self.definition.checksum.note:
            warnings.append(self.definition.checksum.note)

        result = PreflightResult(not errors, errors, warnings)
        self._log(str(result), logging.ERROR if errors else logging.INFO)
        return result

    def export_flash_file(self, path: str | Path) -> Path:
        """Simpan BIN siap flash (dengan checksum benar) + backup asli."""
        path = Path(path)
        cs = self.rom.export(path, fix_checksum=True)
        self._log(f"File siap flash: {path} ({path.stat().st_size} byte), {cs}")
        return path

    def read_from_ecu(self, path: str | Path, size: int, start: int = 0,
                      progress: ProgressCb = None) -> Path:
        """Baca isi flash ECU ke file .bin lalu validasi checksumnya."""
        self._log(f"Membaca flash ECU 0x{start:04X}..0x{start + size:04X} ({size} byte)...")
        if self.ecu.detect_ecu_state() == ECUSTATE.OFF:
            raise FlashError("K-Line tidak terdeteksi / ECU mati")
        data = self.ecu.read_memory(start, size, progress=progress,
                                    block_size=self.definition.protocol.read_block)
        out = Path(path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data)
        cs = verify_checksum(data, self.definition.checksum)
        self._log(f"Pembacaan selesai: {out} — {cs}",
                  logging.WARNING if not cs.valid else logging.INFO)
        return out

    def flash_to_ecu(self, progress: ProgressCb = None,
                     verify_readback: bool = True) -> None:
        """Eksekusi flash penuh: init write → erase → tulis blok → post-write → verifikasi."""
        target = bytearray(self.rom.data)
        cs = patch_checksum(target, self.definition.checksum)
        if not cs.valid:
            raise FlashError(f"Checksum target tidak valid: {cs.message}")
        self._log(f"Target flash: {len(target)} byte, checksum {cs}")

        if self.dry_run:
            self._log("MODE SIMULASI (dry-run): tidak ada perintah tulis ke ECU")
            for pct, label in ((10, "init write"), (25, "erase"), (30, "erase wait"),
                               (90, "write blocks"), (100, "post-write + verifikasi")):
                if progress:
                    progress(pct, f"[DRY-RUN] {label}")
            return

        if self.ecu.detect_ecu_state() == ECUSTATE.OFF:
            raise FlashError("K-Line tidak terdeteksi / ECU mati")

        self._log("Masuk mode tulis (0x7D)...")
        self.ecu.do_init_write()
        if progress:
            progress(5, "Mode tulis aktif")

        self._log("Menghapus flash (erase)...")
        self.ecu.do_erase()
        if not self.ecu.do_erase_wait():
            raise FlashError("Erase flash gagal / timeout")
        if progress:
            progress(10, "Erase selesai")

        self._log("Menulis blok flash...")
        self.ecu.write_memory(
            bytes(target),
            offset=self.definition.protocol.flash_start,
            progress=lambda p, label: progress(10 + p * 0.8, label) if progress else None,
            block_size=self.definition.protocol.write_block,
        )
        self._log("Post-write (0x7E)...")
        if not self.ecu.do_post_write():
            raise FlashError("Post-write verification ditolak ECU")

        if verify_readback:
            start = self.definition.protocol.flash_start
            self._log("Verifikasi readback dari ECU...")
            readback = self.ecu.read_memory(
                start, len(target),
                progress=lambda p, label: progress(90 + p * 0.1, "Verifikasi: " + label) if progress else None,
                block_size=self.definition.protocol.read_block,
            )
            diffs = sum(1 for a, b in zip(readback, target) if a != b)
            if diffs:
                raise FlashError(f"VERIFIKASI GAGAL: {diffs} byte berbeda setelah flash! "
                                 "Jangan menyalakan mesin; lakukan recovery dengan backup.")
            self._log("Readback cocok 100% — flash berhasil", logging.INFO)
        if progress:
            progress(100, "Selesai")

    def save_log(self, path: str | Path) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(self.log) + "\n", encoding="utf-8")
        return path
