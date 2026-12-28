r"""Probe READ-ONLY KWP2000 / Honda HDS pada K-Line (COM3).

Mencoba urutan wake-up & handshake yang dipakai ECU Honda matic PGM-FI:
  - Fast Init (ISO 14230-4: low 25ms + high 25ms) + StartCommunication
  - Honda HDS ping (FE 04 72 8C)
  - Slow Init 5-baud (0x33) + StartCommunication
Tidak pernah mengirim perintah tulis/erase memori.

Contoh:
    py -3.12 tools\kwp_probe.py COM3 10400
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import serial

ROOT = Path(__file__).resolve().parent.parent
TRACE: list[str] = []


def log(tag: str, data: bytes) -> None:
    h = " ".join(f"{b:02X}" for b in data)
    TRACE.append(f"{tag} {h}")
    print(f"  {tag:5s} {h}", flush=True)


def read_available(ser: serial.Serial, wait: float = 0.45) -> bytes:
    """Kumpulkan semua byte yang masuk hingga `wait` detik tanpa aktivitas."""
    out = bytearray()
    t0 = time.time()
    while time.time() - t0 < wait:
        chunk = ser.read(64)
        if chunk:
            out.extend(chunk)
            t0 = time.time()
    return bytes(out)


def send_and_listen(ser: serial.Serial, frame: bytes, expect_echo: bool = True) -> bytes:
    ser.reset_input_buffer()
    log("TX", frame)
    ser.write(frame)
    ser.flush()
    # K-Line transceiver biasanya meng-echo TX; tunggu sebentar lalu baca respons
    time.sleep(0.02)
    data = read_available(ser, wait=0.35)
    if not data:
        return b""
    if expect_echo and data.startswith(frame):
        log("ECHO", data[:len(frame)])
        data = data[len(frame):]
    if data:
        log("RX", data)
    return data


def fast_init(ser: serial.Serial) -> None:
    ser.reset_input_buffer()
    ser.reset_output_buffer()
    ser.write(b"\xff")
    ser.flush()
    time.sleep(0.350)         # Tidle >= 300 ms (garis high)
    ser.break_duration = 0.025
    ser.send_break()          # t_down = 25 ms (TX low)
    time.sleep(0.025)         # t_up = 25 ms (TX high)
    time.sleep(0.050)         # tunggu ECU siap menerima StartCommunication


def slow_init_5baud(ser: serial.Serial) -> None:
    """Approximasi 5-baud init (0x33): start bit 0 + data LSB-first + stop 1."""
    ser.reset_input_buffer()
    ser.reset_output_buffer()
    ser.break_duration = 0.200
    ser.send_break()                       # start bit = 0 (200 ms)
    for bit in [1, 1, 0, 0, 1, 1, 0]:      # 0x33 LSB-first
        if bit:
            ser.write(b"\xff")
            ser.flush()
        else:
            ser.break_duration = 0.200
            ser.send_break()
        time.sleep(0.200)
    ser.write(b"\xff")
    ser.flush()
    time.sleep(0.200)


def try_session(port: str, baud: int, init_name: str, start_frames: list[bytes]) -> bool:
    print(f"\n=== {init_name} @ {baud} baud ===", flush=True)
    with serial.Serial(port, baudrate=baud, bytesize=8, parity="N", stopbits=1,
                       timeout=0.05, write_timeout=1.0) as ser:
        if init_name == "fast_init":
            fast_init(ser)
        elif init_name == "slow_init":
            slow_init_5baud(ser)
        else:
            ser.reset_input_buffer()
        got = False
        for frame in start_frames:
            resp = send_and_listen(ser, frame)
            if resp and not resp.startswith(frame):
                got = True
                print("  >>> ADA RESPONS ECU!", flush=True)
                break
        if not got:
            # Coba banner KWP2000 tambahan setelah handshake
            print("  (tidak ada respons start communication)", flush=True)
        return got


def main() -> None:
    port = sys.argv[1] if len(sys.argv) > 1 else "COM3"
    baud = int(sys.argv[2]) if len(sys.argv) > 2 else 10400
    # Honda Shindengen V850 (BeAT K81H) & KWP2000 StartCommunication
    starts = [
        bytes([0x72, 0x05, 0x00, 0xF0, 0x99]),  # Honda start comm (SmartFI/HDiag)
        bytes([0x72, 0x05, 0x71, 0x00, 0x18]),  # Honda PGM-FI session start
        bytes([0x02, 0x10, 0x81, 0x6D]),        # KWP2000 StartDiagnosticSession
        bytes([0x81, 0x11, 0xF1, 0x81, 0x04]),
        bytes([0xFE, 0x04, 0x72, 0x8C]),        # Honda HDS ping lama
    ]
    found = False
    for init in ("fast_init", "slow_init", "none"):
        if try_session(port, baud, init, starts):
            found = True
            break
    out = ROOT / "backups" / "kwp_probe_trace.txt"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(TRACE) + "\n", encoding="utf-8")
    print(f"\nTrace lengkap: {out}", flush=True)
    print("HASIL: " + ("RESPON ECU TERDETEKSI" if found else "TIDAK ADA RESPONS ECU"), flush=True)


if __name__ == "__main__":
    main()
