"""Komunikasi K-Line Honda PGM-FI (adaptasi eculib / HondaECU-1).

Bingkai, checksum bingkai, urutan inisialisasi, erase, dan penulisan blok
diditurunkan dariimplementasi `eculib.honda` dan `HondaECU-1/src/threads/kline.py`.
Protokol ini paling teruji pada ECU Keihin M16C; generasi lain (H8S, PPC,
M32R) dapat memerlukan profil perintah yang berbeda — karena itu perintah
dan ukuran blok bisa dikonfigurasi lewat file definisi.

PERINGATAN: menulis flash ECU berisiko merusak ECU. Selalu uji dulu dengan
mode SIMULASI dan bench harness dengan catu daya stabil sebelum ke kendaraan.
"""

from __future__ import annotations

import logging
import struct
import threading
import time
from abc import ABC, abstractmethod
from enum import Enum
from typing import Callable

from .definitions import ProtocolProfile
from .dtc import DTC, describe

logger = logging.getLogger("honda_remap.protocol")

ProgressCb = Callable[[float, str], None] | None


# ---------------------------------------------------------------------------
# Codec bingkai Honda (eculib/honda.py)
# ---------------------------------------------------------------------------


def checksum8bit_honda(data: bytes | bytearray | list[int]) -> int:
    return ((sum(data) ^ 0xFF) + 1) & 0xFF


def checksum8bit(data: bytes | bytearray | list[int]) -> int:
    return 0xFF - ((sum(data) - 1) >> 8)


def format_message(mtype: list[int], data: list[int] | bytes = ()) -> bytes:
    """Bentuk bingkai: mtype + [panjang_total] + data + [checksum]."""
    m = list(mtype)
    d = list(data)
    total = 2 + len(m) + len(d)
    msg = m + [total] + d
    msg.append(checksum8bit_honda(msg))
    assert msg[len(m)] == len(msg), "Panjang bingkai tidak konsisten"
    return bytes(msg)


def parse_response(buf: bytes | bytearray, mtype: list[int]) -> tuple[list[int], int, bytes] | None:
    """Validasi & dekode respons. Return (mtype_respons, panjang, data) atau None."""
    if len(buf) < len(mtype) + 2:
        return None
    if checksum8bit_honda(buf[:-1]) != buf[-1]:
        return None
    ml = len(mtype)
    rmtype = list(buf[:ml])
    rml = buf[ml]
    if rml != len(buf):
        return None
    if ml == 3:
        expected = [b | 0x10 for b in mtype[:2]] + [mtype[2]]
        valid = rmtype == expected
    elif ml == 2:
        valid = rmtype == mtype
    elif ml == 1:
        valid = rmtype == [mtype[0] & 0x0F]
    else:
        valid = False
    if not valid:
        return None
    rdl = rml - 2 - ml
    if rdl < 0:
        return None
    return rmtype, rml, bytes(buf[ml + 1:-1])


def format_read(location: int) -> list[int]:
    """Konversi alamat 24-bit ke urutan byte perintah baca Honda (bank, low, high)."""
    tmp = list(struct.pack(">I", location & 0xFFFFFF))
    return [tmp[1], tmp[3], tmp[2]]


def parse_read_address(data: list[int] | bytes) -> int:
    """Kebalikan dari format_read."""
    return (data[0] << 16) | (data[2] << 8) | data[1]


class ECUSTATE(Enum):
    UNDEFINED = -1
    OFF = 0
    READ = 1
    READING = 2
    OK = 3
    RECOVER_OLD = 4
    RECOVER_NEW = 5
    WRITE = 6
    WRITING = 7
    ERASING = 8
    INIT_WRITE = 9
    INIT_RECOVER = 10
    ERROR = 11
    UNKNOWN = 12


# ---------------------------------------------------------------------------
# Transport
# ---------------------------------------------------------------------------


class Transport(ABC):
    name = "abstract"

    @abstractmethod
    def open(self) -> None: ...

    @abstractmethod
    def close(self) -> None: ...

    @abstractmethod
    def write(self, data: bytes) -> None: ...

    @abstractmethod
    def read(self, size: int, timeout: float = 0.5) -> bytes: ...

    @abstractmethod
    def flush(self) -> None: ...

    def init_pulse(self, init_mode: str = "honda_kline") -> None:
        """Wake-up K-Line. Implementasi default: no-op (adapter menangani sendiri)."""

    def kline_level(self) -> bool | None:
        return None

    @property
    def is_open(self) -> bool:
        return False


class SerialTransport(Transport):
    """Transport pyserial untuk USB-K-Line / FTDI / CH340 pada COM port."""

    name = "serial"

    def __init__(self, port: str, baud: int = 10400, timeout: float = 0.35,
                 init_mode: str = "honda_kline"):
        self.port_name = port
        self.baud = baud
        self.read_timeout = timeout
        self.init_mode = init_mode
        self._ser = None

    def open(self) -> None:
        try:
            import serial
        except ImportError as exc:
            raise RuntimeError(
                "pyserial belum terpasang. Jalankan: pip install pyserial "
                "(atau pakai mode SIMULASI dulu)."
            ) from exc
        self._ser = serial.Serial(
            port=self.port_name,
            baudrate=self.baud,
            bytesize=serial.EIGHTBITS,
            parity=serial.PARITY_NONE,
            stopbits=serial.STOPBITS_ONE,
            timeout=self.read_timeout,
            write_timeout=1.0,
            inter_byte_timeout=None,
        )
        self.flush()

    def close(self) -> None:
        if self._ser is not None:
            try:
                self._ser.close()
            finally:
                self._ser = None

    @property
    def is_open(self) -> bool:
        return bool(self._ser and self._ser.is_open)

    def flush(self) -> None:
        if self._ser:
            self._ser.reset_input_buffer()
            self._ser.reset_output_buffer()

    def write(self, data: bytes) -> None:
        if not self._ser:
            raise ConnectionError("Port serial belum dibuka")
        self._ser.write(data)
        self._ser.flush()

    def read(self, size: int, timeout: float = 0.5) -> bytes:
        if not self._ser:
            raise ConnectionError("Port serial belum dibuka")
        old = self._ser.timeout
        self._ser.timeout = timeout
        try:
            return bytes(self._ser.read(size))
        finally:
            self._ser.timeout = old

    def init_pulse(self, init_mode: str = "honda_kline") -> None:
        """K-Line wake-up via BREAK (TX low) atau Fast Init ISO 14230."""
        if not self._ser:
            return
        mode = init_mode or self.init_mode
        if mode == "none":
            return
        self.flush()
        if mode == "fast_init":
            # ISO 14230-4 Fast Init: t_down 25 ms, t_up 25 ms, lalu request
            self._ser.break_duration = 0.025
            self._ser.send_break()
            time.sleep(0.025)
        elif mode == "zeros80":
            # Alternatif HondaECU/J2534: 80 byte 0x00 @10400 ≈ K low 77 ms
            self._ser.write(b"\x00" * 80)
            self._ser.flush()
            time.sleep(0.120)
        else:
            # Honda PGM-FI: tahan K-Line low ~70 ms (Autotronic/eculib init)
            self._ser.break_duration = 0.070
            self._ser.send_break()
            time.sleep(0.120)
        self.flush()


class FtdiTransport(Transport):
    """Transport FTDI bitbang (pylibftdi) sesuai eculib/base.py.

    Memberikan kontrol presisi pin K-Line untuk inisialisasi Honda asli.
    Membutuhkan driver libusbK (Zadig) seperti dijelaskan HondaECU-1/README.md.
    """

    name = "ftdi"

    def __init__(self, device_id: str = "", baud: int = 10400):
        self.device_id = device_id
        self.baud = baud
        self._dev = None

    def open(self) -> None:
        try:
            from pylibftdi import Device
        except ImportError as exc:
            raise RuntimeError("pylibftdi belum terpasang (pip install pylibftdi).") from exc
        self._dev = Device(self.device_id)
        self._dev.baudrate = self.baud
        self._dev.ftdi_fn.ftdi_usb_reset()
        self._dev.ftdi_fn.ftdi_set_line_property(8, 1, 0)
        self._dev.ftdi_fn.ftdi_usb_purge_buffers()

    def close(self) -> None:
        if self._dev:
            self._dev.close()
            self._dev = None

    @property
    def is_open(self) -> bool:
        return self._dev is not None

    def flush(self) -> None:
        if self._dev:
            self._dev.flush()

    def write(self, data: bytes) -> None:
        if not self._dev:
            raise ConnectionError("FTDI belum dibuka")
        self._dev._write(data)

    def read(self, size: int, timeout: float = 0.5) -> bytes:
        if not self._dev:
            raise ConnectionError("FTDI belum dibuka")
        self._dev.timeout = timeout
        return bytes(self._dev._read(size))

    def kline_level(self) -> bool | None:
        if not self._dev:
            return None
        self._dev.ftdi_fn.ftdi_set_bitmode(1, 0x00)
        self._dev._write(b"\x00")
        time.sleep(0.002)
        ret = self._dev._read(1) == b"\x00"
        self._dev.ftdi_fn.ftdi_set_bitmode(0, 0x00)
        return ret

    def init_pulse(self, init_mode: str = "honda_kline") -> None:
        if not self._dev:
            return
        if init_mode == "none":
            return
        self._dev.ftdi_fn.ftdi_set_bitmode(1, 0x01)
        self._dev._write(b"\x00")
        time.sleep(0.070)
        self._dev._write(b"\x01")
        self._dev.ftdi_fn.ftdi_set_bitmode(0, 0x00)
        self.flush()
        time.sleep(0.130)


class MockEcuTransport(Transport):
    """ECU simulasi berbasis ROM image — untuk latihan & pengujian tanpa hardware."""

    name = "simulasi"

    def __init__(self, rom: bytes | bytearray | None = None, size: int = 65536):
        self.rom = bytearray(rom) if rom is not None else bytearray(size)
        self._rx = bytearray()
        self._open = False
        self.lock = threading.Lock()
        self.reset_count = 0
        self.written_blocks = 0

    def open(self) -> None:
        self._open = True
        self._rx.clear()

    def close(self) -> None:
        self._open = False

    @property
    def is_open(self) -> bool:
        return self._open

    def flush(self) -> None:
        self._rx.clear()

    def kline_level(self) -> bool:
        return self._open

    def write(self, data: bytes) -> None:
        if not self._open:
            raise ConnectionError("ECU simulasi belum aktif")
        with self.lock:
            self._rx.extend(data)
            self._rx = bytearray(self._consume())

    def _consume(self) -> bytes:
        """Proses satu atau lebih bingkai permintaan, kembalikan sisa byte tak terbaca."""
        out = bytearray()
        buf = self._rx
        while buf:
            # Tentukan panjang mtype: 0x82 0x82 0x00 / 0x72 / 0x7e / 0xfe ...
            ml = 3 if len(buf) >= 3 and buf[0] == 0x82 and buf[1] == 0x82 else 1
            if len(buf) < ml + 2:
                break
            total = buf[ml]
            if total < ml + 2 or total > 512:
                # byte sampah, buang 1
                del buf[0]
                continue
            if len(buf) < total:
                break
            frame = bytes(buf[:total])
            del buf[:total]
            if checksum8bit_honda(frame[:-1]) != frame[-1]:
                continue
            mtype = list(frame[:ml])
            data = list(frame[ml + 1:-1])
            resp = self._handle(mtype, data)
            if resp is not None:
                out.extend(resp)
        return bytes(out)

    def _reply(self, mtype: list[int], data: list[int] = ()) -> bytes:
        if len(mtype) == 3:
            rtype = [mtype[0] | 0x10, mtype[1] | 0x10, mtype[2]]
        elif len(mtype) == 2:
            rtype = [b | 0x10 for b in mtype]
        else:
            rtype = [mtype[0] & 0x0F]
        return format_message(rtype, data)

    def _handle(self, mtype: list[int], data: list[int]) -> bytes | None:
        # Ping
        if mtype == [0xFE]:
            # Capture nyata (AutotronicCommunity K25-901): 0E 04 72 7C
            return self._reply([0xFE], [0x72])
        if mtype == [0x72]:
            sub = data[0] if data else 0
            if sub == 0x00:  # start communication: 02 04 00 FA
                return self._reply([0x72], [0x00])
            if sub == 0x71:  # state / table probe
                idx = data[1] if len(data) > 1 else 0
                return self._reply([0x72], [0x71, idx, 0x00, 0x01, 0x02, 0x03])
            if sub in (0x73, 0x74):  # DTC
                return self._reply([0x72], [sub, 0x00, 0x00, 0, 0, 0, 0])
            return self._reply([0x72], [sub, 0x00])
        if mtype == [0x7D] or mtype == [0x7B]:  # init write / recover
            return self._reply(mtype, data[:2])
        if mtype == [0x7E]:
            sub = data[1] if len(data) > 1 else 0
            if sub == 0x06:  # tulis blok flash
                start_word = (data[2] << 8) | data[3]
                block = data[4:-4]  # buang 2 byte start + 2 byte end + 2 byte checksum
                offset = start_word * 16
                if offset + len(block) <= len(self.rom):
                    self.rom[offset:offset + len(block)] = block
                    self.written_blocks += 1
                # ECU menggema alamat akhir yang diminta pada blok
                end_word = (data[-4] << 8) | data[-3]
                return self._reply([0x7E], [0x01, 0x07, (end_word >> 8) & 0xFF, end_word & 0xFF])
            if sub == 0x05:  # erase status: data[1] == 0 => selesai
                return self._reply([0x7E], [0x01, 0x00])
            if sub == 0x0D:  # post-write status: data[1] == 0x0F => OK
                return self._reply([0x7E], [0x01, 0x0F])
            return self._reply([0x7E], data[:2])
        if mtype == [0x82, 0x82, 0x00]:
            if len(data) < 4:
                return None
            addr = parse_read_address(data[:3])
            size = data[3]
            chunk = bytes(self.rom[addr:addr + size])
            return self._reply(mtype, [0x00] + list(chunk))
        return None

    def read(self, size: int, timeout: float = 0.5) -> bytes:
        with self.lock:
            out = bytes(self._rx[:size])
            del self._rx[:size]
            return out


# ---------------------------------------------------------------------------
# Lapisan perintah Honda PGM-FI
# ---------------------------------------------------------------------------


def decode_dtc_page(rdata: bytes) -> tuple[int, list[str]]:
    """Decode `rdata` respons tabel 0x73/0x74 (format eculib & capture K25-901).

    Contoh capture: `02 0C 74 01 00 07 02 0C 01 00 00 67`
    setelah parse_response -> rdata = `74 01 [count] [hi lo] ...`
    """
    if len(rdata) < 5:
        return 0, []
    count = min(rdata[2], 3)
    codes: list[str] = []
    for i in range(count):
        j = 3 + i * 2
        if j + 1 < len(rdata) and rdata[j] != 0:
            codes.append(describe(f"{rdata[j]:02d}-{rdata[j+1]:02d}"))
    return count, codes


class HondaECU:
    def __init__(self, transport: Transport, profile: ProtocolProfile | None = None,
                 trace: Callable[[str, str], None] | None = None):
        self.dev = transport
        self.profile = profile or ProtocolProfile()
        self.trace = trace or (lambda direction, hexstr: logger.debug("%s %s", direction, hexstr))
        self.state = ECUSTATE.UNKNOWN
        self.trace_file = None

    def enable_trace(self, path: str) -> None:
        self.trace_file = open(path, "a", encoding="utf-8")

    def _log(self, direction: str, frame: bytes) -> None:
        hexstr = " ".join(f"{b:02X}" for b in frame)
        self.trace(direction, hexstr)
        if self.trace_file:
            self.trace_file.write(f"{direction} {hexstr}\n")
            self.trace_file.flush()

    def connect(self, retries: int = 3) -> bool:
        """Wake K-Line + ping, dengan retry bergantian (70ms break / 80 byte 0x00)."""
        self.dev.open()
        modes = [self.profile.init, "zeros80"] if self.profile.init == "honda_kline" else [self.profile.init]
        for i in range(max(1, retries)):
            mode = modes[i % len(modes)]
            self.dev.init_pulse(mode)
            if self.ping():
                return True
        return False

    def close(self) -> None:
        self.dev.close()
        if self.trace_file:
            self.trace_file.close()
            self.trace_file = None

    def send_command(self, mtype: list[int], data: list[int] | bytes = (),
                     retries: int = 1, delay: float = 0.0) -> tuple[list[int], int, bytes] | None:
        frame = format_message(mtype, data)
        ml = len(mtype)
        for attempt in range(retries + 1):
            self.dev.flush()
            self._log("TX", frame)
            self.dev.write(frame)

            # Transceiver K-Line half-duplex sering meng-echo balik bingkai TX
            # pada RX. Baca dulu sejumlah byte frame; bila persis sama, buang echo.
            first = self.dev.read(len(frame), timeout=0.12)
            if first == frame:
                self._log("ECHO", first)
                head = self.dev.read(ml + 1, timeout=0.5)
            else:
                head = first

            if len(head) < ml + 1:
                continue
            total = head[ml]
            if total < ml + 2 or total > 512:
                continue
            rest = self.dev.read(total - len(head), timeout=0.5)
            resp = head + rest
            self._log("RX", resp)
            parsed = parse_response(resp, mtype)
            if parsed is not None:
                if delay > 0:
                    time.sleep(delay)
                return parsed
        return None

    def ping(self) -> bool:
        return self.send_command([0xFE], [0x72], retries=0) is not None

    def diag(self) -> bool:
        return self.send_command([0x72], [0x00, 0xF0]) is not None

    def detect_ecu_state(self) -> ECUSTATE:
        level = self.dev.kline_level()
        if level is False:
            self.state = ECUSTATE.OFF
            return self.state
        t0 = self.send_command([0x72], [0x71, 0x00], retries=0)
        if t0 is None:
            self.dev.init_pulse(self.profile.init)
            self.ping()
            t0 = self.send_command([0x72], [0x71, 0x00], retries=0)
        if t0 is not None:
            self.state = ECUSTATE.OK
            return self.state
        if self.send_command([0x7D], [0x01, 0x01, 0x00], retries=0):
            self.state = ECUSTATE.RECOVER_OLD
            return self.state
        if self.send_command([0x7B], [0x00, 0x01, 0x01], retries=0):
            self.state = ECUSTATE.RECOVER_NEW
            return self.state
        ws = self.send_command([0x7E], [0x01, 0x01, 0x00], retries=0)
        if ws is not None:
            self.state = ECUSTATE.ERROR if ws[2][1] == 0xF0 else ECUSTATE.WRITE
            return self.state
        if self.send_command([0x82, 0x82, 0x00], [0x00, 0x00, 0x00, 0x08], retries=0):
            self.state = ECUSTATE.READ
            return self.state
        self.state = ECUSTATE.UNKNOWN
        return self.state

    def probe_tables(self, tables: list[int] | None = None) -> dict[int, tuple[int, bytes]]:
        tables = tables or [0x10, 0x11, 0x17, 0x20, 0x21, 0x60, 0x61, 0x67, 0x70, 0x71, 0xD0, 0xD1]
        ret: dict[int, tuple[int, bytes]] = {}
        for t in tables:
            info = self.send_command([0x72], [0x71, t])
            if info is None:
                break
            if info[1] > 4:
                ret[t] = (info[1] - 2, info[2])
        return ret

    def get_faults(self) -> dict[str, list[str]]:
        faults: dict[str, list[str]] = {"current": [], "past": []}
        for key, sub in (("current", 0x74), ("past", 0x73)):
            for i in range(1, 0x0C):
                info = self.send_command([0x72], [sub, i], retries=0)
                if info is None:
                    break
                count, codes = decode_dtc_page(info[2])
                faults[key].extend(codes)
                if count == 0:
                    break
        return faults

    # -- Urutan mode flash (eculib/honda.py) -------------------------------

    def do_init_recover(self) -> None:
        for payload in (
            [0x00, 0x01, 0x01],
            [0x00, 0x01, 0x02],
            [0x00, 0x01, 0x03],
            [0x00, 0x02, 0x76, 0x03, 0x17],
            [0x00, 0x03, 0x75, 0x05, 0x13],
        ):
            self.send_command([0x7B], payload, delay=0.5)

    def do_init_write(self) -> None:
        for payload in (
            [0x01, 0x01, 0x01],
            [0x01, 0x01, 0x02],
            [0x01, 0x01, 0x03],
            [0x01, 0x02, 0x50, 0x47, 0x4D],
            [0x01, 0x03, 0x2D, 0x46, 0x49],
        ):
            if self.send_command([0x7D], payload, delay=0.5) is None:
                raise ConnectionError("Gagal inisialisasi mode tulis (0x7D)")

    def do_erase(self) -> None:
        for payload in (
            [0x01, 0x02],
            [0x01, 0x03, 0x00, 0x00],
            [0x01, 0x0B, 0x00, 0x00, 0x00, 0xFF, 0xFF, 0xFF],
            [0x01, 0x0E, 0x01, 0x90],
            [0x01, 0x01, 0x01],
            [0x01, 0x04, 0xFF],
        ):
            if self.send_command([0x7E], payload, delay=0.5) is None:
                raise ConnectionError("Gagal pada urutan erase flash (0x7E)")

    def do_erase_wait(self, timeout: float = 30.0) -> bool:
        t0 = time.time()
        while time.time() - t0 < timeout:
            info = self.send_command([0x7E], [0x01, 0x05])
            if info is None:
                return False
            if len(info[2]) > 1 and info[2][1] == 0x00:
                self.send_command([0x7E], [0x01, 0x01, 0x00])
                return True
            time.sleep(0.25)
        return False

    def do_post_write(self) -> bool:
        for sub in (0x09, 0x0A, 0x0C):
            self.send_command([0x7E], [0x01, sub], delay=0.5)
        info = self.send_command([0x7E], [0x01, 0x0D], delay=0.5)
        return info is not None and len(info[2]) > 1 and info[2][1] == 0x0F

    # -- Baca flash ---------------------------------------------------------

    def _extract_read_data(self, rdata: bytes, size: int) -> bytes | None:
        # Utamakan prefix yang membuat panjang data tepat sesuai permintaan
        # (ECU tertentu mengembalikan [status/alamat echo] + data).
        for prefix in (0, 1, 3, 4):
            if len(rdata) == prefix + size:
                return rdata[prefix:]
        for prefix in (0, 1, 3, 4):
            if len(rdata) >= prefix + size:
                return rdata[prefix:prefix + size]
        if len(rdata) >= size:
            return rdata[-size:]
        return None

    def read_memory(self, address: int, size: int,
                    progress: ProgressCb = None, block_size: int | None = None) -> bytes:
        """Baca `size` byte mulai `address` dengan adaptasi ukuran blok saat gagal."""
        out = bytearray()
        readsize = min(block_size or self.profile.read_block, 12)
        while len(out) < size:
            loc = address + len(out)
            info = self.send_command([0x82, 0x82, 0x00], format_read(loc) + [readsize], retries=1)
            chunk = self._extract_read_data(info[2], readsize) if info else None
            if chunk is None:
                readsize //= 2
                if readsize < 1:
                    raise ConnectionError(f"Gagal membaca flash di alamat 0x{loc:04X}")
                continue
            out.extend(chunk)
            if progress:
                progress(len(out) / size * 100, f"{len(out)}/{size} byte @ 0x{loc:04X}")
        return bytes(out[:size])

    # -- Tulis flash --------------------------------------------------------

    def _write_block(self, data: bytes, base_word: int, next_word: int) -> bool:
        """Satu blok perintah 0x7E/0x01/0x06 (HondaECU-1/src/threads/kline.py)."""
        x = struct.pack(">H", base_word) + data + struct.pack(">H", next_word)
        c1 = checksum8bit(x)
        c2 = checksum8bit_honda(x)
        payload = [0x01, 0x06] + list(x) + [c1, c2]
        info = self.send_command([0x7E], payload, retries=1)
        if info is None:
            return False
        if info[1] == 7 and len(info[2]) >= 4:
            returned = struct.unpack(">H", info[2][2:4])[0]
            if returned != next_word:
                raise ConnectionError("ECU mengembalikan alamat blok yang tidak terduga")
        return True

    def write_memory(self, data: bytes, offset: int = 0,
                     progress: ProgressCb = None, block_size: int | None = None) -> None:
        """Tulis `data` ke flash mulai `offset` (pastikan erase sudah dilakukan)."""
        writesize = block_size or self.profile.write_block
        total = len(data)
        i = 0
        z = writesize // 16
        base_word = offset // 16
        while i * writesize < total:
            block = data[i * writesize:(i + 1) * writesize]
            next_base = base_word + z * (i + 1)
            next_word = next_base if (i + 1) * writesize < total else 0
            ok = self._write_block(block, base_word + z * i, next_word)
            if not ok and i == 0 and writesize == 128:
                # Beberapa ECU hanya menerima blok 64 byte
                writesize = 64
                z = writesize // 16
                continue
            if not ok:
                raise ConnectionError(f"Gagal menulis blok #{i} di alamat 0x{offset + i * writesize:04X}")
            i += 1
            if writesize == 64 and i % 2 == 0:
                self.send_command([0x7E], [0x01, 0x07])
                time.sleep(0.2)
            if progress:
                progress(min(100, (i * writesize) / total * 100),
                         f"{min(i * writesize, total)}/{total} byte")
