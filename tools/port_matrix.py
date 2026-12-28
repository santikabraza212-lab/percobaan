r"""Matrix READ-ONLY: kombinasi DTR/RTS x metode wake pada port K-Line.

Membantu saat aplikasi lain bisa terhubung tetapi port pyserial hanya menghasilkan
echo. Tidak mengirim perintah erase/write — hanya ping FE 04 72 8C.

    py -3.12 tools\port_matrix.py COM3 10400
"""

from __future__ import annotations

import sys
import time

import serial


def wake(ser: serial.Serial, mode: str) -> None:
    ser.reset_input_buffer()
    if mode == "break70":
        ser.break_duration = 0.070
        ser.send_break()
        time.sleep(0.120)
    elif mode == "break25":
        ser.break_duration = 0.025
        ser.send_break()
        time.sleep(0.025)
    elif mode == "zeros80":
        ser.write(b"\x00" * 80)
        ser.flush()
        time.sleep(0.120)
    elif mode == "low200":
        ser.break_duration = 0.200
        ser.send_break()
        time.sleep(0.130)
    elif mode == "fast25":
        ser.break_duration = 0.025
        ser.send_break()
        time.sleep(0.025)
        ser.write(b"\xff")
        ser.flush()
        time.sleep(0.050)
    # "none": tidak ada pulse
    ser.reset_input_buffer()


def listen(ser: serial.Serial, frame: bytes, wait: float = 0.9) -> bytes:
    ser.write(frame)
    ser.flush()
    out = bytearray()
    t0 = time.time()
    last = t0
    while time.time() - t0 < wait:
        chunk = ser.read(64)
        if chunk:
            out.extend(chunk)
            last = time.time()
        elif time.time() - last > 0.18 and out:
            break
    raw = bytes(out)
    if raw.startswith(frame):
        return raw[len(frame):]
    return raw


def main() -> None:
    port = sys.argv[1] if len(sys.argv) > 1 else "COM3"
    baud = int(sys.argv[2]) if len(sys.argv) > 2 else 10400
    frame = bytes.fromhex("FE 04 72 8C")
    found = False
    for dtr, rts in ((False, False), (True, True), (True, False), (False, True)):
        for mode in ("break70", "zeros80", "fast25", "break25", "low200", "none"):
            try:
                with serial.Serial(port, baudrate=baud, bytesize=8, parity="N",
                                   stopbits=1, timeout=0.03, write_timeout=1.0) as ser:
                    ser.dtr = dtr
                    ser.rts = rts
                    time.sleep(0.30)  # idle high
                    wake(ser, mode)
                    resp = listen(ser, frame)
                    tag = "RESPON!" if resp else "echo saja"
                    print(f"DTR={int(dtr)} RTS={int(rts)} wake={mode:8s} -> {tag:10s} {resp.hex(' ')}",
                          flush=True)
                    if resp:
                        found = True
            except Exception as exc:
                print(f"DTR={int(dtr)} RTS={int(rts)} wake={mode:8s} -> ERR {exc}", flush=True)
    print("\nHASIL:", "ADA RESPON ECU" if found else "TIDAK ADA RESPON (semua kombinasi)")


if __name__ == "__main__":
    main()
