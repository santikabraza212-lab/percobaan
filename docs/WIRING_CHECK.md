# Pemeriksaan Wiring K-Line — Honda BeAT 110 eSP (`30400-K81H-N52`)

## Identitas ECU yang terhubung

| Field | Nilai |
|---|---|
| Part number | `30400-K81H-N52` (non-ISS) |
| Motor | Honda BeAT 110 eSP / BeAT Street (2017–2019, 108 cc, pasar Indonesia) |
| Vendor ECU | **Shindengen** (bukan Keihin) |
| MCU | **Renesas V850** |
| Flash internal | ~384 KB (menurut katalog Shindengen V850; belum diverifikasi dari BIN asli) |
| Bus diagnostik | K-Line 10400 baud |
| Konektor | DLC 4-pin merah (di dekat aki / bawah jok) |

### Analisis BIN standar asli (`30400-K81H-N52.bin`, 262.144 byte)

| Item | Hasil |
|---|---|
| Ukuran | **262.144 byte (256 KB)** |
| Vektor reset | `E0 02 B8 09` @ `0x000000` (little-endian V850) |
| String firmware | `SV850T06C121RV101` @ `0x006724` |
| Tabel nama interrupt | `INTTAUB0I0`, `INTWDTA1`, ... @ `0x018A50` |
| Signature akhir | `5A 5A 5A 5A` @ `0x3FFFC` |
| Entropy / 0xFF | 4,39 bit/byte, 50,9% 0xFF |
| Checksum | **TERVERIFIKASI**: `shindengen32` @ `0x1B8FC`, 4 byte LE = two's complement dari jumlah word 32-bit LE seluruh flash (slot dikecualikan). Stored = `0x0B603403`, total_sum = `0xF49FCBFD`, jumlah seluruh word termasuk slot = `0x00000000`. Auto-detect via signature `11 12 13 14 15 15 17` @ `0x1B8EE` → marker `D0 07` @ `0x1B900` → `ck = 0x1B900 - 4` |
| Alamat map | **belum terverifikasi** (pencarian heuristik 16×16 hanya menghasilkan false positive di region kode) |

Status di aplikasi: definisi `definitions/beat_30400_K81H_N52.json` berisi **17 tabel
asli** (dari XDF IMM TECH `ECM ID:0102E30F01`, ter-decrypt) dalam 8 kategori
(Fuel, Ignition, Limiters, Target RPM Idle, Other Maps, AFR Correction, Info,
Breakpoint) dengan **checksum `shindengen32` terverifikasi**. Editor & ekspor BIN
dengan checksum benar bisa dipakai offline; tombol **Baca Flash ECU** dan
**FLASH KE ECU...** tetap **dinonaktifkan** karena protokol flash Shindengen V850
belum diimplementasikan.

## Hasil penelusuran repo pihak ketiga

| Repo | Temuan koneksi |
|---|---|
| `camanit/motostudio.ctar.tech` | **Tidak ada protokol nyata**: `toggle_ecu_connection()` hanya mendeteksi nama COM port lalu menampilkan teks & sensor hardcoded; tidak pernah membuka serial / TX-RX. Rust `protocol.rs` hanya KWP2000 generik + tebakan XOR `0x5A`. |
| `AlexDev-TH/TunerPro-HondaECU` | Port C++ (GPLv3) dari **HondaECU 3.3.0 / eculib** (Ryan Hope), mendukung FTDI **D2XX** & **J2534** (SM2/Tactrix). Wake K-Line: low **70 ms** → high **120 ms** → `FE 04 72 8C`, 10400 baud, dan **mengabaikan echo TX** — sama persis dengan implementasi di `honda_remap/protocol.py`. Tabel `docs/models.md`-nya hanya mencakup ECU **Keihin** (`38770-...`), **tidak** Shindengen V850 (`30400-...`). |
| `AutotronicCommunity/Honda_Keihin_KLine_Protocol` | Dokumentasi + capture frame asli **Keihin K25-901**. Urutan: Tx low **70 ms** → high **120 ms** → 10400 bps → `FE 04 72 8C` ⇒ `0E 04 72 7C` → `72 05 00 F0 99` ⇒ `02 04 00 FA` → `72 05 71 00 18` (ECM ID), `72 05 71 11 07` (tabel data), `72 05 74 pp` (DTC); semua dalam **≤ 2 detik** sebelum ECU tidur lagi. **Codec `format_message`/`parse_response` di aplikasi ini sudah diverifikasi byte-for-byte terhadap seluruh frame capture tersebut** (test `AutotronicCaptureTests`). |

Kesimpulan: koneksi K-Line yang sudah ada di aplikasi ini **setara** dengan
TunerPro-HondaECU dan **terverifikasi** terhadap capture nyata AutotronicCommunity;
kegagalan komunikasi di COM3 bukan karena salah protokol, melainkan karena
**tidak ada balasan fisik dari ECU** (wiring/transceiver atau kabel yang bukan
K-Line 12V). Probe sesuai urutan AutotronicCommunity tersedia di
`tools/autotronic_probe.py` (read-only). Untuk BeAT K81H-N52, pembacaan/penulisan
flash memerlukan protokol **Shindengen V850** (atau kabel/tool yang mendukungnya,
mis. HDiag Pro) dan trace TX/RX sebagai referensi implementasi.

> **PENTING**: Protokol read/flash di `honda_remap/protocol.py` diadaptasi dari
> HondaECU-1/eculib untuk **ECU Keihin M16C**. ECU **Shindengen V850** memakai
> urutan perintah & algoritma checksum yang **berbeda**. Jadi meskipun komunikasi
> K-Line berhasil, jangan menjalankan fitur `Baca Flash` / `FLASH KE ECU` dari
> aplikasi ini pada `30400-K81H-N52` sebelum protokol V850 dan checksum-nya
> diverifikasi terhadap BIN asli atau trace dari tool yang sudah mendukung ECU ini
> (mis. HDiag Pro / BikeStudio).

## Gejala yang teramati di COM3 (FTDI FT232R, VID 0403:6001)

```
TX    81 11 F1 81 04
ECHO  81 11 F1 81 04
```

Setiap byte yang dikirim **kembali persis sama ke RX**, pada semua baud (4800–57600),
dengan Fast Init, Slow Init 5-baud, maupun Honda HDS ping. **Tidak ada satu byte pun
yang berasal dari ECU.** Artinya lapisan fisik belum terhubung ke ECU — belum ada
gunanya mengubah protokol atau mencoba flash.

> Echo TX→RX adalah perilaku normal transceiver K-Line half-duplex (kita sudah
> menangani pembuangannya di `protocol.py`). Yang bermasalah adalah **tidak adanya
> balasan dari ECU**.

## Checklist multimeter (kontak ON, mesin OFF, aki ≥ 12.5 V)

Konektor diagnostik Honda matic umumnya **DLC 4-pin merah** di dekat aki / bawah jok.
Pada BeAT FI/eSP, jumper dealer memakai kabel **Coklat + Hijau/Hitam** (ini bukan
berarti kabel itu K-Line; jangan pernah menjumper sembarangan ke kabel +12V merah).
Referensi lokal (`motostudio.ctar.tech/configs/ai_protocol_bank.json`) menyebutkan
Pin 1 = K-Line, Pin 2 = Ground, Pin 4 = +12V Baterai — **tetapi warna kabel dan
nomor pin bisa berbeda per tahun/model, jadi wajib diukur dengan multimeter,
bukan ditebak**.

| Langkah | Pengukuran | Hasil yang diharapkan |
|---|---|---|
| 1 | Voltmeter ke pin +12V DLC vs negatif aki (kontak ON) | ±12 V |
| 2 | Ohmmeter pin GND DLC vs negatif aki | < 1 Ω |
| 3 | Voltmeter pin K-Line vs GND (kontak ON, kabel modul **dilepas**) | biasanya 8–12 V (pull-up internal ECU); bila 0 V, kemungkinan pin salah / ECU tak berdaya |
| 4 | Kontinuitas kabel K-Line dari modul ke pin DLC | < 1 Ω, tidak putus/terbalik dengan GND |
| 5 | Indikator daya modul USB-K-Line | menyala (banyak modul butuh +12V dari DLC agar transceivernya aktif) |
| 6 | Cek sekering ECU / PGM-FI | tidak putus |

## Kemungkinan penyebab paling umum

1. **FTDI USB-TTL biasa (3.3 V / 5 V) disambung langsung ke K-Line**
   K-Line Honda berjalan pada level baterai (~12 V) dengan pull-up ke +12 V.
   TX/RX TTL langsung **tidak akan dibaca ECU** dan berisiko merusak adapter.
   Diperlukan **transceiver K-Line** (mis. L9637D / MC33290) dengan pull-up
   ~510 Ω ke +12 V dan resistor seri ~1 kΩ ke TX, serta pembatas tegangan ke RX.
2. **Modul K-Line tidak mendapat +12 V**
   Banyak kabel KKL/OBD mengambil daya dari pin +12 V DLC; tanpa itu transceiver
   hanya meng-echo TX tanpa bisa menggerakkan garis K-Line ke ECU.
3. **Salah pin DLC / K-Line tertukar dengan GND atau pin lain.**
4. **Kabel dirancang untuk FTDI bitbang (HondaECU-1 / eculib)**
   Kabel tipe ini memakai pin I/O bitbang FT232R dengan driver **libusbK**, bukan
   COM port VCP. Jika demikian, COM3 bukan jalur komunikasinya; dibutuhkan Zadig
   untuk mengganti driver ke libusbK + pustaka `libftdi`/`pylibftdi`.

## Verifikasi setelah wiring diperbaiki

```powershell
# 1. Probe read-only Honda (ping / state / DTC / baca 8 byte)
py -3.12 HondaRemapStudio\tools\probe_ecu.py COM3 10400

# 2. Bila perlu, probe handshake KWP2000 (Fast Init / 5-baud)
py -3.12 HondaRemapStudio\tools\kwp_probe.py COM3 10400
```

Tanda berhasil: muncul `ping: RESPON ✓` dan `state: OK`, lalu trace menampilkan
bingkai respons yang **berbeda** dari bingkai TX (mis. `0E 05 72 ...` untuk ping).

Setelah itu, di GUI:
1. Muat definisi/XDF yang **benar-benar sesuai kode Keihin** di label ECU
   (contoh `38770-K2F-N91` untuk Scoopy K2F; untuk Vario/Beat periksa labelnya).
   ⚠️ File XDF di `motostudio.ctar.tech/configs/honda/` diberi label *"XDF Template"*
   dengan alamat peta perkiraan — **jangan dipakai untuk flash** sebelum diverifikasi
   terhadap BIN asli hasil baca ECU.
2. Klik **Baca Flash ECU → .bin** dan simpan sebagai backup.
3. Cocokkan checksum BIN asli lewat **Tools → Database Checksum Honda**.
4. Baru edit & flash setelah pembacaan penuh dan checksum terverifikasi.
