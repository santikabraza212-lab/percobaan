# Folder Definisi

Letakkan file definisi ECU di sini (`.json` native atau `.xdf` TunerPro).

- `demo_generic_keihin.json` — definisi **simulasi** 64 KB untuk mencoba aplikasi tanpa motor. **Jangan dipakai untuk flash.**
- `checksum_database.json` — katalog alamat checksum ECU Honda Keihin (sumber: HondaECU-1/README.md & ecmids.py). Dipakai menu **Tools → Database Checksum Honda**.

## Menambah definisi motor asli

1. Cara tercepat: salin/available file `.xdf` TunerPro yang sesuai ROM ID (mis. dari `../HondaECU-1/xdfs/...`) ke folder ini, lalu pilih lewat `File → Buka Definisi`.
   File XDF pihak ketiga tetap berada di bawah lisensi aslinya masing-masing; bila ingin menyalin, sertakan atribusi lisensi.
2. Atau buat `.json` mengikuti `demo_generic_keihin.json`:
   - Isi `rom_size`, `checksum` (offset, algorithm, size, start, end), dan `protocol`.
   - Isi tiap tabel: `address`, `rows`, `cols`, `element_bits`, `equation`, `min/max`, `units`, serta `x_axis`/`y_axis` bila tersedia.
   - Alamat dalam format heksadesimal string (`"0x2000"`) atau integer.
3. Validasi:
   ```powershell
   py -3.12 ..\samples\make_demo_rom.py
   py -3.12 -m unittest discover -s ..\tests -v
   ```
4. **Wajib**: bandingkan checksum BIN asli hasil baca ECU dengan `Tools → Database Checksum Honda` sebelum mengaktifkan flash.

## Algoritma checksum yang didukung

| Nilai `algorithm` | Keterangan |
|---|---|
| `honda8` | 8-bit two's complement over `[start, end)` tanpa slot checksum (M16C/PGM-FI lama) |
| `add16_be` / `add16_le` | Penjumlahan semua byte & `0xFFFF`, disimpan BE/LE |
| `twos16_be` / `twos16_le` | Two's complement dari penjumlahan, disimpan BE/LE |
| `crc16_ibm` | CRC-16/IBM-SDLC/ARC (poly 0x8005 reflected 0xA001, init 0x0000) |
