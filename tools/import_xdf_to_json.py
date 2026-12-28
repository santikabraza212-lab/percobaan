r"""Konversi XDF TunerPro (ter-decrypt) ke definisi JSON native HondaRemapStudio.

Contoh:
    py -3.12 tools\import_xdf_to_json.py "C:\...\30400-K81H-N52_decrypted.xdf" ^
        --name Honda_BeAT_110_K81H_N52 ^
        --ecu-id 30400-K81H-N52 --rom-size 262144 ^
        --checksum-algorithm shindengen32 --checksum-offset 0x1B8FC ^
        --force-le16 --out definitions\beat_30400_K81H_N52.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from honda_remap.definitions import load_xdf_definition


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("xdf")
    ap.add_argument("--name", required=True)
    ap.add_argument("--ecu-id", default="")
    ap.add_argument("--vehicle", default="")
    ap.add_argument("--rom-size", type=lambda s: int(s, 0), default=0)
    ap.add_argument("--checksum-algorithm", default="shindengen32")
    ap.add_argument("--checksum-offset", default="0x0")
    ap.add_argument("--checksum-size", type=int, default=4)
    ap.add_argument("--checksum-note", default="")
    ap.add_argument("--force-le16", action="store_true",
                    help="Paksa little-endian untuk elemen 16-bit (Shindengen V850)")
    ap.add_argument("--protocol-write-command", default="shindengen_v850")
    ap.add_argument("--notes", default="")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    d = load_xdf_definition(args.xdf)
    tables = []
    for t in d.tables:
        le = args.force_le16 and t.element_bits == 16
        tables.append({
            "name": t.name,
            "title": t.title,
            "category": t.category,
            "address": f"0x{t.address:X}",
            "rows": t.rows,
            "cols": t.cols,
            "element_bits": t.element_bits,
            "little_endian": le,
            "row_stride": t.row_stride,
            "col_stride": t.col_stride,
            "equation": t.equation,
            "min": t.min,
            "max": t.max,
            "units": t.units,
            "description": t.description,
            "x_axis": ({
                "name": t.x_axis.name, "address": f"0x{t.x_axis.address:X}"
                if t.x_axis.address is not None else None,
                "count": t.x_axis.count, "element_bits": t.x_axis.element_bits,
                "little_endian": args.force_le16 and t.x_axis.element_bits == 16,
                "equation": t.x_axis.equation, "units": t.x_axis.units,
                "values": t.x_axis.static_values or None,
            } if t.x_axis else None),
            "y_axis": ({
                "name": t.y_axis.name, "address": f"0x{t.y_axis.address:X}"
                if t.y_axis.address is not None else None,
                "count": t.y_axis.count, "element_bits": t.y_axis.element_bits,
                "little_endian": args.force_le16 and t.y_axis.element_bits == 16,
                "equation": t.y_axis.equation, "units": t.y_axis.units,
                "values": t.y_axis.static_values or None,
            } if t.y_axis else None),
        })

    out = {
        "format": "honda-remap-def/1",
        "name": args.name,
        "vehicle": args.vehicle,
        "ecu_id": args.ecu_id,
        "rom_size": args.rom_size,
        "notes": args.notes,
        "checksum": {
            "algorithm": args.checksum_algorithm,
            "offset": args.checksum_offset,
            "size": args.checksum_size,
            "start": "0x0",
            "end": f"0x{args.rom_size:X}" if args.rom_size else None,
            "note": args.checksum_note,
        },
        "protocol": {
            "baud": 10400,
            "init": "honda_kline",
            "read_block": 12,
            "write_block": 128,
            "flash_start": 0,
            "read_command": args.protocol_write_command,
            "write_command": args.protocol_write_command,
        },
        "tables": tables,
    }
    dest = Path(args.out)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Ditulis: {dest} ({len(tables)} tabel)")


if __name__ == "__main__":
    main()
