r"""Probe READ-ONLY mengikuti urutan AutotronicCommunity/Honda_Keihin_KLine_Protocol.

Langkah 1 (wake):
  Tx low 70 ms -> Tx high 120 ms -> 10400 baud 8N1
  TX FE 04 72 8C -> RX 0E 04 72 7C
  TX 72 05 00 F0 99 -> RX 02 04 00 FA
Langkah 2 (dalam <= 2 detik sebelum ECU tidur lagi):
  TX 72 05 71 00 18 -> ECM ID
  TX 72 05 71 11 07 -> data table 11
  TX 72 05 74 01 14 -> DTC aktif

Tidak pernah mengirim perintah erase/write. Echo TX dibuang sebelum membaca RX.

Contoh:
    py -3.12 tools\autotronic_probe.py COM3 10400
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import serial

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from honda_remap.protocol import format_message, parse_response

TRACE: list[str] = []


def log(tag: str, data: bytes) -> None:
    h = " ".join(f"{b:02X}" for b in data)
    TRACE.append(f"{tag} {h}")
    print(f"  {tag:5s} {h}", flush=True)


def wake(ser: serial.Serial) -> None:
    ser.reset_input_buffer()
    ser.reset_output_buffer()
    ser.break_duration = 0.070
    ser.send_break()      # Tx low 70 ms
    time.sleep(0.120)     # Tx high 120 ms
    ser.reset_input_buffer()


def exchange(ser: serial.Serial, mtype: list[int], data: list[int],
             timeout: float = 0.30) -> bytes | None:
    frame = format_message(mtype, data)
    ser.reset_input_buffer()
    log("TX", frame)
    ser.write(frame)
    ser.flush()
    deadline = time.time() + timeout
    buf = bytearray()
    while time.time() < deadline:
        chunk = ser.read(64)
        if not chunk:
            continue
        buf.extend(chunk)
        if buf.startswith(frame) and len(buf) >= len(frame):
            log("ECHO", bytes(frame))
            del buf[:len(frame)]
        parsed = parse_response(bytes(buf), mtype)
        if parsed is not None:
            log("RX", bytes(buf))
            return bytes(buf)
        if len(buf) > 128:
            break
    if buf:
        log("RAW", bytes(buf))
    return None


def main() -> None:
    port = sys.argv[1] if len(sys.argv) > 1 else "COM3"
    baud = int(sys.argv[2]) if len(sys.argv) > 2 else 10400
    ok = False
    for attempt in range(1, 4):
        print(f"\n=== Percobaan {attempt}: wake (70ms low / 120ms high) ===", flush=True)
        with serial.Serial(port, baudrate=baud, bytesize=8, parity="N", stopbits=1,
                           timeout=0.05, write_timeout=1.0) as ser:
            wake(ser)
            t0 = time.time()
            ping = exchange(ser, [0xFE], [0x72])
            if ping is None:
                print("  tidak ada respons wake (0E 04 72 7C)", flush=True)
                continue
            init = exchange(ser, [0x72], [0x00, 0xF0])
            print(f"  init: {'OK' if init else 'gagal'}", flush=True)
            for label, table in (("ECM ID", 0x00), ("Table 11", 0x11), ("DTC aktif", 0x74)):
                if time.time() - t0 > 2.0:
                    print("  jendela 2 detik berakhir, ulangi wake", flush=True)
                    break
                arg = 0x01 if table == 0x74 else 0x18 if table == 0x00 else 0x07
                exchange(ser, [0x72], [table, arg])
            ok = True
            break
    out = ROOT / "backups" / "autotronic_probe_trace.txt"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(TRACE) + "\n", encoding="utf-8")
    print("\nHASIL: " + ("RESPON ECU TERDETEKSI" if ok else "TIDAK ADA RESPONS ECU"), flush=True)
    print(f"Trace: {out}", flush=True)


if __name__ == "__main__":
    main()
