"""Transport FTDI D2XX (ftd2xx.dll) dengan bitbang wake ala HondaECU/eculib.

Banyak kabel K-Line HondaECU memetakan garis K-Line ke pin bitbang FT232R,
sehingga inisialisasi presisi (low 70 ms -> high 120/130 ms) harus dilakukan
melalui FT_SetBitMode, bukan send_break() COM port VCP.

Tidak memerlukan paket Python tambahan — memakai ctypes stdlib terhadap
ftd2xx.dll (FTDI CDM driver, sudah terpasang di sistem ini).

Referensi: eculib/base.py (KlineAdapter) & eculib/honda.py (HondaECU.init).
"""

from __future__ import annotations

import ctypes
import time

from .protocol import Transport

UL = ctypes.c_ulong
U8 = ctypes.c_ubyte
HANDLE = ctypes.c_void_p


class D2xxError(RuntimeError):
    pass


class D2xxTransport(Transport):
    name = "ftdi_d2xx"

    def __init__(self, index: int = 0, baud: int = 10400, timeout_ms: int = 300,
                 serial_number: str | None = None):
        self.index = index
        self.baud = baud
        self.timeout_ms = timeout_ms
        self.serial_number = serial_number
        self._dll = None
        self._handle = HANDLE()

    def _fn(self, name: str, argtypes: list) -> object:
        fn = getattr(self._dll, name)
        fn.argtypes = argtypes
        fn.restype = UL
        return fn

    def _check(self, status: int, op: str) -> None:
        if status != 0:
            raise D2xxError(f"{op} gagal (FT_STATUS={status})")

    def open(self) -> None:
        if self._dll is None:
            try:
                self._dll = ctypes.WinDLL("ftd2xx.dll")
            except OSError as exc:
                raise RuntimeError("ftd2xx.dll tidak ditemukan — pasang driver FTDI CDM "
                                   "(https://ftdichip.com/drivers/d2xx-drivers/)") from exc
        if self.serial_number:
            self._fn("FT_OpenEx", [ctypes.c_char_p, UL, ctypes.POINTER(HANDLE)])(
                self.serial_number.encode("ascii"), 1, ctypes.byref(self._handle))
            # Jangan langsung raise: FT_OpenEx by serial bisa gagal bila VCP memegang nama;
            # fallback ke FT_Open(index) bila status != 0.
            if not self._handle.value:
                self._check(self._fn("FT_Open", [UL, ctypes.POINTER(HANDLE)])(
                    self.index, ctypes.byref(self._handle)), "FT_Open")
        else:
            st = self._fn("FT_Open", [UL, ctypes.POINTER(HANDLE)])(
                self.index, ctypes.byref(self._handle))
            self._check(st, "FT_Open")

        self._check(self._fn("FT_ResetDevice", [HANDLE])(self._handle), "FT_ResetDevice")
        self._check(self._fn("FT_SetBaudRate", [HANDLE, UL])(self._handle, self.baud), "FT_SetBaudRate")
        # FT_STOP_BITS_1 = 0, FT_PARITY_NONE = 0 (8N1)
        self._check(self._fn("FT_SetDataCharacteristics", [HANDLE, U8, U8, U8])(
            self._handle, 8, 0, 0), "FT_SetDataCharacteristics")
        self._fn("FT_SetFlowControl", [HANDLE, U8, U8, U8])(self._handle, 0, 0, 0)
        self._fn("FT_SetLatencyTimer", [HANDLE, U8])(self._handle, 2)
        self._check(self._fn("FT_SetTimeouts", [HANDLE, UL, UL])(
            self._handle, self.timeout_ms, self.timeout_ms), "FT_SetTimeouts")
        self.flush()

    def close(self) -> None:
        if self._handle.value:
            self._fn("FT_Close", [HANDLE])(self._handle)
            self._handle = HANDLE()

    @property
    def is_open(self) -> bool:
        return bool(self._handle.value)

    def flush(self) -> None:
        if self._handle.value:
            self._fn("FT_Purge", [HANDLE, U8])(self._handle, 1 | 2)  # RX | TX

    def _bitbang(self, mask: int, direction: int) -> None:
        self._check(self._fn("FT_SetBitMode", [HANDLE, U8, U8])(
            self._handle, mask, direction), "FT_SetBitMode")

    def _write_raw(self, data: bytes) -> None:
        written = UL()
        buf = ctypes.create_string_buffer(data, len(data))
        self._check(self._fn("FT_Write", [HANDLE, ctypes.c_void_p, UL, ctypes.POINTER(UL)])(
            self._handle, buf, len(data), ctypes.byref(written)), "FT_Write")

    def _read_raw(self, size: int) -> bytes:
        got = UL()
        buf = ctypes.create_string_buffer(size)
        self._check(self._fn("FT_Read", [HANDLE, ctypes.c_void_p, UL, ctypes.POINTER(UL)])(
            self._handle, buf, size, ctypes.byref(got)), "FT_Read")
        return buf.raw[:got.value]

    def kline_level(self) -> bool | None:
        if not self._handle.value:
            return None
        self._bitbang(0x01, 0x00)          # bitbang input pada D0
        self._write_raw(b"\x00")
        time.sleep(0.002)
        byte = self._read_raw(1)
        self._bitbang(0x00, 0x00)          # kembali ke UART
        return bool(byte) and byte[0] == 0x00

    def init_pulse(self, init_mode: str = "honda_kline") -> None:
        if not self._handle.value or init_mode == "none":
            return
        self.flush()
        if init_mode == "zeros80":
            self.write(b"\x00" * 80)
            time.sleep(0.120)
            self.flush()
            return
        low_ms = 25 if init_mode == "fast25" else 70
        up_s = 0.025 if init_mode == "fast25" else 0.120
        # HondaECU.init(): bitbang output low -> high -> kembali ke UART
        self._bitbang(0x01, 0x01)
        self._write_raw(b"\x00")
        time.sleep(low_ms / 1000.0)
        self._write_raw(b"\x01")
        self._bitbang(0x00, 0x00)
        self.flush()
        time.sleep(up_s)

    def write(self, data: bytes) -> None:
        self._write_raw(bytes(data))

    def read(self, size: int, timeout: float = 0.5) -> bytes:
        if not self._handle.value:
            raise ConnectionError("FTDI D2XX belum dibuka")
        self._fn("FT_SetTimeouts", [HANDLE, UL, UL])(
            self._handle, max(10, int(timeout * 1000)), self.timeout_ms)
        return self._read_raw(size)
