r"""Probe READ-ONLY untuk ECU Honda lewat K-Line.

Tidak pernah mengirim perintah erase/write. Dipakai untuk memastikan
komunikasi, baud, dan mode init sebelum membuka GUI hardware.

Contoh:
    py -3.12 tools\probe_ecu.py COM3 10400
    HondaECU-1\.venv312\Scripts\python.exe tools\probe_ecu.py COM3 10400
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from honda_remap.protocol import HondaECU, SerialTransport


def probe(port: str, baud: int, init_mode: str) -> bool:
    print(f"\n=== Coba {port} @ {baud} baud, init={init_mode} ===", flush=True)
    lines: list[str] = []

    def trace(direction: str, hexstr: str) -> None:
        lines.append(f"{direction} {hexstr}")

    transport = SerialTransport(port, baud, timeout=0.25, init_mode=init_mode)
    ecu = HondaECU(transport, trace=trace)
    try:
        transport.open()
        transport.init_pulse(init_mode)
        time.sleep(0.05)
        ping = ecu.ping()
        print("  ping:", "RESPON ✓" if ping else "tidak ada respons", flush=True)
        if not ping:
            # coba sekali lagi dengan wake-up ulang
            transport.init_pulse(init_mode)
            ping = ecu.ping()
            print("  ping (retry):", "RESPON ✓" if ping else "tidak ada respons", flush=True)
        if not ping:
            return False
        print("  diag:", ecu.diag(), flush=True)
        print("  state:", ecu.detect_ecu_state().name, flush=True)
        print("  probe_tables:", ecu.probe_tables(), flush=True)
        try:
            print("  DTC:", ecu.get_faults(), flush=True)
            print("  read 8 byte @0x0000:", ecu.read_memory(0, 8).hex(" "), flush=True)
        except Exception as exc:
            print("  info tambahan gagal:", exc, flush=True)
        return True
    except Exception as exc:
        print(f"  ERROR: {type(exc).__name__}: {exc}", flush=True)
        return False
    finally:
        ecu.close()
        out = ROOT / "backups" / f"probe_{port}_{baud}_{init_mode}.txt"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"  trace: {out}", flush=True)


if __name__ == "__main__":
    port = sys.argv[1] if len(sys.argv) > 1 else "COM3"
    baud = int(sys.argv[2]) if len(sys.argv) > 2 else 10400
    inits = sys.argv[3:] or ["honda_kline", "fast_init", "none"]
    for mode in inits:
        if probe(port, baud, mode):
            print(f"\n✓ Komunikasi berhasil dengan init={mode}", flush=True)
            break
    else:
        print("\n✗ Tidak ada respons dari ECU pada mode init yang dicoba.", flush=True)
