r"""Entrypoint HondaRemapStudio.

Jalankan:
    py -3.12 run_gui.py
    py -3.12 run_gui.py --mode kline --port COM3 --baud 10400
    py -3.12 run_gui.py --definition definitions/beat_30400_K81H_N52.json --bin "D:\...\30400-K81H-N52.bin"
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from honda_remap.gui import App, main


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="HondaRemapStudio")
    parser.add_argument("--mode", choices=["sim", "kline", "ftdi"], help="Mode koneksi awal")
    parser.add_argument("--port", help="Port COM, mis. COM3")
    parser.add_argument("--baud", type=int, help="Baudrate K-Line, default 10400")
    parser.add_argument("--definition", help="File definisi .json/.xdf yang dibuka saat startup")
    parser.add_argument("--bin", help="File BIN yang dibuka saat startup")
    args = parser.parse_args()
    if any(vars(args).values()):
        App(mode=args.mode, port=args.port, baud=args.baud,
            definition=args.definition, bin_path=args.bin).mainloop()
    else:
        main()
