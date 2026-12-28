"""Unit & integrasi test (offline, tanpa hardware ECU).

Jalankan:
    py -3.12 -m unittest discover -s tests -v
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from honda_remap.checksum import (
    crc16_ibm,
    patch_checksum,
    verify_checksum,
)
from honda_remap.definitions import (
    ChecksumSpec,
    MathError,
    compile_math,
    load_definition,
    read_int,
    solve_raw,
    write_int,
)
from honda_remap.flasher import FlashSession
from honda_remap.protocol import (
    HondaECU,
    MockEcuTransport,
    ProtocolProfile,
    checksum8bit_honda,
    format_message,
    format_read,
    parse_read_address,
    parse_response,
)
from honda_remap.rom import RomDocument

DEMO_DEF = ROOT / "definitions" / "demo_generic_keihin.json"
DEMO_ROM = ROOT / "samples" / "demo_stock.bin"
WORKSPACE = ROOT.parent


class MathTests(unittest.TestCase):
    def test_math_allowed(self):
        self.assertAlmostEqual(compile_math("X * 0.5 - 5")(40), 15.0)
        self.assertAlmostEqual(compile_math("X/1000")(2500), 2.5)
        self.assertAlmostEqual(compile_math("sqrt(X)")(16), 4.0)

    def test_math_rejects_injection(self):
        for eq in ("__import__('os').system('echo x')", "X.__class__", "[x for x in ()]"):
            with self.assertRaises(MathError):
                compile_math(eq)

    def test_solve_raw_linear(self):
        fn = compile_math("X * 0.5 - 5")
        self.assertEqual(solve_raw(fn, 15.0, 8), 40)
        self.assertEqual(solve_raw(compile_math("X / 1000"), 2.5, 16), 2500)

    def test_solve_raw_nonlinear(self):
        fn = compile_math("X*X")
        self.assertEqual(solve_raw(fn, 144, 8), 12)

    def test_read_write_int(self):
        buf = bytearray(4)
        write_int(buf, 0, 0x1234, 16)
        self.assertEqual(read_int(buf, 0, 16), 0x1234)
        write_int(buf, 2, -5, 16, signed=True)
        self.assertEqual(read_int(buf, 2, 16, signed=True), -5)


class ChecksumTests(unittest.TestCase):
    def test_honda8(self):
        spec = ChecksumSpec(algorithm="honda8", offset=5, size=1, start=0, end=5)
        rom = bytearray([0x01, 0x02, 0x03, 0x04, 0x05, 0x00])
        self.assertFalse(verify_checksum(rom, spec).valid)
        res = patch_checksum(rom, spec)
        self.assertTrue(res.valid)
        self.assertEqual(res.calculated, (-(1 + 2 + 3 + 4 + 5)) & 0xFF)
        self.assertTrue(sum(rom) & 0xFF == 0)

    def test_add16_be_le(self):
        for alg in ("add16_be", "add16_le", "twos16_be", "twos16_le"):
            spec = ChecksumSpec(algorithm=alg, offset=3, size=2, start=0, end=3)
            rom = bytearray([0x10, 0x20, 0x30, 0, 0])
            self.assertTrue(patch_checksum(rom, spec).valid)
            self.assertTrue(verify_checksum(rom, spec).valid)

    def test_shindengen32_synthetic_autodetect(self):
        rom = bytearray(0x2000)
        for i in range(0x100):
            rom[i] = (i * 13 + 7) & 0xFF
        pos = 0x1000
        rom[pos:pos + 7] = bytes([0x11, 0x12, 0x13, 0x14, 0x15, 0x15, 0x17])
        loc2 = pos + 7 + 16
        loc2 -= loc2 % 4
        rom[loc2:loc2 + 2] = bytes([0xD0, 0x07])
        ck = loc2 - 4
        spec = ChecksumSpec(algorithm="shindengen32", offset=0, size=4)
        res = patch_checksum(rom, spec)
        self.assertTrue(res.valid)
        self.assertEqual(res.offset, ck)
        rom[0x20] ^= 0xFF
        self.assertFalse(verify_checksum(rom, spec).valid)
        self.assertTrue(patch_checksum(rom, spec).valid)

    def test_shindengen32_real_beat_stock_bin(self):
        p = Path(r"D:\REMAP\FILE ALL HONDA\FILE ALL HONDA\BEAT"
                 r"\BEAT   --K81H-N52 FIX\standar\30400-K81H-N52.bin")
        if not p.is_file():
            self.skipTest("BIN asli BeAT tidak tersedia")
        d = load_definition(ROOT / "definitions" / "beat_30400_K81H_N52.json")
        doc = RomDocument(p.read_bytes(), d)
        cs = doc.checksum_status()
        self.assertTrue(cs.valid, cs)
        self.assertEqual(cs.offset, 0x1B8FC)
        self.assertEqual(cs.stored, 0x0B603403)

    def test_unknown_algorithm_is_safe(self):
        spec = ChecksumSpec(algorithm="unknown", offset=0, size=1)
        res = verify_checksum(bytearray([0x01, 0x02, 0x03]), spec)
        self.assertFalse(res.valid)
        self.assertIn("belum diketahui", res.message.lower())

    def test_crc16_ibm(self):
        # nilai referensi CRC-16/IBM-SDLC (ARC) untuk "123456789" = 0xBB3D
        self.assertEqual(crc16_ibm(b"123456789"), 0xBB3D)
        spec = ChecksumSpec(algorithm="crc16_ibm", offset=9, size=2, start=0, end=9)
        rom = bytearray(b"123456789\x00\x00")
        self.assertTrue(patch_checksum(rom, spec).valid)


class DefinitionTests(unittest.TestCase):
    def test_demo_definition(self):
        d = load_definition(DEMO_DEF)
        self.assertEqual(d.rom_size, 65536)
        self.assertEqual(len(d.tables), 4)
        fuel = d.find_table("Fuel Map")
        self.assertIsNotNone(fuel)
        self.assertEqual((fuel.rows, fuel.cols), (16, 16))
        self.assertEqual(fuel.cell_offset(1, 2), 0x2000 + 18)
        self.assertEqual(d.checksum.algorithm, "honda8")

    def test_real_tunerpro_xdf(self):
        xdf = (WORKSPACE / "HondaECU-1" / "xdfs" / "MSX125_K26_2013-2016" / "38770-K26-911.xdf")
        if not xdf.is_file():
            self.skipTest("XDF referensi tidak tersedia")
        d = load_definition(xdf)
        self.assertGreater(len(d.tables), 5)
        ign = next(t for t in d.tables if "Ignition 1-6" in t.title)
        self.assertEqual(ign.address, 0x81D0)
        self.assertEqual((ign.rows, ign.cols), (29, 25))
        self.assertEqual(ign.element_bits, 8)
        self.assertIn("0.3572", ign.equation)
        tps = next(t for t in d.tables if "TPS Breakpoints" in t.title)
        self.assertEqual(tps.address, 0x764A)
        self.assertEqual(tps.cols, 25)
        self.assertEqual(tps.equation, "X*0.0976")
        self.assertEqual(len(tps.x_axis.labels()), 25)
        rpm = next(t for t in d.tables if "RPM Breakpoints" in t.title)
        self.assertEqual(rpm.address, 0x7610)
        self.assertEqual(rpm.equation, "X/3.64086")

    def test_beat_k81h_definition_with_stock_bin(self):
        p = Path(r"D:\REMAP\FILE ALL HONDA\FILE ALL HONDA\BEAT"
                 r"\BEAT   --K81H-N52 FIX\standar\30400-K81H-N52.bin")
        d = load_definition(ROOT / "definitions" / "beat_30400_K81H_N52.json")
        self.assertEqual(d.ecu_id, "30400-K81H-N52")
        self.assertEqual(d.rom_size, 262144)
        self.assertGreaterEqual(len(d.tables), 17)
        if not p.is_file():
            self.skipTest("BIN asli BeAT tidak tersedia")
        doc = RomDocument(p.read_bytes(), d)
        self.assertTrue(doc.checksum_status().valid)
        ign = next(t for t in d.tables if "Ignition Main" in t.title)
        vals = [v for row in doc.read_table(ign) for v in row]
        self.assertGreater(min(vals), 0)
        self.assertLess(max(vals), 45)
        rpm = next(t for t in d.tables if "Limiter : Rpm" in t.title)
        self.assertIn(9400, [v for row in doc.read_table(rpm) for v in row])

    def test_simplified_xdf(self):
        xdf = WORKSPACE / "motostudio.ctar.tech" / "configs" / "honda" / "vario_160_keihin.xdf"
        if not xdf.is_file():
            self.skipTest("XDF referensi tidak tersedia")
        d = load_definition(xdf)
        self.assertGreaterEqual(len(d.tables), 4)
        self.assertEqual(d.checksum.algorithm, "add16_be")
        self.assertEqual(d.find_table("Ignition Advance Map (Kurva Pengapian)").equation, "X * 0.5")


class RomTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        subprocess.run([sys.executable, str(ROOT / "samples" / "make_demo_rom.py")],
                       check=True, capture_output=True)

    def setUp(self):
        self.defn = load_definition(DEMO_DEF)
        self.rom = RomDocument(DEMO_ROM.read_bytes(), self.defn)

    def test_stock_checksum_valid(self):
        cs = self.rom.checksum_status()
        self.assertTrue(cs.valid, cs)

    def test_edit_undo_redo_checksum(self):
        fuel = self.defn.find_table("Fuel Map")
        before = self.rom.read_cell(fuel, 5, 5)
        raw, after = self.rom.write_cell(fuel, 5, 5, before + 200)
        self.assertAlmostEqual(after, before + 200, delta=20)
        self.assertTrue(self.rom.dirty)
        self.assertFalse(self.rom.checksum_status().valid)
        self.assertGreater(self.rom.changed_count(), 0)
        self.assertTrue(self.rom.undo())
        self.assertAlmostEqual(self.rom.read_cell(fuel, 5, 5), before)
        self.assertTrue(self.rom.redo())
        self.assertAlmostEqual(self.rom.read_cell(fuel, 5, 5), after)
        cs = self.rom.apply_checksum()
        self.assertTrue(cs.valid)

    def test_scale_smooth_reset_export(self):
        fuel = self.defn.find_table("Fuel Map")
        base = self.rom.read_table(fuel)
        self.rom.scale_table(fuel, 1.10)
        scaled = self.rom.read_table(fuel)
        self.assertGreater(scaled[8][8], base[8][8])
        self.rom.smooth_table(fuel, 0.5)
        self.rom.reset_table(fuel)
        self.assertEqual(self.rom.read_table(fuel), base)
        self.rom.scale_table(fuel, 1.05)
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "tuned.bin"
            self.rom.export(out, fix_checksum=True)
            exported = RomDocument(out.read_bytes(), self.defn)
            self.assertTrue(exported.checksum_status().valid)
            self.assertEqual(exported.read_table(fuel), self.rom.read_table(fuel))


class ProtocolTests(unittest.TestCase):
    def test_frame_codec(self):
        mtype = [0x82, 0x82, 0x00]
        data = [0x00, 0x00, 0x00, 0x08]
        frame = format_message(mtype, data)
        self.assertEqual(frame[3], len(frame))
        # respons positif: mtype | 0x10 pada 2 byte pertama
        resp = format_message([0x92, 0x92, 0x00], [0x00, 1, 2, 3, 4, 5, 6, 7, 8])
        parsed = parse_response(resp, mtype)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed[2], bytes([0x00, 1, 2, 3, 4, 5, 6, 7, 8]))
        self.assertEqual(checksum8bit_honda(resp[:-1]), resp[-1])
        # checksum rusak -> ditolak
        bad = bytearray(resp)
        bad[-2] ^= 0xFF
        self.assertIsNone(parse_response(bytes(bad), mtype))

    def test_format_read_roundtrip(self):
        for addr in (0, 8, 0x8000, 0x1A20, 0x3FFF8, 0x7FFF8):
            self.assertEqual(parse_read_address(format_read(addr)), addr)

    def test_mock_ecu_read_write(self):
        rom = bytearray(1024)
        for i in range(len(rom)):
            rom[i] = i & 0xFF
        mock = MockEcuTransport(rom)
        ecu = HondaECU(mock, ProtocolProfile(read_block=12, write_block=64))
        self.assertTrue(ecu.connect())
        self.assertEqual(ecu.detect_ecu_state().name, "OK")
        self.assertEqual(ecu.read_memory(0x10, 30), bytes(rom[0x10:0x10 + 30]))
        rom[0x20:0x40] = bytes([0xAA] * 32)
        ecu.write_memory(bytes(rom[0x20:0x40]), offset=0x20, block_size=32)
        self.assertEqual(mock.rom[0x20:0x40], bytes([0xAA] * 32))
        ecu.close()


class AutotronicCaptureTests(unittest.TestCase):
    """Frame dari REQUEST - RESPONSE ECU HONDA K25 901.txt (AutotronicCommunity)."""

    CAPTURE = [
        ([0xFE], [0x72], "FE 04 72 8C"),
        ([0x72], [0x00, 0xF0], "72 05 00 F0 99"),
        ([0x72], [0x71, 0x00], "72 05 71 00 18"),
        ([0x72], [0x71, 0x11], "72 05 71 11 07"),
        ([0x72], [0x74, 0x01], "72 05 74 01 14"),
        ([0x72], [0x73, 0x01], "72 05 73 01 15"),
    ]

    def test_requests_match_capture(self):
        for mtype, data, expected in self.CAPTURE:
            got = " ".join(f"{b:02X}" for b in format_message(mtype, data))
            self.assertEqual(got, expected)

    def test_dtc_decode_from_capture_format(self):
        from honda_remap.protocol import decode_dtc_page, parse_response
        frame = bytes.fromhex("02 0C 74 01 00 07 02 0C 01 00 00 67")
        rdata = parse_response(frame, [0x72])[2]
        count, codes = decode_dtc_page(rdata)
        self.assertEqual(count, 0)
        self.assertEqual(codes, [])
        # format capture sama dengan 1 kode 07-02 (ECT high)
        one = bytearray(rdata)
        one[2] = 1
        one[3], one[4] = 0x07, 0x02
        count, codes = decode_dtc_page(bytes(one))
        self.assertEqual(count, 1)
        self.assertIn("07-02", codes[0])
        self.assertIn("ECT", codes[0])

    def test_responses_parse(self):
        cases = [
            ("0E 04 72 7C", [0xFE]),
            ("02 04 00 FA", [0x72]),
            ("02 0F 71 00 01 02 32 0F 01 00 00 00 00 00 39", [0x72]),
            ("02 0C 74 01 00 07 02 0C 01 00 00 67", [0x72]),
        ]
        for hexs, mtype in cases:
            self.assertIsNotNone(parse_response(bytes.fromhex(hexs), mtype), hexs)


class EchoTransportTests(unittest.TestCase):
    """Transceiver K-Line yang meng-echo balik bingkai TX (kasus COM3 nyata)."""

    def test_ping_and_read_with_echo(self):
        class EchoMock(MockEcuTransport):
            def write(self, data):
                with self.lock:
                    echoed = bytes(self._rx) + bytes(data)
                    self._rx = bytearray(data)
                    resp = self._consume()
                    self._rx = bytearray(echoed) + bytearray(resp)

        rom = bytearray(range(64))
        ecu = HondaECU(EchoMock(rom), ProtocolProfile(read_block=12, write_block=64))
        self.assertTrue(ecu.connect())
        self.assertEqual(ecu.read_memory(0x10, 12), bytes(rom[0x10:0x1C]))
        ecu.close()


class FlasherTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        subprocess.run([sys.executable, str(ROOT / "samples" / "make_demo_rom.py")],
                       check=True, capture_output=True)

    def test_full_mock_flash_workflow(self):
        defn = load_definition(DEMO_DEF)
        stock = DEMO_ROM.read_bytes()
        mock = MockEcuTransport(stock)
        ecu = HondaECU(mock, defn.protocol)
        self.assertTrue(ecu.connect())

        doc = RomDocument(stock, defn)
        fuel = defn.find_table("Fuel Map")
        doc.scale_table(fuel, 1.05)
        session = FlashSession(ecu, doc, defn)
        backup = session.make_backup()
        pf = session.preflight(battery_voltage=13.2, confirm_word="FLASH")
        self.assertTrue(pf.ok, str(pf))
        session.flash_to_ecu()
        doc.apply_checksum()  # flash_to_ecu memperbaiki checksum pada salinan target
        self.assertEqual(bytes(mock.rom), bytes(doc.data))
        self.assertTrue(verify_checksum(mock.rom, defn.checksum).valid)
        # pastikan backup bisa dipakai recovery
        self.assertEqual(backup.read_bytes(), stock)
        ecu.close()

    def test_preflight_blocks_unsafe_flash(self):
        defn = load_definition(DEMO_DEF)
        doc = RomDocument(DEMO_ROM.read_bytes(), defn)
        mock = MockEcuTransport(DEMO_ROM.read_bytes())
        ecu = HondaECU(mock, defn.protocol)
        session = FlashSession(ecu, doc, defn)
        pf = session.preflight(battery_voltage=11.0, confirm_word="SALAH", require_backup=False)
        self.assertFalse(pf.ok)
        self.assertEqual(len(pf.errors), 2)
        ecu.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
