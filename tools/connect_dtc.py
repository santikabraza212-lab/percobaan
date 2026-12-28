r"""Hubungkan K-Line Honda + baca DTC (READ-ONLY, tanpa flash/erase).

Mengikuti urutan AutotronicCommunity / HondaECU / AlexDev-TH:
  wake 70ms low -> 120ms high -> FE 04 72 8C -> 72 05 00 F0 99
  -> 72 05 71 00 18 (ECM ID) -> 72 05 74 pp (DTC aktif) -> 72 05 73 pp (DTC lalu)

Contoh:
    py -3.12 tools\connect_dtc.py            # auto-deteksi COM port
    py -3.12 tools\connect_dtc.py COM3 10400
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from honda_remap.protocol import HondaECU, ProtocolProfile, SerialTransport, decode_dtc_page

TRACE: list[str] = []


def trace(tag: str, data: bytes | str) -> None:
    h = data if isinstance(data, str) else " ".join(f"{b:02X}" for b in data)
    TRACE.append(f"{tag} {h}")
    print(f"  {tag:5s} {h}", flush=True)


def main() -> None:
    if len(sys.argv) > 1:
        port = sys.argv[1]
    else:
        try:
            from serial.tools import list_ports
            ports = list_ports.comports()
        except Exception as exc:
            print("pyserial belum terpasang:", exc)
            return
        if not ports:
            print("TIDAK ADA PORT SERIAL. Colok kabel USB-K-Line lalu jalankan ulang.")
            return
        port = ports[0].device
        print(f"Auto-detect port: {port} ({ports[0].description})")
    baud = int(sys.argv[2]) if len(sys.argv) > 2 else 10400

    profile = ProtocolProfile(baud=baud, init="honda_kline", read_block=12)
    transport = SerialTransport(port, baud, timeout=0.30, init_mode="honda_kline")
    ecu = HondaECU(transport, profile, trace=trace)
    print(f"\n=== Koneksi {port} @ {baud} baud (READ-ONLY) ===", flush=True)
    try:
        if not ecu.connect(retries=4):
            print("\nHASIL: TIDAK ADA RESPONS DARI ECU (wake/ping gagal).")
            print("Cek: kunci ON, pin K-Line/GND/+12V, catu 12V stabil, transceiver K-Line.")
            return
        print("  ✓ WAKE/PING BERHASIL (0E 04 72 7C)", flush=True)
        if not ecu.diag():
            print("\nHASIL: ping OK tetapi Start Communication gagal.")
            return
        print("  ✓ START COMMUNICATION BERHASIL (02 04 00 FA)", flush=True)

        t0 = time.time()
        ecm = ecu.send_command([0x72], [0x71, 0x00], retries=0)
        if ecm:
            print(f"  ECM ID (table 00): {ecm[2].hex(' ')}", flush=True)

        cur_all: list[str] = []
        for page in range(1, 0x0C):
            if time.time() - t0 > 1.9:
                break  # jendela 2 detik sebelum ECU tidur
            r = ecu.send_command([0x72], [0x74, page], retries=0)
            if not r:
                break
            count, codes = decode_dtc_page(r[2])
            cur_all.extend(codes)
            if count == 0:
                break
        print("\nDTC AKTIF (0x74):", "; ".join(cur_all) if cur_all else "TIDAK ADA", flush=True)

        past_all: list[str] = []
        for page in range(1, 0x0C):
            if time.time() - t0 > 1.9:
                ecu.dev.init_pulse("honda_kline")
                ecu.ping()
                ecu.diag()
                t0 = time.time()
            r = ecu.send_command([0x72], [0x73, page], retries=0)
            if not r:
                break
            count, codes = decode_dtc_page(r[2])
            past_all.extend(codes)
            if count == 0:
                break
        print("DTC LALU  (0x73):", "; ".join(past_all) if past_all else "TIDAK ADA", flush=True)
        print("\nHASIL: KONEKSI & PEMBACAAN DTC BERHASIL", flush=True)
    finally:
        ecu.close()
        out = ROOT / "backups" / "dtc_session_trace.txt"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("\n".join(TRACE) + "\n", encoding="utf-8")
        print(f"Trace: {out}", flush=True)


if __name__ == "__main__":
    main()
