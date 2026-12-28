"""Antarmuka desktop HondaRemapStudio (tkinter, tanpa dependensi GUI eksternal)."""

from __future__ import annotations

import json
import logging
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Callable

from .checksum import ALGORITHMS, find_checksum_entry, load_checksum_database
from .definitions import Definition, TableDef, load_definition, safe_filename
from .flasher import CONFIRM_WORD, MIN_BATTERY_V, FlashSession
from .d2xx import D2xxTransport
from .protocol import (
    ECUSTATE,
    FtdiTransport,
    HondaECU,
    MockEcuTransport,
    SerialTransport,
    Transport,
)
from .rom import RomDocument

ROOT = Path(__file__).resolve().parent.parent
WORKSPACE = ROOT.parent


def fmt(v: float) -> str:
    if abs(v - round(v)) < 1e-6:
        return str(int(round(v)))
    return f"{v:.3f}".rstrip("0").rstrip(".")


def heat_color(t: float) -> tuple[str, str]:
    """Gradasi biru -> hijau -> merah; return (background, foreground)."""
    stops = [
        (0.00, (48, 96, 200)),
        (0.25, (52, 180, 205)),
        (0.50, (110, 200, 110)),
        (0.75, (238, 205, 75)),
        (1.00, (225, 78, 78)),
    ]
    t = max(0.0, min(1.0, t))
    for (p0, c0), (p1, c1) in zip(stops, stops[1:]):
        if p0 <= t <= p1:
            f = (t - p0) / (p1 - p0)
            rgb = tuple(int(c0[i] + (c1[i] - c0[i]) * f) for i in range(3))
            lum = 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]
            return ("#%02x%02x%02x" % rgb, "#ffffff" if lum < 145 else "#111111")
    return ("#e14e4e", "#ffffff")


def available_ports() -> list[str]:
    try:
        from serial.tools import list_ports
        return [p.device for p in list_ports.comports()]
    except Exception:
        return []


class FlashDialog(tk.Toplevel):
    """Dialog konfirmasi berlapis sebelum menulis flash ke ECU."""

    def __init__(self, parent: "App", defn: Definition, rom: RomDocument,
                 mock_mode: bool, has_backup: bool):
        super().__init__(parent)
        self.parent = parent
        self.title("Konfirmasi Flash ECU — Periksa Kelayakan")
        self.geometry("560x470")
        self.transient(parent)
        self.grab_set()
        self.result: dict | None = None

        ttk.Label(self, text="PERINGATAN: Flash yang salah dapat merusak ECU (brick).",
                  foreground="#b71c1c", font=("Segoe UI", 10, "bold")).pack(anchor="w", padx=14, pady=(14, 4))
        ttk.Label(self, text=f"Definisi: {defn.name}   |   ROM: {rom.size} byte   |   "
                             f"Checksum: {defn.checksum.algorithm} @ 0x{defn.checksum.offset:04X}",
                  wraplength=520).pack(anchor="w", padx=14, pady=(0, 10))

        box = ttk.LabelFrame(self, text="Checklist Wajib", padding=10)
        box.pack(fill="x", padx=14)
        self.checks: dict[str, tk.BooleanVar] = {}
        items = [
            ("backup", "Backup BIN asli sudah tersimpan", has_backup),
            ("battery", "Tegangan baterai >= 12.5V dan catu stabil (disarankan 2.5A bench supply)", True),
            ("definition", "Definisi / XDF sesuai dengan ROM ID motor ini", True),
            ("wiring", "Wiring K-Line, ground, dan +12V sudah dikonfirmasi benar", True),
            ("risk", "Saya memahami risiko kerusakan ECU dan garansi", False),
        ]
        for key, text, default in items:
            var = tk.BooleanVar(value=default)
            self.checks[key] = var
            ttk.Checkbutton(box, text=text, variable=var).pack(anchor="w", pady=3)

        frm = ttk.LabelFrame(self, text="Konfirmasi", padding=10)
        frm.pack(fill="x", padx=14, pady=10)
        ttk.Label(frm, text=f"Ketik {CONFIRM_WORD} untuk mengaktifkan tombol flash:").pack(anchor="w")
        self.confirm = ttk.Entry(frm, width=20)
        self.confirm.pack(anchor="w", pady=6)
        self.confirm.bind("<KeyRelease>", self._update_state)
        self.dry_var = tk.BooleanVar(value=mock_mode)
        ttk.Checkbutton(frm, text="Dry-run (simulasi urutan tanpa menulis ke ECU)",
                        variable=self.dry_var).pack(anchor="w")

        self.battery = tk.StringVar(value=str(parent.battery_var.get()))
        row = ttk.Frame(frm)
        row.pack(anchor="w", pady=6)
        ttk.Label(row, text="Tegangan baterai (V):").pack(side="left")
        ttk.Entry(row, textvariable=self.battery, width=8).pack(side="left", padx=6)

        btns = ttk.Frame(self)
        btns.pack(fill="x", padx=14, pady=10)
        ttk.Button(btns, text="Batal", command=self.destroy).pack(side="right", padx=6)
        self.ok_btn = ttk.Button(btns, text="JALANKAN FLASH", command=self._submit, state="disabled")
        self.ok_btn.pack(side="right")
        self._update_state()

    def _update_state(self, *_args) -> None:
        all_checked = all(v.get() for v in self.checks.values())
        word_ok = self.confirm.get().strip().upper() == CONFIRM_WORD
        self.ok_btn.configure(state="normal" if (all_checked and word_ok) else "disabled")

    def _submit(self) -> None:
        self.result = {
            "battery": float(self.battery.get() or 0),
            "confirm": self.confirm.get(),
            "dry_run": self.dry_var.get(),
        }
        self.destroy()


class ChecksumDbDialog(tk.Toplevel):
    """Pencarian alamat checksum berdasarkan katalog ROM Honda (HondaECU-1)."""

    def __init__(self, parent: "App"):
        super().__init__(parent)
        self.parent = parent
        self.title("Database Checksum Honda Keihin")
        self.geometry("780x460")
        self.transient(parent)
        self.entries = load_checksum_database(ROOT / "definitions" / "checksum_database.json")

        top = ttk.Frame(self, padding=8)
        top.pack(fill="x")
        ttk.Label(top, text="Cari model / kode Keihin:").pack(side="left")
        self.search = tk.StringVar()
        ent = ttk.Entry(top, textvariable=self.search, width=32)
        ent.pack(side="left", padx=6)
        ent.bind("<KeyRelease>", lambda _e: self._refresh())
        ttk.Button(top, text="Pakai entri terpilih", command=self._apply).pack(side="right")

        cols = ("model", "year", "pn", "checksum_offset", "algorithm", "cpu")
        self.tree = ttk.Treeview(self, columns=cols, show="headings", selectmode="browse")
        for c, label, w in zip(cols, ("Model", "Tahun", "Kode Keihin", "Offset", "Algoritma", "CPU"),
                               (130, 90, 175, 100, 120, 70)):
            self.tree.heading(c, text=label)
            self.tree.column(c, width=w)
        self.tree.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        ttk.Label(self, text="Catatan: verifikasi offset & algoritma dengan BIN standar hasil baca ECU Anda.",
                  foreground="#8a5a00").pack(anchor="w", padx=10, pady=(0, 8))
        self._refresh()

    def _refresh(self) -> None:
        self.tree.delete(*self.tree.get_children())
        q = self.search.get().strip().lower()
        for e in self.entries:
            blob = " ".join(str(e.get(k, "")) for k in ("model", "pn", "year")).lower()
            if q and q not in blob:
                continue
            self.tree.insert("", "end", values=tuple(e.get(k, "") for k in
                                                     ("model", "year", "pn", "checksum_offset", "algorithm", "cpu")))

    def _apply(self) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        vals = self.tree.item(sel[0], "values")
        offset = int(vals[3], 0)
        alg = vals[4] or "honda8"
        self.parent.definition.checksum.offset = offset
        self.parent.definition.checksum.algorithm = alg
        self.parent.definition.checksum.size = 1 if alg == "honda8" else 2
        self.parent.definition.checksum.note = f"Dipilih dari database: {vals[0]} ({vals[2]}) — VERIFIKASI!"
        self.parent.refresh_status()
        self.parent.log(f"Checksum diubah ke {alg} @ 0x{offset:04X} ({vals[0]} / {vals[2]})", "WARN")
        self.destroy()


class App(tk.Tk):
    def __init__(self, mode: str | None = None, port: str | None = None,
                 baud: int | None = None, definition: str | None = None,
                 bin_path: str | None = None):
        super().__init__()
        self.title("HondaRemapStudio — Remap ECU Honda PGM-FI")
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        self.geometry(f"{min(1280, sw - 20)}x{min(820, sh - 70)}+0+0")
        self.minsize(960, 560)
        try:
            self.tk.call("ttk::style", "theme", "use", "clam")
        except tk.TclError:
            pass

        self.q: queue.Queue = queue.Queue()
        self.ecu: HondaECU | None = None
        self.transport: Transport | None = None
        self.mock: MockEcuTransport | None = None
        self.session: FlashSession | None = None
        self.busy = False
        self.hardware_supported = True
        self.heatmap_on = True
        self.active_table: TableDef | None = None
        self.cells: list[list[tk.Entry]] = []
        self.definition: Definition | None = None
        self.rom: RomDocument | None = None
        self.trace_path: Path | None = None

        self.mode_var = tk.StringVar(value="SIMULASI (tanpa hardware)")
        self.port_var = tk.StringVar(value="")
        self.baud_var = tk.StringVar(value="10400")
        self.init_var = tk.StringVar(value="honda_kline")
        self.battery_var = tk.StringVar(value="13.2")
        self.read_size_var = tk.StringVar(value="65536")
        self.search_var = tk.StringVar()
        self.scale_var = tk.StringVar(value="105")
        self.checksum_var = tk.StringVar(value="-")
        self.diff_var = tk.StringVar(value="-")
        self.state_var = tk.StringVar(value="Tidak terhubung")
        self.progress_var = tk.DoubleVar(value=0)

        self._build_menu()
        self._build_layout()
        self._load_startup()
        # Muat BIN dulu agar ukuran ROM cocok sebelum tabel definisi dirender
        if bin_path:
            self.load_bin(bin_path)
        if definition:
            self.load_definition_file(definition)
        if port:
            self.port_var.set(port)
        if baud:
            self.baud_var.set(str(baud))
        if mode:
            labels = {"sim": "SIMULASI (tanpa hardware)",
                      "kline": "K-LINE (USB-Serial)",
                      "ftdi": "FTDI Bitbang"}
            if mode in labels:
                self.mode_var.set(labels[mode])
                self._on_mode_change()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(100, self._poll_queue)

    # ------------------------------------------------------------------
    # Konstruksi UI
    # ------------------------------------------------------------------

    def _build_menu(self) -> None:
        menubar = tk.Menu(self)
        f = tk.Menu(menubar, tearoff=0)
        f.add_command(label="Buka Definisi (.json / .xdf)...", command=self.choose_definition)
        f.add_command(label="Buka BIN (.bin)...", command=self.choose_bin)
        f.add_command(label="Buat Backup BIN", command=self.make_backup)
        f.add_separator()
        f.add_command(label="Simpan BIN Hasil Edit...", command=self.save_bin)
        f.add_separator()
        f.add_command(label="Keluar", command=self._on_close)
        menubar.add_cascade(label="File", menu=f)

        t = tk.Menu(menubar, tearoff=0)
        t.add_command(label="Database Checksum Honda...", command=self.show_checksum_db)
        t.add_command(label="Buat BIN Demo...", command=self.generate_demo_bin)
        t.add_command(label="Aktifkan Trace Protokol...", command=self.choose_trace)
        menubar.add_cascade(label="Tools", menu=t)

        h = tk.Menu(menubar, tearoff=0)
        h.add_command(label="Panduan & Keselamatan", command=self.show_help)
        h.add_command(label="Cek Wiring K-Line (untuk DTC)", command=self.show_wiring_help)
        menubar.add_cascade(label="Bantuan", menu=h)
        self.config(menu=menubar)

    def _build_layout(self) -> None:
        head = ttk.Frame(self, padding=(10, 6))
        head.pack(fill="x")
        ttk.Label(head, text="HondaRemapStudio", font=("Segoe UI", 15, "bold")).pack(side="left")
        ttk.Label(head, text="  |  Engine: file-definisi (JSON / TunerPro XDF)  |  K-Line Honda PGM-FI",
                  foreground="#555").pack(side="left")
        self.mode_badge = ttk.Label(head, text="MODE SIMULASI", foreground="#0d6efd",
                                    font=("Segoe UI", 9, "bold"))
        self.mode_badge.pack(side="right")

        paned = ttk.PanedWindow(self, orient="horizontal")

        # -- Panel kiri: daftar tabel + status -----------------------------
        left = ttk.Frame(paned, width=270)
        paned.add(left, weight=0)
        ttk.Label(left, text="Peta / Tabel", font=("Segoe UI", 10, "bold")).pack(anchor="w", padx=6, pady=(6, 2))
        s = ttk.Entry(left, textvariable=self.search_var)
        s.pack(fill="x", padx=6)
        s.bind("<KeyRelease>", lambda _e: self.populate_tables())
        self.table_tree = ttk.Treeview(left, show="tree", selectmode="browse")
        self.table_tree.pack(fill="both", expand=True, padx=6, pady=4)
        self.table_tree.bind("<<TreeviewSelect>>", self._on_table_select)
        info = ttk.LabelFrame(left, text="Info Tabel", padding=6)
        info.pack(fill="x", padx=6, pady=(2, 6))
        self.table_info = ttk.Label(info, text="Pilih tabel", wraplength=240, justify="left")
        self.table_info.pack(anchor="w")

        # -- Panel tengah: editor peta ------------------------------------
        center = ttk.Frame(paned)
        paned.add(center, weight=1)
        self.editor_head = ttk.Frame(center, padding=(8, 6))
        self.editor_head.pack(fill="x")
        self.editor_title = ttk.Label(self.editor_head, text="Editor Peta",
                                      font=("Segoe UI", 12, "bold"))
        self.editor_title.pack(side="left")
        self.checksum_var.set("-")
        self.checksum_label = ttk.Label(self.editor_head, textvariable=self.checksum_var)
        self.checksum_label.pack(side="right", padx=6)
        ttk.Label(self.editor_head, textvariable=self.diff_var).pack(side="right", padx=6)

        tools = ttk.Frame(center, padding=(8, 0))
        tools.pack(fill="x")
        for label, cmd in (
            ("Undo", self.undo), ("Redo", self.redo), ("Reset", self.reset_table),
            ("Haluskan", self.smooth_table), ("Heatmap", self.toggle_heatmap),
        ):
            ttk.Button(tools, text=label, command=cmd, width=9).pack(side="left", padx=1, pady=4)
        ttk.Label(tools, text=" Skala %:").pack(side="left", padx=(6, 2))
        ttk.Entry(tools, textvariable=self.scale_var, width=6).pack(side="left")
        ttk.Button(tools, text="×", command=self.apply_scale_mul, width=3).pack(side="left", padx=1)
        ttk.Button(tools, text="+", command=self.apply_scale_add, width=3).pack(side="left", padx=1)

        self.grid_scroll_x = ttk.Scrollbar(center, orient="horizontal")
        self.grid_scroll_y = ttk.Scrollbar(center, orient="vertical")
        self.grid_canvas = tk.Canvas(center, highlightthickness=0,
                                     xscrollcommand=self.grid_scroll_x.set,
                                     yscrollcommand=self.grid_scroll_y.set)
        self.grid_scroll_x.configure(command=self.grid_canvas.xview)
        self.grid_scroll_y.configure(command=self.grid_canvas.yview)
        self.grid_scroll_x.pack(side="bottom", fill="x")
        self.grid_scroll_y.pack(side="right", fill="y")
        self.grid_canvas.pack(side="left", fill="both", expand=True)
        self.grid_frame = ttk.Frame(self.grid_canvas)
        self.grid_canvas.create_window((0, 0), window=self.grid_frame, anchor="nw")
        self.grid_frame.bind("<Configure>", lambda _e: self.grid_canvas.configure(
            scrollregion=self.grid_canvas.bbox("all")))

        # -- Panel kanan: koneksi hardware & flash -------------------------
        right = ttk.Frame(paned, width=310)
        paned.add(right, weight=0)
        conn = ttk.LabelFrame(right, text="Koneksi ECU", padding=6)
        conn.pack(fill="x", padx=6, pady=4)
        ttk.Label(conn, text="Mode:").pack(anchor="w")
        mode_cb = ttk.Combobox(conn, textvariable=self.mode_var, state="readonly",
                               values=["SIMULASI (tanpa hardware)", "K-LINE (USB-Serial)",
                                       "FTDI D2XX (bitbang HondaECU)", "FTDI Bitbang (pylibftdi)"])
        mode_cb.pack(fill="x", pady=(2, 4))
        mode_cb.bind("<<ComboboxSelected>>", self._on_mode_change)

        row = ttk.Frame(conn)
        row.pack(fill="x")
        ttk.Label(row, text="Port:").pack(side="left")
        self.port_cb = ttk.Combobox(row, textvariable=self.port_var, width=14)
        self.port_cb.pack(side="left", padx=4)
        ttk.Button(row, text="↻", width=3, command=self.refresh_ports).pack(side="left")
        self.refresh_ports()

        row2 = ttk.Frame(conn)
        row2.pack(fill="x", pady=2)
        ttk.Label(row2, text="Baud:").pack(side="left")
        ttk.Entry(row2, textvariable=self.baud_var, width=8).pack(side="left", padx=4)
        ttk.Label(row2, text="Init:").pack(side="left")
        ttk.Combobox(row2, textvariable=self.init_var, width=13, state="readonly",
                     values=["honda_kline", "fast_init", "none"]).pack(side="left")

        btns = ttk.Frame(conn)
        btns.pack(fill="x", pady=2)
        self.connect_btn = ttk.Button(btns, text="Hubungkan", command=self.connect_ecu)
        self.connect_btn.pack(side="left", fill="x", expand=True, padx=(0, 3))
        ttk.Button(btns, text="Probe ECU", command=self.probe_ecu, width=10).pack(side="left")

        ttk.Label(conn, textvariable=self.state_var, foreground="#0d6efd").pack(anchor="w", pady=(2, 1))
        ttk.Progressbar(conn, variable=self.progress_var, maximum=100).pack(fill="x", pady=2)

        ops = ttk.LabelFrame(right, text="Baca / Flash", padding=6)
        ops.pack(fill="x", padx=6, pady=(0, 4))
        row3 = ttk.Frame(ops)
        row3.pack(fill="x")
        ttk.Label(row3, text="Ukuran baca (byte):").pack(side="left")
        ttk.Entry(row3, textvariable=self.read_size_var, width=10).pack(side="left", padx=4)
        self.read_btn = ttk.Button(ops, text="Baca Flash ECU → .bin", command=self.read_ecu)
        self.read_btn.pack(fill="x", pady=2)
        ttk.Button(ops, text="Baca DTC / Trouble Codes", command=self.read_dtc).pack(fill="x", pady=1)
        row4 = ttk.Frame(ops)
        row4.pack(fill="x", pady=2)
        ttk.Label(row4, text="Baterai (V):").pack(side="left")
        ttk.Entry(row4, textvariable=self.battery_var, width=7).pack(side="left", padx=4)
        ttk.Button(ops, text="Buat Backup BIN", command=self.make_backup).pack(fill="x", pady=1)
        ttk.Button(ops, text="Siapkan File .bin Siap Flash", command=self.save_bin).pack(fill="x", pady=1)
        self.flash_btn = ttk.Button(ops, text="FLASH KE ECU...", command=self.start_flash,
                                    style="Danger.TButton")
        self.flash_btn.pack(fill="x", pady=(4, 0))
        try:
            style = ttk.Style()
            style.configure("Danger.TButton", foreground="#b71c1c", font=("Segoe UI", 10, "bold"))
        except tk.TclError:
            pass

        # -- Log bawah -----------------------------------------------------
        log_frame = ttk.LabelFrame(self, text="Log Aktivitas", padding=4)
        log_frame.pack(side="bottom", fill="x", padx=6, pady=(0, 6))
        self.log_text = tk.Text(log_frame, height=3, wrap="word", font=("Consolas", 9))
        self.log_text.pack(side="left", fill="x", expand=True)
        ttk.Button(log_frame, text="Bersihkan", command=lambda: self.log_text.delete("1.0", "end"),
                   width=10).pack(side="right", padx=4)
        # Paned di-pack terakhir sehingga panel log mendapat tinggi tetapnya dulu
        paned.pack(fill="both", expand=True, padx=6, pady=(0, 4))

    # ------------------------------------------------------------------
    # Inisialisasi & status
    # ------------------------------------------------------------------

    def _load_startup(self) -> None:
        defn_path = ROOT / "definitions" / "demo_generic_keihin.json"
        demo_rom = ROOT / "samples" / "demo_stock.bin"
        try:
            self.definition = load_definition(defn_path)
            if demo_rom.is_file():
                data = demo_rom.read_bytes()
            else:
                import subprocess, sys
                subprocess.run([sys.executable, str(ROOT / "samples" / "make_demo_rom.py")],
                               check=True, capture_output=True)
                data = demo_rom.read_bytes()
            self.rom = RomDocument(data, self.definition, demo_rom)
            self._activate_session(mock=True)
            self.populate_tables()
            self._select_default_table()
            self.log("Aplikasi siap. Definisi DEMO & BIN simulasi dimuat otomatis.", "INFO")
            self.log("Untuk motor asli: muat file .XDF sesuai ROM ID, lalu Baca Flash ECU → backup.", "WARN")
        except Exception as exc:
            self.log(f"Gagal memuat startup: {exc}", "ERROR")

    def _activate_session(self, mock: bool = False) -> None:
        if self.rom is None or self.definition is None:
            return
        if mock:
            self.mock = MockEcuTransport(self.rom.original)
            self.transport = self.mock
        else:
            self.mock = None
            mode = self.mode_var.get()
            baud = int(self.baud_var.get() or 10400)
            if mode.startswith("FTDI D2XX"):
                self.transport = D2xxTransport(index=0, baud=baud)
            elif mode.startswith("FTDI Bitbang"):
                self.transport = FtdiTransport("", baud)
            else:
                self.transport = SerialTransport(self.port_var.get(), baud,
                                                 init_mode=self.init_var.get())
        self.ecu = HondaECU(self.transport, self.definition.protocol,
                            trace=lambda d, h: self._trace_line(d, h))
        if self.trace_path:
            self.ecu.enable_trace(str(self.trace_path))
        self.session = FlashSession(self.ecu, self.rom, self.definition,
                                    backup_dir=ROOT / "backups")
        self.refresh_status()

    def refresh_status(self) -> None:
        if self.rom is None or self.definition is None:
            return
        # Pengaman: ECU dengan protokol/checksum belum dikenal TIDAK boleh di-read/flash
        d = self.definition
        self.hardware_supported = not (
            d.checksum.algorithm == "unknown"
            or d.protocol.write_command.startswith("shindengen")
            or d.protocol.read_command.startswith("shindengen")
        )
        state = "normal" if self.hardware_supported else "disabled"
        self.flash_btn.configure(state=state)
        self.read_btn.configure(state=state)
        if not self.hardware_supported and self.mock is not None:
            self.log(f"MODE EDIT OFFLINE: {d.name} — tabel & checksum aktif, tetapi "
                     "Baca Flash & FLASH KE ECU DINONAKTIFKAN (protokol flash "
                     "Shindengen V850 belum diimplementasikan).", "WARN")

        cs = self.rom.checksum_status()
        if cs and cs.algorithm == "unknown":
            self.checksum_var.set("[BELUM DIKETAHUI] checksum ECU ini")
            color = "#8a5a00"
        elif cs:
            if cs.valid:
                short = f"[VALID] {cs.algorithm} @ 0x{cs.offset:04X}"
                color = "#2e7d32"
            else:
                short = (f"[TIDAK VALID] {cs.algorithm} @ 0x{cs.offset:04X} "
                         f"(0x{cs.stored:X}→0x{cs.calculated:X})")
                color = "#b71c1c"
            self.checksum_var.set(short)
        else:
            self.checksum_var.set("Checksum: -")
            color = "#555555"
        self.checksum_label.configure(foreground=color)
        n = self.rom.changed_count()
        self.diff_var.set(f"Perubahan: {n} byte" if n else "Belum ada perubahan")
        self.mode_badge.configure(text="MODE SIMULASI" if self.mock else "MODE HARDWARE",
                                  foreground="#0d6efd" if self.mock else "#d84315")
        if self.active_table is not None:
            self._populate_grid()

    def log(self, msg: str, level: str = "INFO") -> None:
        self.q.put(("log", msg, level))

    def _trace_line(self, direction: str, hexstr: str) -> None:
        self.q.put(("trace", direction, hexstr))

    def _on_close(self) -> None:
        if self.ecu:
            try:
                self.ecu.close()
            except Exception:
                pass
        self.destroy()

    def _poll_queue(self) -> None:
        try:
            while True:
                item = self.q.get_nowait()
                kind = item[0]
                if kind == "log":
                    _, msg, level = item
                    tag = {"INFO": "#111111", "WARN": "#8a5a00", "ERROR": "#b71c1c"}.get(level, "#111111")
                    self.log_text.insert("end", f"[{level}] {msg}\n")
                    line = self.log_text.index("end-2l")
                    self.log_text.tag_add(level, line, "end-1l")
                    self.log_text.tag_config(level, foreground=tag)
                    self.log_text.see("end")
                elif kind == "trace":
                    _, d, h = item
                    self.log_text.insert("end", f"  {d}: {h}\n")
                    self.log_text.see("end")
                elif kind == "progress":
                    _, pct, label = item
                    self.progress_var.set(pct)
                    self.state_var.set(label)
                elif kind == "load_bin":
                    _, path = item
                    self.load_bin(path)
                elif kind == "done":
                    _, ok, payload = item
                    self.busy = False
                    self.progress_var.set(100 if ok else 0)
                    self.connect_btn.configure(state="normal")
                    self.flash_btn.configure(state="normal")
                    if payload:
                        self.log(payload, "INFO" if ok else "ERROR")
        except queue.Empty:
            pass
        self.after(100, self._poll_queue)

    def _run_worker(self, fn: Callable[[], tuple[bool, str]]) -> None:
        if self.busy:
            return
        self.busy = True
        self.connect_btn.configure(state="disabled")
        self.flash_btn.configure(state="disabled")
        self.progress_var.set(0)

        def wrapper() -> None:
            try:
                ok, msg = fn()
            except Exception as exc:
                ok, msg = False, f"{type(exc).__name__}: {exc}"
            self.q.put(("done", ok, msg))

        threading.Thread(target=wrapper, daemon=True).start()

    # ------------------------------------------------------------------
    # File / definisi
    # ------------------------------------------------------------------

    def refresh_ports(self) -> None:
        ports = available_ports()
        self.port_cb["values"] = ports
        if ports and not self.port_var.get():
            self.port_var.set(ports[0])

    def _on_mode_change(self, *_args) -> None:
        mock = self.mode_var.get().startswith("SIMULASI")
        self.port_cb.configure(state="disabled" if mock else "normal")
        self._activate_session(mock=mock)
        self.log(f"Mode diubah: {self.mode_var.get()}", "INFO")

    def choose_definition(self) -> None:
        path = filedialog.askopenfilename(
            title="Pilih Definisi ECU",
            filetypes=[("Definisi ECU", "*.xdf *.json"), ("TunerPro XDF", "*.xdf"),
                       ("JSON", "*.json"), ("Semua", "*.*")],
            initialdir=str(ROOT / "definitions"),
        )
        if path:
            self.load_definition_file(path)

    def load_definition_file(self, path: str | Path) -> None:
        try:
            defn = load_definition(path)
            self.definition = defn
            if self.rom is not None:
                self.rom.definition = defn
                if defn.rom_size and len(self.rom.data) != defn.rom_size:
                    self.log(f"PERINGATAN: ukuran BIN {len(self.rom.data)} byte ≠ definisi "
                             f"{defn.rom_size} byte", "WARN")
            self.active_table = None
            self._activate_session(mock=self.mock is not None)
            self.populate_tables()
            self._select_default_table()
            if not self.active_table:
                self._clear_editor("Definisi referensi / read-only: belum ada tabel "
                                   "terverifikasi untuk ECU ini.\n" + defn.notes[:160])
            cats = {t.category or "Umum" for t in defn.tables}
            self.log(f"Definisi dimuat: {defn.name} ({len(defn.tables)} tabel, "
                     f"{len(cats)} kategori) dari {path}")
        except Exception as exc:
            messagebox.showerror("Gagal memuat definisi", str(exc))
            self.log(f"Gagal memuat definisi: {exc}", "ERROR")

    def choose_bin(self) -> None:
        path = filedialog.askopenfilename(title="Buka File BIN ECU",
                                          filetypes=[("BIN ECU", "*.bin *.rom *.bin_*"),
                                                     ("Semua", "*.*")])
        if path:
            self.load_bin(path)

    def load_bin(self, path: str | Path) -> None:
        try:
            self.rom = RomDocument(Path(path).read_bytes(), self.definition, path)
            self._activate_session(mock=self.mock is not None)
            self.populate_tables()
            self.refresh_status()
            self.log(f"BIN dimuat: {path} ({self.rom.size} byte, {self.rom.changed_count()} perubahan)")
        except Exception as exc:
            messagebox.showerror("Gagal memuat BIN", str(exc))

    def save_bin(self) -> None:
        if self.rom is None:
            return
        default = f"{safe_filename(self.definition.name if self.definition else 'ecu')}_tuned.bin"
        path = filedialog.asksaveasfilename(title="Simpan BIN Hasil Edit", initialfile=default,
                                            defaultextension=".bin", filetypes=[("BIN", "*.bin")])
        if not path:
            return
        try:
            cs = self.rom.export(path, fix_checksum=True)
            self.log(f"Disimpan: {path} — {cs}")
            if cs and not cs.valid:
                messagebox.showwarning("Checksum", str(cs))
        except Exception as exc:
            messagebox.showerror("Gagal menyimpan", str(exc))

    def make_backup(self) -> None:
        if self.session is None or self.rom is None:
            return
        try:
            p = self.session.make_backup()
            self.log(f"Backup siap: {p}")
            messagebox.showinfo("Backup", f"Backup BIN asli tersimpan:\n{p}")
        except Exception as exc:
            messagebox.showerror("Gagal backup", str(exc))

    def generate_demo_bin(self) -> None:
        path = filedialog.asksaveasfilename(title="Buat BIN Demo",
                                            initialfile="demo_stock.bin", defaultextension=".bin",
                                            filetypes=[("BIN", "*.bin")])
        if not path:
            return
        try:
            import subprocess, sys
            self.log("Membuat BIN demo...")
            subprocess.run([sys.executable, str(ROOT / "samples" / "make_demo_rom.py")], check=True)
            data = (ROOT / "samples" / "demo_stock.bin").read_bytes()
            Path(path).write_bytes(data)
            self.log(f"BIN demo disimpan ke {path}")
        except Exception as exc:
            messagebox.showerror("Gagal", str(exc))

    def choose_trace(self) -> None:
        path = filedialog.asksaveasfilename(title="Simpan Trace Protokol",
                                            initialfile="kline_trace.txt", defaultextension=".txt")
        if path and self.ecu:
            self.trace_path = Path(path)
            try:
                self.ecu.enable_trace(str(self.trace_path))
                self.log(f"Trace protokol aktif: {path}")
            except Exception as exc:
                self.log(f"Gagal membuka trace: {exc}", "ERROR")

    def show_checksum_db(self) -> None:
        ChecksumDbDialog(self)

    def show_wiring_help(self) -> None:
        messagebox.showinfo(
            "Cek Wiring K-Line — agar ECU merespons & DTC terbaca",
            "Gejala 'hanya ECHO, tanpa respons ECU' berarti jalur fisik belum tembus.\n\n"
            "Ukur dengan multimeter (kunci ON, mesin OFF, aki ≥ 12.5 V):\n"
            "1. Pin +12V DLC vs negatif aki  → ±12 V\n"
            "2. Pin GND DLC vs negatif aki    → < 1 Ω\n"
            "3. Pin K-Line (kabel modul dilepas) vs GND → biasanya 8–12 V\n"
            "4. Kontinuitas kabel K-Line modul → pin DLC → < 1 Ω\n"
            "5. Modul K-Line harus berdaya +12V dari DLC\n\n"
            "Penting: FTDI USB-TTL 3,3/5 V biasa TIDAK bisa langsung ke K-Line; "
            "butuh transceiver K-Line dengan pull-up +12V (L9637D/MC33290).\n"
            "Rincian: HondaRemapStudio/docs/WIRING_CHECK.md",
        )

    def show_help(self) -> None:
        messagebox.showinfo(
            "Panduan Singkat & Keselamatan",
            "1. Muat file definisi (.XDF TunerPro / .json) yang sesuai ROM ID motor.\n"
            "2. Hubungkan kabel K-Line (USB-Serial/FTDI) dan pastikan catu 12V stabil (>=12.5V).\n"
            "3. Klik 'Baca Flash ECU' untuk membuat backup .bin dari ECU asli.\n"
            "4. Edit peta (fuel/ignition), perbaiki/checksum otomatis saat simpan.\n"
            "5. Klik 'Buat Backup BIN', lalu 'FLASH KE ECU' dan ikuti checklist.\n\n"
            "MODE SIMULASI dipakai untuk latihan tanpa hardware. Protokol flash\n"
            "diditurunkan dari HondaECU-1/eculib (ECU Keihin M16C) dan harus\n"
            "diverifikasi pada bench harness sebelum dipakai ke kendaraan.\n\n"
            "RISIKO: konfigurasi/wiring/checksum yang salah dapat merusak ECU.",
        )

    # ------------------------------------------------------------------
    # Editor tabel
    # ------------------------------------------------------------------

    def populate_tables(self) -> None:
        self.table_tree.delete(*self.table_tree.get_children())
        if self.definition is None:
            return
        q = self.search_var.get().strip().lower()
        groups: dict[str, list[TableDef]] = {}
        for t in self.definition.tables:
            if q and q not in f"{t.title} {t.category} {t.name}".lower():
                continue
            groups.setdefault(t.category or "Umum", []).append(t)
        for cat in sorted(groups):
            node = self.table_tree.insert("", "end", text=cat, open=True)
            for t in groups[cat]:
                label = t.title if len(t.title) <= 30 else t.title[:29] + "…"
                self.table_tree.insert(node, "end", text=f"{label} [{t.rows}x{t.cols}]",
                                       values=(t.name,))

    def _clear_editor(self, reason: str = "Pilih tabel untuk mulai mengedit") -> None:
        for w in self.grid_frame.winfo_children():
            w.destroy()
        self.cells = []
        self.active_table = None
        self.editor_title.configure(text="Editor Peta")
        self.table_info.configure(text=reason, wraplength=240, justify="left")

    def _select_default_table(self) -> None:
        if self.definition is None or not self.definition.tables:
            self._clear_editor("Definisi ini belum memiliki tabel terverifikasi.\n"
                               + (self.definition.notes[:180] if self.definition else ""))
            return
        target = next((t for t in self.definition.tables if t.rows > 1 and t.cols > 1),
                      self.definition.tables[0])
        for cat in self.table_tree.get_children():
            for item in self.table_tree.get_children(cat):
                if self.table_tree.item(item, "values") == (target.name,):
                    self.table_tree.selection_set(item)
                    self._on_table_select()
                    return

    def _on_table_select(self, _event=None) -> None:
        sel = self.table_tree.selection()
        if not sel or self.definition is None:
            return
        name = self.table_tree.item(sel[0], "values")
        table = self.definition.find_table(name[0]) if name else None
        if table is None:
            return
        self.active_table = table
        a, b = table.byte_span()
        lines = [
            f"Alamat: 0x{a:04X}..0x{b - 1:04X}  ({table.element_bits}-bit)",
            f"Ukuran: {table.rows} baris × {table.cols} kolom",
            f"MATH: {table.equation}   Satuan: {table.units or '-'}",
        ]
        if table.min is not None or table.max is not None:
            lines.append(f"Rentang: {table.min} .. {table.max}")
        if table.description:
            lines.append(table.description)
        self.table_info.configure(text="\n".join(lines))
        self._build_grid(table)

    def _build_grid(self, table: TableDef) -> None:
        for w in self.grid_frame.winfo_children():
            w.destroy()
        self.cells = []
        self.editor_title.configure(text=table.title)
        xlabels = table.x_labels(self.rom.data) if self.rom else []
        ylabels = table.y_labels(self.rom.data) if self.rom else []

        ttk.Label(self.grid_frame, text="TPS / Y \\ RPM / X", font=("Segoe UI", 8, "bold"),
                  relief="ridge", padding=3).grid(row=0, column=0, sticky="nsew")
        for c in range(table.cols):
            lbl = fmt(xlabels[c]) if c < len(xlabels) else str(c)
            ttk.Label(self.grid_frame, text=lbl, font=("Segoe UI", 8),
                      relief="ridge", padding=3).grid(row=0, column=c + 1, sticky="nsew")
        for r in range(table.rows):
            lbl = fmt(ylabels[r]) if r < len(ylabels) else str(r)
            ttk.Label(self.grid_frame, text=lbl, font=("Segoe UI", 8),
                      relief="ridge", padding=3).grid(row=r + 1, column=0, sticky="nsew")
            row_entries = []
            for c in range(table.cols):
                e = tk.Entry(self.grid_frame, width=8, font=("Consolas", 9),
                             justify="center", relief="groove", bd=1)
                e.grid(row=r + 1, column=c + 1, sticky="nsew", padx=1, pady=1)
                e.bind("<FocusOut>", lambda _ev, rr=r, cc=c: self._commit_cell(rr, cc))
                e.bind("<Return>", lambda _ev, rr=r, cc=c: self._commit_cell(rr, cc, move_down=True))
                e.bind("<Escape>", lambda _ev, rr=r, cc=c: self._revert_cell(rr, cc))
                row_entries.append(e)
            self.cells.append(row_entries)
        self._populate_grid()

    def _populate_grid(self) -> None:
        table = self.active_table
        if table is None or self.rom is None or len(self.cells) != table.rows:
            return
        try:
            matrix = self.rom.read_table(table)
        except ValueError:
            # Definisi dimuat sebelum BIN yang cocok: tampilkan sel kosong
            matrix = [[0.0] * table.cols for _ in range(table.rows)]
        lo = min((min(row) for row in matrix), default=0.0)
        hi = max((max(row) for row in matrix), default=1.0)
        span = hi - lo or 1.0
        for r in range(table.rows):
            for c in range(table.cols):
                e = self.cells[r][c]
                val = matrix[r][c]
                e.delete(0, "end")
                e.insert(0, fmt(val))
                if self.heatmap_on:
                    bg, fg = heat_color((val - lo) / span)
                    e.configure(bg=bg, fg=fg)
                else:
                    e.configure(bg="white", fg="black")
                e.configure(readonlybackground="white")

    def _revert_cell(self, r: int, c: int) -> None:
        if self.active_table and self.rom:
            self.cells[r][c].delete(0, "end")
            self.cells[r][c].insert(0, fmt(self.rom.read_cell(self.active_table, r, c)))

    def _commit_cell(self, r: int, c: int, move_down: bool = False) -> None:
        table, rom = self.active_table, self.rom
        if table is None or rom is None or not (0 <= r < len(self.cells) and c < len(self.cells[r])):
            return
        e = self.cells[r][c]
        text = e.get().strip()
        if not text:
            self._revert_cell(r, c)
            return
        try:
            val = float(text.replace(",", "."))
        except ValueError:
            self.log(f"Nilai tidak valid: {text!r}", "WARN")
            self._revert_cell(r, c)
            return
        if table.min is not None and val < table.min:
            self.log(f"Nilai {val} di bawah batas {table.min} — dibatasi", "WARN")
            val = table.min
        if table.max is not None and val > table.max:
            self.log(f"Nilai {val} di atas batas {table.max} — dibatasi", "WARN")
            val = table.max
        try:
            raw, actual = rom.write_cell(table, r, c, val)
            if abs(actual - val) > max(0.01, abs(val) * 0.02):
                self.log(f"Sel ({r},{c}): nilai {val} terkuantisasi ke {fmt(actual)} "
                         f"(raw=0x{raw:02X})", "WARN")
            self.refresh_status()
            if move_down and r + 1 < table.rows:
                self.cells[r + 1][c].focus_set()
        except Exception as exc:
            self.log(f"Gagal menulis sel: {exc}", "ERROR")
            self._revert_cell(r, c)

    def undo(self) -> None:
        if self.rom and self.rom.undo():
            self.refresh_status()
            self.log("Undo diterapkan")

    def redo(self) -> None:
        if self.rom and self.rom.redo():
            self.refresh_status()
            self.log("Redo diterapkan")

    def reset_table(self) -> None:
        if self.active_table and self.rom:
            n = self.rom.reset_table(self.active_table)
            self.refresh_status()
            self.log(f"Tabel {self.active_table.title} dikembalikan ke nilai asli ({n} byte)")

    def smooth_table(self) -> None:
        if self.active_table and self.rom:
            n = self.rom.smooth_table(self.active_table, 0.5)
            self.refresh_status()
            self.log(f"Smoothing diterapkan pada {self.active_table.title} ({n} byte)")

    def toggle_heatmap(self) -> None:
        self.heatmap_on = not self.heatmap_on
        self._populate_grid()

    def apply_scale_mul(self) -> None:
        try:
            pct = float(self.scale_var.get())
            factor = pct / 100.0
            if not self.active_table or not self.rom:
                return
            n = self.rom.scale_table(self.active_table, factor)
            self.refresh_status()
            self.log(f"Skala ×{factor:.3f} diterapkan ({n} byte berubah)")
        except ValueError:
            self.log("Persentase skala tidak valid", "WARN")

    def apply_scale_add(self) -> None:
        try:
            pct = float(self.scale_var.get())
            factor = 1.0 + pct / 100.0
            if not self.active_table or not self.rom:
                return
            n = self.rom.scale_table(self.active_table, factor)
            self.refresh_status()
            self.log(f"Penyesuaian {pct:+.1f}% diterapkan ({n} byte berubah)")
        except ValueError:
            self.log("Persentase tidak valid", "WARN")

    # ------------------------------------------------------------------
    # Operasi hardware
    # ------------------------------------------------------------------

    def _require_conn(self) -> bool:
        if self.ecu is None:
            messagebox.showwarning("Belum terhubung", "Klik 'Hubungkan' terlebih dahulu.")
            return False
        return True

    def connect_ecu(self) -> None:
        if self.definition is None:
            return
        self._activate_session(mock=self.mode_var.get().startswith("SIMULASI"))
        assert self.ecu is not None
        self.log(f"Menghubungkan via {self.transport.name}...")

        def work() -> tuple[bool, str]:
            ok = self.ecu.connect(retries=3)
            if ok:
                started = self.ecu.diag()
                state = self.ecu.detect_ecu_state()
                self.q.put(("log", f"Wake/ping OK — Start comm: {'OK' if started else 'gagal'} "
                                   f"— state: {state.name}", "INFO"))
                return True, "ECU terhubung; klik 'Baca DTC / Trouble Codes' untuk membaca kode error"
            return False, ("Tidak ada respons dari ECU; cek kunci ON, pin K-Line/GND/+12V "
                           "dan transceiver K-Line 12V")
        self._run_worker(work)

    def probe_ecu(self) -> None:
        if not self._require_conn():
            return
        assert self.ecu is not None

        def work() -> tuple[bool, str]:
            state = self.ecu.detect_ecu_state()
            tables = self.ecu.probe_tables()
            return True, f"State: {state.name}, tabel terdeteksi: {list(tables)}"
        self._run_worker(work)

    def read_dtc(self) -> None:
        if not self._require_conn():
            return
        assert self.ecu is not None
        ecu = self.ecu

        def work() -> tuple[bool, str]:
            if not ecu.connect(retries=3):
                return False, ("Tidak ada respons ECU saat wake/ping. Periksa kunci ON, "
                               "pinout K-Line/GND/+12V, dan transceiver 12V.")
            if not ecu.diag():
                return False, "ECU tidak merespons Start Communication (72 05 00 F0 99)."
            ecm = ecu.send_command([0x72], [0x71, 0x00], retries=0)
            ecm_str = ecm[2].hex(" ") if ecm else "-"
            faults = ecu.get_faults()
            cur = faults["current"] or ["TIDAK ADA"]
            past = faults["past"] or ["TIDAK ADA"]
            self.q.put(("log", f"ECM ID (table 00): {ecm_str}", "INFO"))
            self.q.put(("log", "DTC aktif (0x74): " + "; ".join(cur), "INFO"))
            return True, "DTC lalu (0x73): " + "; ".join(past)
        self._run_worker(work)

    def read_ecu(self) -> None:
        if not self.hardware_supported:
            messagebox.showerror(
                "Protokol belum didukung",
                "ECU ini (Shindengen V850) belum memiliki protokol baca flash "
                "terverifikasi di aplikasi ini. Gunakan tool yang mendukung "
                "30400-K81H-N52 untuk mengambil BIN, lalu buka file tersebut di sini.",
            )
            return
        if not self._require_conn() or self.session is None or self.rom is None:
            return
        try:
            size = int(self.read_size_var.get() or len(self.rom.data))
        except ValueError:
            messagebox.showerror("Ukuran", "Ukuran baca harus angka")
            return
        default = f"{safe_filename(self.definition.name if self.definition else 'ecu')}_read.bin"
        path = filedialog.asksaveasfilename(title="Simpan Hasil Baca ECU", initialfile=default,
                                            defaultextension=".bin", filetypes=[("BIN", "*.bin")])
        if not path:
            return
        session = self.session
        self.log(f"Membaca {size} byte dari ECU → {path}")

        def work() -> tuple[bool, str]:
            out = session.read_from_ecu(
                path, size,
                progress=lambda p, label: self.q.put(("progress", p, f"Baca: {label}")),
            )
            self.q.put(("load_bin", str(out)))
            return True, f"Baca ECU selesai: {out}"
        self._run_worker(work)

    def start_flash(self) -> None:
        if not self.hardware_supported:
            messagebox.showerror(
                "Flash diblokir untuk ECU ini",
                "Perintah flash Keihin M16C TIDAK berlaku untuk Shindengen V850 "
                "(30400-K81H-N52). Mencoba flash dapat merusak ECU. Fitur flash "
                "dinonaktifkan sampai protokol & checksum V850 terverifikasi.",
            )
            return
        if not self._require_conn() or self.session is None or self.definition is None or self.rom is None:
            return
        dlg = FlashDialog(self, self.definition, self.rom,
                          mock_mode=self.mode_var.get().startswith("SIMULASI"),
                          has_backup=bool(self.session.last_backup and self.session.last_backup.is_file()))
        self.wait_window(dlg)
        if dlg.result is None:
            return
        opts = dlg.result
        pf = self.session.preflight(battery_voltage=opts["battery"],
                                    confirm_word=opts["confirm"],
                                    require_backup=not opts["dry_run"],
                                    mock=self.mock is not None)
        for w in pf.warnings:
            self.log(w, "WARN")
        if not pf.ok:
            for e in pf.errors:
                self.log(e, "ERROR")
            messagebox.showerror("Flash dibatalkan", "\n".join(pf.errors))
            return
        self.session.dry_run = opts["dry_run"]
        if not messagebox.askyesno(
            "Konfirmasi Terakhir",
            f"Flash {len(self.rom.data)} byte ke ECU via {self.transport.name}?\n"
            + ("(DRY-RUN: tidak menulis ke ECU)\n" if opts["dry_run"] else "")
            + "\nPastikan mesin dalam kondisi aman dan catu daya stabil.",
        ):
            return
        session = self.session

        def work() -> tuple[bool, str]:
            session.flash_to_ecu(
                progress=lambda p, label: self.q.put(("progress", p, label)),
                verify_readback=not opts["dry_run"],
            )
            session.save_log(ROOT / "backups" / "last_flash.log")
            return True, "Flash selesai dan diverifikasi" if not opts["dry_run"] else "Dry-run selesai"
        self._run_worker(work)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    app = App()
    app.mainloop()


if __name__ == "__main__":
    main()
