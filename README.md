# HondaRemapStudio

Software remap ECU motor Honda (PGM-FI / Keihin) untuk **Windows Desktop**, berbasis **file definisi** sehingga satu aplikasi dapat dipakai untuk banyak model/ROM ID tanpa hardcode alamat peta.

- **GUI**: `tkinter` (bawaan Python, tanpa dependensi GUI tambahan)
- **Definisi**: native `.json` + importer **TunerPro `.xdf`** (langsung mendukung file XDF Honda yang ada di `../HondaECU-1/xdfs` dan `../motostudio.ctar.tech/configs/honda`)
- **Checksum**: Honda 8-bit two's complement, additive 16-bit (BE/LE), two's complement 16-bit, CRC-16/IBM-SDLC + database alamat checksum per kode Keihin
- **Hardware**: K-Line Honda 10400 baud via `pyserial` (USB-K-Line / FTDI / CH340) atau `pylibftdi` bitbang, dengan **mode simulasi** penuh untuk latihan & pengujian
- **Pengaman**: backup otomatis, preflight checklist (tegangan baterai, ukuran BIN, checksum, konfirmasi ketik `FLASH`), verifikasi readback setelah flash, log trace bingkai

> **PERINGATAN KESELAMATAN**: Remap/flash ECU berisiko merusak ECU (*brick*), membatalkan garansi, dan membahayakan pengendara jika dilakukan sembarangan. Selalu uji di **bench harness** dengan catu 12V stabil ≥ 2.5A, buat backup BIN asli, dan verifikasi definisi/checksum terhadap BIN hasil baca ECU Anda sebelum menulis.

> **Catatan dukungan ECU**: Protokol baca/tulis di aplikasi ini ditujukan untuk **ECU Keihin (M16C/H8S)** seperti pada `HondaECU-1` / `AlexDev-TH/TunerPro-HondaECU`. ECU **Shindengen V850/RH850** (mis. BeAT eSP `30400-K81H-N52`, Vario 150 `30400-K59J-A71`, ADV `30400-K0W...`) memakai perintah flash yang **berbeda** sehingga **belum didukung untuk read/flash**. Untuk **`30400-K81H-N52`** tersedia definisi lengkap **17 tabel** + checksum **`shindengen32 @ 0x1B8FC`** terverifikasi (`definitions/beat_30400_K81H_N52.json`, sumber XDF IMM TECH yang sudah di-decrypt) untuk **edit BIN offline**; tombol baca/flash tetap dikunci sampai protokol V850 tersedia. Lihat `docs/WIRING_CHECK.md`.

---

## 1. Menjalankan

```powershell
cd HondaRemapStudio
py -3.12 samples\make_demo_rom.py      # buat BIN demo (sekali saja)
py -3.12 -m unittest discover -s tests -v
py -3.12 run_gui.py                    # atau klik ganda run.bat
```

Untuk koneksi hardware:

```powershell
py -3.12 -m pip install -r requirements.txt
```

Saat dibuka, aplikasi otomatis memuat **definisi DEMO + BIN simulasi** sehingga Anda bisa langsung mencoba editor peta, heatmap, undo/redo, checksum, dan alur flash simulasi tanpa ECU.

---

## 2. Alur kerja dengan ECU sungguhan

1. **Muat definisi yang sesuai ROM ID**
   - `File → Buka Definisi` → pilih `.xdf` TunerPro untuk model Anda (mis. `../HondaECU-1/xdfs/MSX125_K26_2013-2016/38770-K26-911.xdf`) atau definisi `.json` buatan sendiri.
   - Cek kode Keihin di label ECU (mis. `38770-K26-911`) agar XDF cocok.
2. **Hubungkan kabel K-Line**
   - Mode `K-LINE (USB-Serial)`: pilih COM port, baud `10400`, init `honda_kline`.
   - Klik **Hubungkan**, lalu **Probe ECU** / **Baca DTC** untuk memastikan komunikasi.
3. **Baca flash ECU → backup**
   - Isi ukuran BIN sesuai kapasitas ROM, klik **Baca Flash ECU → .bin**, simpan file tersebut sebagai backup utama.
   - Periksa status checksum di panel atas; jika `TIDAK VALID`, offset/algorithm pada definisi belum tepat — lihat **Tools → Database Checksum Honda** lalu verifikasi ulang terhadap BIN asli.
4. **Edit peta**
   - Pilih tabel di panel kiri, edit sel (angka akan dikonversi ke nilai mentah lewat persamaan `MATH` pada definisi).
   - Tersedia: `Undo/Redo`, `Reset Tabel`, `Haluskan` (rata-rata 3×3), `Heatmap`, dan skala persentase (`×` = kalikan faktor, `+` = tambah persentase).
5. **Simpan & flash**
   - `File → Simpan BIN Hasil Edit` (checksum diperbaiki otomatis) dan/atau **Buat Backup BIN**.
   - Klik **FLASH KE ECU...**, lengkapi checklist, ketik `FLASH`, pastikan tegangan ≥ 12.5V.
   - Aplikasi menjalankan: `init write` → `erase` → `erase wait` → tulis blok 128/64 byte → `post-write` → **verifikasi readback 100%**.

---

## 3. Kabel & wiring

Komunikasi memakai **K-Line** (single-wire UART, 10400 baud, 8N1) melalui antarmuka USB→K-Line dengan optocoupler/isolasi. Pinout konektor diagnostik **berbeda antar model**; tabel di bawah ini bersumber dari `HondaECU-1/README.md` (urutan: **GND, +12V, K-Line**) dan **wajib diverifikasi dengan diagram wiring motor Anda**:

| Model | Pinout (GND, +12V, K-Line) |
|---|---|
| Z125M / CRF110F / MSX125 (M16C) | 10, 1, 30 |
| CB500R (PPC) | 12, 23, 25 |

Untuk FTDI bitbang (inisialisasi presisi sesuai `eculib`), pasang driver **libusbK** melalui [Zadig](https://zadig.akeo.ie/) lalu pilih mode `FTDI Bitbang`. Banyak modul USB-K-Line komersial sudah menangani wake-up sendiri — jika ECU tidak merespons, coba `Init: none` atau `fast_init`.

---

## 4. Format definisi

### `.json` (native)

Lihat `definitions/demo_generic_keihin.json`. Field utama:

```json
{
  "name": "Nama_Definisi",
  "ecu_id": "38770-K26-911",
  "rom_size": 65536,
  "checksum": {"algorithm": "honda8", "offset": "0xFFFE", "size": 1,
               "start": "0x0000", "end": "0xFFFE"},
  "protocol": {"baud": 10400, "init": "honda_kline",
               "read_block": 12, "write_block": 128, "flash_start": 0},
  "tables": [{
    "name": "Fuel Map", "address": "0x2000", "rows": 16, "cols": 16,
    "element_bits": 8, "equation": "X * 20", "units": "us",
    "x_axis": {"address": "0x1F00", "count": 16, "element_bits": 16, "equation": "X / 2"},
    "y_axis": {"address": "0x1F20", "count": 16, "element_bits": 8, "equation": "X * 6.25"}
  }]
}
```

Persamaan `MATH` dievaluasi dengan parser AST aman (hanya `+ - * / % **` dan fungsi `abs min max round int float pow sqrt sin cos tan log log10 exp`; variabel `X`). Nilai yang diketik di UI dikonversi kembali ke integer mentah terdekat (analitik untuk persamaan linear, biner/grid untuk non-linear).

### `.xdf` (TunerPro 1.60 / 1.70)

Importer membaca `XDFAXIS id="z"` (`mmedaddress`, `mmedelementsizebits`, `mmedrowcount`, `mmedcolcount`, `mmedmajorstridebits`, `mmedminorstridebits`), `MATH`, `min/max`, label statis, serta `embedinfo`/`linkobjid` untuk sumbu yang merujuk ke tabel lain. Varian XDF sederhana (`DEFAULTS/ADDR`, `XAXIS`/`YAXIS`, `RANGE`, `CHECKSUM`) juga didukung.

`definitions/checksum_database.json` berisi katalog alamat checksum dari dokumentasi `HondaECU-1` untuk banyak model; gunakan sebagai titik awal, lalu **selalu verifikasi dengan BIN asli**.

---

## 5. Protokol & keterbatasan yang jujur

Codec bingkai, checksum bingkai, dan urutan perintah (`0x82/0x82/0x00` baca; `0x7D` init write; `0x7E` erase & tulis blok; `0xFE` ping; `0x72` DTC) diadaptasi dari `eculib/honda.py` dan `HondaECU-1/src/threads/kline.py` (proyek open-source Ryan Hope dkk.), yang paling teruji pada **ECU Keihin M16C**.

Generasi ECU lain (H8S, PPC, M32R) atau ROM dengan format perintah berbeda **mungkin memerlukan penyesuaian profil protokol** (`read_command`, `write_command`, `read_data_offset`, ukuran blok) dan verifikasi dengan trace bingkai nyata. Gunakan **Tools → Aktifkan Trace Protokol** untuk merekam TX/RX dan bandingkan dengan referensi. Jangan menganggap satu profil berlaku untuk seluruh motor Honda.

---

## 6. Struktur folder

```text
HondaRemapStudio/
├── run_gui.py                 # entrypoint GUI
├── run.bat                    # launcher Windows
├── requirements.txt
├── honda_remap/
│   ├── definitions.py         # loader JSON/XDF + evaluator MATH aman
│   ├── checksum.py            # algoritma checksum & validasi
│   ├── rom.py                 # dokumen BIN, tabel, undo/redo, diff, ekspor
│   ├── protocol.py            # codec K-Line Honda + transport + ECU simulasi
│   ├── flasher.py             # preflight, backup, read, flash + readback
│   ├── dtc.py                 # kamus DTC Honda
│   └── gui.py                 # antarmuka tkinter
├── definitions/               # definisi contoh + database checksum
├── docs/WIRING_CHECK.md       # diagnosis wiring K-Line & batasan Shindengen V850
├── tools/probe_ecu.py         # probe READ-ONLY Honda/eculib
├── tools/connect_dtc.py       # koneksi K-Line + baca DTC aktif/lalu (READ-ONLY)
├── tools/autotronic_probe.py  # probe READ-ONLY urutan AutotronicCommunity (≤2 detik)
├── tools/kwp_probe.py         # probe READ-ONLY KWP2000 & Shindengen V850
├── tools/analyze_bin.py       # analisis BIN (string, checksum, entropy)
├── tools/import_xdf_to_json.py# konversi XDF ter-decrypt → definisi JSON
├── samples/make_demo_rom.py   # generator BIN demo valid
└── tests/test_all.py          # 20 unit & integrasi test (offline)
```

### Probe read-only sebelum menghubungkan ECU

```powershell
py -3.12 HondaRemapStudio\tools\probe_ecu.py COM3 10400
py -3.12 HondaRemapStudio\tools\kwp_probe.py COM3 10400
```

Kedua tool ini **tidak pernah menulis/erase memori**; jika hanya muncul `ECHO` tanpa
`RX` dari ECU, masalahnya ada di wiring/transceiver K-Line (lihat `docs/WIRING_CHECK.md`).

## 7. Lisensi & atribusi

Kode baru ini dirilis di bawah MIT. Pengetahuan protokol & kamus DTC merujuk pada proyek open-source **HondaECU-1 / eculib** (Copyright © Ryan Hope dan kontributor, lisensi asli ada di `../HondaECU-1/LICENSE`); file `.xdf` pihak ketiga tetap tunduk pada lisensi masing-masing di folder asalnya dan tidak disalin ke proyek ini.
