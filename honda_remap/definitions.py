"""Pemuat file definisi ECU (native JSON & TunerPro .XDF).

Format definisi dipisahkan dari kode agar satu aplikasi bisa menangani
banyak generasi ECU Honda PGM-FI/Keihin tanpa hardcode alamat map.

Referensi struktur XDF: TunerPro XDF 1.60/1.70 dan file .xdf pada
HondaECU-1/xdfs serta motostudio.ctar.tech/configs/honda.
"""

from __future__ import annotations

import ast
import json
import math
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

# ---------------------------------------------------------------------------
# Evaluator ekspresi matematika aman (tanpa eval/exec)
# ---------------------------------------------------------------------------

_ALLOWED_FUNCS: dict[str, Callable[..., float]] = {
    "abs": abs,
    "min": min,
    "max": max,
    "round": round,
    "int": int,
    "float": float,
    "pow": pow,
    "sqrt": math.sqrt,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "log": math.log,
    "log10": math.log10,
    "exp": math.exp,
}

_ALLOWED_BINOPS = {
    ast.Add: lambda a, b: a + b,
    ast.Sub: lambda a, b: a - b,
    ast.Mult: lambda a, b: a * b,
    ast.Div: lambda a, b: a / b,
    ast.FloorDiv: lambda a, b: a // b,
    ast.Mod: lambda a, b: a % b,
    ast.Pow: lambda a, b: a ** b,
}

_ALLOWED_UNARYOPS = {
    ast.UAdd: lambda a: +a,
    ast.USub: lambda a: -a,
}


class MathError(ValueError):
    """Ekspresi MATH tidak valid atau gagal dievaluasi."""


def compile_math(equation: str) -> Callable[[float], float]:
    """Kompilasi ekspresi TunerPro (variabel X) menjadi fungsi aman."""
    expr = (equation or "X").strip().replace("^", "**")
    # Beberapa XDF memakai spasi atau titik koma di akhir equation
    expr = expr.rstrip(";").strip()
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as exc:  # pragma: no cover - dibungkus untuk pesan jelas
        raise MathError(f"Ekspresi MATH tidak valid: {equation!r}") from exc

    # Validasi statis seluruh AST saat kompilasi (tolak sebelum pernah dieksekusi)
    for node in ast.walk(tree):
        if isinstance(node, ast.Expression):
            continue
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            continue
        if isinstance(node, ast.Name) and (node.id in ("X", "x") or node.id in _ALLOWED_FUNCS):
            continue
        if isinstance(node, (ast.operator, ast.unaryop, ast.expr_context)):
            continue
        if isinstance(node, ast.BinOp) and type(node.op) in _ALLOWED_BINOPS:
            continue
        if isinstance(node, ast.UnaryOp) and type(node.op) in _ALLOWED_UNARYOPS:
            continue
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id in _ALLOWED_FUNCS and not node.keywords):
            continue
        raise MathError(f"Ekspresi MATH mengandung operasi tidak diizinkan: {type(node).__name__}")

    def _eval(node: ast.AST, x: float) -> float:
        if isinstance(node, ast.Expression):
            return _eval(node.body, x)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return float(node.value)
        if isinstance(node, ast.Name) and node.id in ("X", "x"):
            return float(x)
        if isinstance(node, ast.BinOp) and type(node.op) in _ALLOWED_BINOPS:
            return _ALLOWED_BINOPS[type(node.op)](_eval(node.left, x), _eval(node.right, x))
        if isinstance(node, ast.UnaryOp) and type(node.op) in _ALLOWED_UNARYOPS:
            return _ALLOWED_UNARYOPS[type(node.op)](_eval(node.operand, x))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            fn = _ALLOWED_FUNCS.get(node.func.id)
            if fn is None or node.keywords:
                raise MathError(f"Fungsi tidak diizinkan dalam MATH: {node.func.id}")
            args = [_eval(a, x) for a in node.args]
            return float(fn(*args))
        raise MathError(f"Node tidak diizinkan dalam MATH: {type(node).__name__}")

    def evaluate(x: float) -> float:
        try:
            return float(_eval(tree, float(x)))
        except (ZeroDivisionError, ValueError, OverflowError, TypeError) as exc:
            raise MathError(f"Gagal mengevaluasi {equation!r} pada X={x}: {exc}") from exc

    return evaluate


def solve_raw(fn: Callable[[float], float], target: float, bits: int, signed: bool = False) -> int:
    """Cari nilai mentah integer yang paling dekat menghasilkan `target`.

    Strategi: deteksi linear (paling umum pada XDF: X*k, X/k, X*k+b).
    Jika tidak linear, lakukan pencarian biner bila monoton, atau grid search.
    """
    lo = -(1 << (bits - 1)) if signed else 0
    hi = (1 << (bits - 1)) - 1 if signed else (1 << bits) - 1

    # 1) Linear analytic: f(x) = a*x + b
    try:
        f0, f1 = fn(lo), fn(lo + 1)
        a = f1 - f0
        if math.isfinite(a) and abs(a) > 1e-12:
            b = f0 - a * lo
            # verifikasi linear pada beberapa titik
            samples = [lo, lo + (hi - lo) // 3, lo + 2 * (hi - lo) // 3, hi]
            if all(abs(fn(s) - (a * s + b)) < 1e-6 * max(1.0, abs(a * s)) for s in samples):
                guess = int(round((target - b) / a))
                return max(lo, min(hi, guess))
    except (MathError, OverflowError, ValueError):
        pass

    # 2) Monotonic binary search
    try:
        ascending = fn(lo) <= fn(hi)
        if ascending:
            left, right = lo, hi
            while left < right:
                mid = (left + right) // 2
                if fn(mid) < target:
                    left = mid + 1
                else:
                    right = mid
            cands = [c for c in (left - 1, left, left + 1) if lo <= c <= hi]
        else:
            left, right = lo, hi
            while left < right:
                mid = (left + right) // 2
                if fn(mid) > target:
                    left = mid + 1
                else:
                    right = mid
            cands = [c for c in (left - 1, left, left + 1) if lo <= c <= hi]
        return min(cands, key=lambda c: abs(fn(c) - target))
    except (MathError, OverflowError, ValueError):
        pass

    # 3) Fallback: grid + refine
    step = max(1, (hi - lo) // 512)
    best = lo
    best_err = float("inf")
    for v in range(lo, hi + 1, step):
        err = abs(fn(v) - target)
        if err < best_err:
            best, best_err = v, err
    for v in range(max(lo, best - step), min(hi, best + step) + 1):
        err = abs(fn(v) - target)
        if err < best_err:
            best, best_err = v, err
    return best


# ---------------------------------------------------------------------------
# Model data definisi
# ---------------------------------------------------------------------------


def _hex(value: object, default: int = 0) -> int:
    if value is None or value == "":
        return default
    if isinstance(value, int):
        return value
    return int(str(value).strip(), 0)


@dataclass
class AxisDef:
    name: str
    count: int
    address: int | None = None
    element_bits: int = 8
    little_endian: bool = False
    signed: bool = False
    equation: str = "X"
    units: str = ""
    static_values: list[float] = field(default_factory=list)
    linked_table: str | None = None

    def labels(self, rom: bytes | bytearray | None = None) -> list[float]:
        if self.static_values:
            return list(self.static_values[: self.count])
        if rom is not None and self.address is not None:
            size = self.element_bits // 8
            fn = compile_math(self.equation)
            out: list[float] = []
            for i in range(self.count):
                off = self.address + i * size
                if off < 0 or off + size > len(rom):
                    # BIN yang dimuat belum cocok dengan definisi: pakai indeks
                    return [float(j) for j in range(self.count)]
                out.append(fn(read_int(rom, off, self.element_bits,
                                       self.little_endian, self.signed)))
            return out
        return [float(i) for i in range(self.count)]


@dataclass
class TableDef:
    name: str
    address: int
    rows: int = 1
    cols: int = 1
    element_bits: int = 8
    row_stride: int = 0          # 0 => cols * element_bytes
    col_stride: int = 0          # 0 => element_bytes
    little_endian: bool = False
    signed: bool = False
    equation: str = "X"
    min: float | None = None
    max: float | None = None
    units: str = ""
    category: str = ""
    description: str = ""
    x_axis: AxisDef | None = None
    y_axis: AxisDef | None = None
    title: str = ""

    def __post_init__(self) -> None:
        if not self.title:
            self.title = self.name

    @property
    def element_bytes(self) -> int:
        return self.element_bits // 8

    @property
    def effective_row_stride(self) -> int:
        return self.row_stride if self.row_stride else self.cols * self.element_bytes

    @property
    def effective_col_stride(self) -> int:
        return self.col_stride if self.col_stride else self.element_bytes

    def cell_offset(self, row: int, col: int) -> int:
        return self.address + row * self.effective_row_stride + col * self.effective_col_stride

    def byte_span(self) -> tuple[int, int]:
        last = self.cell_offset(self.rows - 1, self.cols - 1) + self.element_bytes
        return self.address, last

    def x_labels(self, rom: bytes | bytearray | None = None) -> list[float]:
        if self.x_axis and self.x_axis.count == self.cols:
            return self.x_axis.labels(rom)
        if self.y_axis and self.y_axis.count == self.cols and self.rows == 1:
            return self.y_axis.labels(rom)
        return [float(c) for c in range(self.cols)]

    def y_labels(self, rom: bytes | bytearray | None = None) -> list[float]:
        if self.y_axis and self.y_axis.count == self.rows:
            return self.y_axis.labels(rom)
        return [float(r) for r in range(self.rows)]


@dataclass
class ChecksumSpec:
    algorithm: str = "honda8"     # honda8 | add16_be | add16_le | twos16_be | twos16_le | crc16_ibm
    offset: int = 0
    size: int = 1
    start: int = 0
    end: int | None = None        # eksklusif; None => akhir ROM
    note: str = ""

    def range_end(self, rom_size: int) -> int:
        return self.end if self.end is not None else rom_size


@dataclass
class ProtocolProfile:
    baud: int = 10400
    init: str = "honda_kline"      # honda_kline | fast_init | none
    read_block: int = 12
    write_block: int = 128
    flash_start: int = 0
    read_command: str = "828200"
    write_command: str = "7e"


@dataclass
class Definition:
    name: str
    vehicle: str = ""
    ecu_id: str = ""
    rom_size: int = 0             # 0 => tidak dipaksakan
    checksum: ChecksumSpec = field(default_factory=ChecksumSpec)
    protocol: ProtocolProfile = field(default_factory=ProtocolProfile)
    tables: list[TableDef] = field(default_factory=list)
    source: str = ""
    notes: str = ""

    def find_table(self, name: str) -> TableDef | None:
        for t in self.tables:
            if t.name == name or t.title == name:
                return t
        return None


# ---------------------------------------------------------------------------
# Pembacaan angka mentah dari ROM
# ---------------------------------------------------------------------------


def read_int(buf: bytes | bytearray, offset: int, bits: int,
             little_endian: bool = False, signed: bool = False) -> int:
    size = bits // 8
    if offset < 0 or offset + size > len(buf):
        raise ValueError(f"Alamat 0x{offset:X} (+{size} byte) di luar batas ROM ({len(buf)} byte)")
    val = int.from_bytes(buf[offset:offset + size], "little" if little_endian else "big", signed=signed)
    return val


def write_int(buf: bytearray, offset: int, value: int, bits: int,
              little_endian: bool = False, signed: bool = False) -> None:
    size = bits // 8
    lo = -(1 << (bits - 1)) if signed else 0
    hi = (1 << (bits - 1)) - 1 if signed else (1 << bits) - 1
    if not lo <= value <= hi:
        raise ValueError(f"Nilai {value} di luar rentang {bits}-bit ({lo}..{hi})")
    buf[offset:offset + size] = value.to_bytes(size, "little" if little_endian else "big", signed=signed)


# ---------------------------------------------------------------------------
# Loader definisi native JSON
# ---------------------------------------------------------------------------


def _axis_from_dict(data: dict) -> AxisDef | None:
    if not data:
        return None
    static = data.get("values")
    return AxisDef(
        name=str(data.get("name", "")),
        count=int(data.get("count", len(static) if static else 1)),
        address=_hex(data.get("address")) if data.get("address") is not None else None,
        element_bits=int(data.get("element_bits", 8)),
        little_endian=bool(data.get("little_endian", False)),
        signed=bool(data.get("signed", False)),
        equation=str(data.get("equation", "X")),
        units=str(data.get("units", "")),
        static_values=[float(v) for v in static] if static else [],
        linked_table=data.get("linked_table"),
    )


def load_json_definition(path: str | Path) -> Definition:
    path = Path(path)
    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    cs = raw.get("checksum", {})
    pr = raw.get("protocol", {})
    # dukungan format lama/alias
    alg = cs.get("algorithm") or cs.get("type") or "honda8"
    alg_alias = {
        "additive_16bit": "add16_be",
        "additive16": "add16_be",
        "additive16_be": "add16_be",
        "additive16_le": "add16_le",
        "honda8bit": "honda8",
    }
    alg = alg_alias.get(str(alg).lower(), str(alg).lower())
    size = int(cs.get("size", 1 if alg == "honda8" else 2))
    checksum = ChecksumSpec(
        algorithm=alg,
        offset=_hex(cs.get("offset", cs.get("addr", 0))),
        size=size,
        start=_hex(cs.get("start", 0)),
        end=_hex(cs.get("end")) if cs.get("end") is not None else None,
        note=str(cs.get("note", "")),
    )
    protocol = ProtocolProfile(
        baud=int(pr.get("baud", 10400)),
        init=str(pr.get("init", "honda_kline")),
        read_block=int(pr.get("read_block", 12)),
        write_block=int(pr.get("write_block", 128)),
        flash_start=_hex(pr.get("flash_start", 0)),
        read_command=str(pr.get("read_command", "828200")),
        write_command=str(pr.get("write_command", "7e")),
    )
    tables: list[TableDef] = []
    for item in raw.get("tables", []):
        if "axis" in item and "rows" not in item and "cols" not in item:
            # bentuk scalar/array 1D yang disederhanakan
            axis = item["axis"]
            tables.append(TableDef(
                name=str(item.get("name", "unnamed")),
                title=str(item.get("title", item.get("name", "unnamed"))),
                address=_hex(axis.get("address", item.get("address", 0))),
                rows=1,
                cols=int(axis.get("count", 1)),
                element_bits=int(axis.get("element_bits", item.get("element_bits", 8))),
                little_endian=bool(item.get("little_endian", False)),
                signed=bool(item.get("signed", False)),
                equation=str(item.get("equation", "X")),
                units=str(item.get("units", "")),
                category=str(item.get("category", "")),
                description=str(item.get("description", "")),
                x_axis=_axis_from_dict(axis),
            ))
            continue
        tables.append(TableDef(
            name=str(item.get("name", item.get("title", "unnamed"))),
            title=str(item.get("title", item.get("name", "unnamed"))),
            address=_hex(item.get("address", item.get("addr", 0))),
            rows=int(item.get("rows", 1)),
            cols=int(item.get("cols", 1)),
            element_bits=int(item.get("element_bits", 8)),
            row_stride=int(item.get("row_stride", 0)),
            col_stride=int(item.get("col_stride", 0)),
            little_endian=bool(item.get("little_endian", False)),
            signed=bool(item.get("signed", False)),
            equation=str(item.get("equation", "X")),
            min=float(item["min"]) if item.get("min") is not None else None,
            max=float(item["max"]) if item.get("max") is not None else None,
            units=str(item.get("units", "")),
            category=str(item.get("category", "")),
            description=str(item.get("description", "")),
            x_axis=_axis_from_dict(item.get("x_axis")),
            y_axis=_axis_from_dict(item.get("y_axis")),
        ))
    return Definition(
        name=str(raw.get("name", path.stem)),
        vehicle=str(raw.get("vehicle", "")),
        ecu_id=str(raw.get("ecu_id", "")),
        rom_size=_hex(raw.get("rom_size", 0)),
        checksum=checksum,
        protocol=protocol,
        tables=tables,
        source=str(path),
        notes=str(raw.get("notes", "")),
    )


# ---------------------------------------------------------------------------
# Loader TunerPro .XDF (1.60 / 1.70) dan varian XDF sederhana
# ---------------------------------------------------------------------------


def _tags(elem: ET.Element, name: str) -> list[ET.Element]:
    return [c for c in elem if c.tag.lower() == name.lower()]


def _tag(elem: ET.Element, name: str) -> ET.Element | None:
    for c in elem:
        if c.tag.lower() == name.lower():
            return c
    return None


def _math_equation(elem: ET.Element | None) -> str:
    if elem is None:
        return "X"
    eq = elem.attrib.get("equation")
    if eq:
        return eq.strip()
    text = (elem.text or "").strip()
    return text or "X"


def _embedded(elem: ET.Element | None) -> dict:
    if elem is None:
        return {}
    return {k.lower(): v for k, v in elem.attrib.items()}


def _parse_xdf_axis(axis: ET.Element, categories: dict[int, str]) -> tuple[AxisDef | None, dict]:
    """Kembalikan (AxisDef untuk sumbu x/y, informasiEMBEDDEDDATA untuk sumbu z)."""
    axis_id = axis.attrib.get("id", "").lower()
    embed = _embedded(_tag(axis, "EMBEDDEDDATA"))
    math_el = _tag(axis, "MATH")
    equation = _math_equation(math_el)
    count_el = _tag(axis, "indexcount")
    count = int(count_el.text.strip()) if count_el is not None and count_el.text else 0
    labels: dict[int, float] = {}
    for el in _tags(axis, "LABEL"):
        if "index" not in el.attrib or "value" not in el.attrib:
            continue
        try:
            labels[int(el.attrib["index"])] = float(el.attrib["value"])
        except ValueError:
            # Beberapa XDF memakai label string ("Off", "On", ...)
            continue
    link = _tag(axis, "embedinfo")
    linked_id = link.attrib.get("linkobjid") if link is not None else None

    units_el = _tag(axis, "UNITS")
    units = (units_el.text or "").strip() if units_el is not None else ""

    if axis_id == "z" or (embed.get("mmedaddress") is not None and axis_id not in ("x", "y")):
        # sumbu data (nilai tabel), dikembalikan sebagai dict untuk diproses pemanggil
        return None, {
            "embed": embed,
            "equation": equation,
            "min": _tag(axis, "min"),
            "max": _tag(axis, "max"),
            "units": units,
        }

    # Sumbu x/y: bisa berupa label statis, referensi ke tabel lain, atau data embedded
    static = [labels[i] for i in range(count) if i in labels]
    address = _hex(embed.get("mmedaddress")) if embed.get("mmedaddress") is not None else None
    ax = AxisDef(
        name=f"{axis_id.upper()} Axis",
        count=count,
        address=address,
        element_bits=int(embed.get("mmedelementsizebits", 8)),
        little_endian=bool(int(embed.get("mmedtypeflags", "0"), 0) & 0x80) if embed.get("mmedtypeflags") else False,
        equation=equation,
        units=units,
        static_values=static if len(static) == count else [],
        linked_table=linked_id,
    )
    return ax, {}


def load_xdf_definition(path: str | Path) -> Definition:
    path = Path(path)
    root = ET.parse(path).getroot()
    if root.tag.lower() != "xdfformat":
        raise ValueError(f"Bukan file XDF yang valid: {path}")

    header = _tag(root, "XDFHEADER")
    description = ""
    base_offset = 0
    categories: dict[int, str] = {}
    if header is not None:
        d = _tag(header, "DESCRIPTION")
        description = (d.text or "").strip() if d is not None else ""
        bo = _tag(header, "BASEOFFSET")
        if bo is not None:
            base_offset = _hex(bo.attrib.get("offset", 0)) - _hex(bo.attrib.get("subtract", 0))
        for cat in _tags(header, "CATEGORY"):
            categories[int(_hex(cat.attrib.get("index", 0)))] = cat.attrib.get("name", "")

    # Kumpulkan informasi tabel untuk resolusi embedinfo (linkobjid)
    raw_tables: list[ET.Element] = _tags(root, "XDFTABLE")
    table_by_id: dict[str, ET.Element] = {}
    for tbl in raw_tables:
        uid = tbl.attrib.get("uniqueid", "").lower()
        if uid:
            table_by_id[uid] = tbl

    def _resolve_linked_axis(link_id: str | None, depth: int = 0) -> AxisDef | None:
        if not link_id or depth > 4:
            return None
        linked = table_by_id.get(link_id.lower())
        if linked is None:
            return None
        _, zinfo = _collect_axes(linked)
        embed = zinfo.get("embed", {})
        if "mmedaddress" not in embed:
            return None
        title_el = _tag(linked, "TITLE")
        return AxisDef(
            name=(title_el.text or "").strip() if title_el is not None else "Linked Axis",
            count=int(embed.get("mmedrowcount", 1)),
            address=_hex(embed.get("mmedaddress")) + base_offset,
            element_bits=int(embed.get("mmedelementsizebits", 8)),
            equation=zinfo.get("equation", "X"),
        )

    def _collect_axes(tbl: ET.Element) -> tuple[dict[str, AxisDef], dict]:
        axes: dict[str, AxisDef] = {}
        zinfo: dict = {}
        for a in _tags(tbl, "XDFAXIS"):
            ax, info = _parse_xdf_axis(a, categories)
            if ax is not None:
                axes[a.attrib.get("id", "").lower()] = ax
            else:
                zinfo = info
        return axes, zinfo

    tables: list[TableDef] = []
    checksum = ChecksumSpec()
    for tbl in raw_tables:
        title_el = _tag(tbl, "TITLE")
        title = (title_el.text or "").strip() if title_el is not None else "Untitled"
        # XDF dapat memberi beberapa kategori per tabel (mis. Fuel + Ignition/Limiters).
        # Pilih kategori paling spesifik (indeks tertinggi, excluding kategori 0 = judul).
        cat_name = ""
        # CATEGORYMEM/category bersifat 1-based terhadap daftar CATEGORY di header
        cat_indices = sorted(int(_hex(cm.attrib.get("category", 0))) - 1
                             for cm in _tags(tbl, "CATEGORYMEM"))
        for idx in reversed(cat_indices):
            if idx > 0 and categories.get(idx):
                cat_name = categories[idx]
                break
        if not cat_name and categories:
            cat_name = categories.get(0, "")

        axes, zinfo = _collect_axes(tbl)
        embed = zinfo.get("embed", {})
        if embed and "mmedaddress" in embed:
            address = _hex(embed["mmedaddress"]) + base_offset
            elem_bits = int(embed.get("mmedelementsizebits", 8))
            rows = int(embed.get("mmedrowcount", 1))
            cols = int(embed.get("mmedcolcount", 1))
            major_bits = int(embed.get("mmedmajorstridebits", 0))
            minor_bits = int(embed.get("mmedminorstridebits", 0))
            row_stride = major_bits // 8 if major_bits > 0 else 0
            col_stride = minor_bits // 8 if minor_bits > 0 else 0
            equation = zinfo["equation"]
            units = zinfo.get("units", "")
            mn_el, mx_el = zinfo.get("min"), zinfo.get("max")
            vmin = float(mn_el.text) if mn_el is not None and mn_el.text else None
            vmax = float(mx_el.text) if mx_el is not None and mx_el.text else None
        else:
            # Varian XDF sederhana (MotoStudio): DEFAULTS/ADDR + EMBEDDEDDATA langsung di XDFTABLE
            defaults = _tag(tbl, "DEFAULTS")
            own_embed = _embedded(_tag(tbl, "EMBEDDEDDATA"))
            addr_attr = _hex(own_embed.get("mmedaddress")) if own_embed.get("mmedaddress") is not None else 0
            addr_def = _hex(_tag(defaults, "ADDR").text) if defaults is not None and _tag(defaults, "ADDR") is not None else 0
            address = (addr_attr or addr_def) + base_offset
            elem_bits = int(own_embed.get("mmedelementsizebits", 8))
            rows = int(own_embed.get("mmedrowcount", 1))
            cols = int(own_embed.get("mmedcolcount", 1))
            row_stride = 0
            col_stride = 0
            equation = _math_equation(_tag(tbl, "MATH"))
            units_el = _tag(tbl, "UNITS")
            units = (units_el.text or "").strip() if units_el is not None else ""
            rng = _tag(tbl, "RANGE")
            vmin = float(rng.attrib["min"]) if rng is not None and "min" in rng.attrib else None
            vmax = float(rng.attrib["max"]) if rng is not None and "max" in rng.attrib else None
            # XAXIS / YAXIS gaya sederhana
            for tag, key in (("XAXIS", "x"), ("YAXIS", "y")):
                el = _tag(tbl, tag)
                if el is not None:
                    em = _embedded(_tag(el, "EMBEDDEDDATA"))
                    cnt = int(em.get("mmedcolcount", em.get("mmedrowcount", 1)))
                    axes[key] = AxisDef(
                        name=f"{key.upper()} Axis",
                        count=cnt,
                        address=_hex(em.get("mmedaddress")) if em.get("mmedaddress") is not None else None,
                        element_bits=int(em.get("mmedelementsizebits", 8)),
                        equation=_math_equation(_tag(el, "MATH")),
                    )

        x_axis = axes.get("x") or axes.get("y") if rows == 1 else axes.get("x")
        y_axis = axes.get("y") if rows > 1 else None
        if x_axis is not None and not x_axis.static_values and x_axis.linked_table:
            resolved = _resolve_linked_axis(x_axis.linked_table)
            if resolved is not None:
                x_axis = resolved
        if y_axis is not None and not y_axis.static_values and y_axis.linked_table:
            resolved = _resolve_linked_axis(y_axis.linked_table)
            if resolved is not None:
                y_axis = resolved
        # TunerPro menyimpan X sebagai kolom dan Y sebagai baris; jika x/y tertukar dengan
        # jumlah indexcount, samakan dengan rows/cols agar label tidak meleset.
        if x_axis is not None and x_axis.count != cols and y_axis is not None and y_axis.count == cols:
            x_axis, y_axis = y_axis, x_axis
        # Array 1D pada XDF memakai mmedrowcount=N tanpa mmedcolcount:
        # tampilkan sebagai 1 baris × N kolom agar mudah diedit.
        if cols == 1 and rows > 1 and not embed.get("mmedcolcount"):
            cols, rows = rows, 1
            if y_axis is not None and y_axis.count == cols and x_axis is None:
                x_axis, y_axis = y_axis, None
            elif y_axis is not None and y_axis.count == cols:
                x_axis = y_axis
                y_axis = None

        desc_el = _tag(tbl, "DESCRIPTION")
        desc = (desc_el.text or "").strip() if desc_el is not None else ""
        tables.append(TableDef(
            name=title,
            title=title,
            address=address,
            rows=rows,
            cols=cols,
            element_bits=elem_bits,
            row_stride=row_stride,
            col_stride=col_stride,
            equation=equation,
            min=vmin,
            max=vmax,
            units=units,
            category=cat_name,
            description=desc,
            x_axis=x_axis,
            y_axis=y_axis,
        ))

    cs_el = _tag(root, "CHECKSUM")
    if cs_el is not None:
        cs_type = cs_el.attrib.get("type", "honda8").lower()
        alg = _CHECKSUM_ALIASES.get(cs_type, "add16_be")
        cs_addr = _hex(cs_el.attrib.get("addr", cs_el.attrib.get("offset", 0))) + base_offset
        rng = _tag(cs_el, "RANGE")
        cs_start = _hex(rng.attrib.get("start", 0)) + base_offset if rng is not None else 0
        cs_end = _hex(rng.attrib.get("end")) + base_offset if rng is not None and "end" in rng.attrib else None
        checksum = ChecksumSpec(
            algorithm=alg,
            offset=cs_addr,
            size=1 if alg == "honda8" else 2,
            start=cs_start,
            end=cs_end,
            note="Dari file XDF (verifikasi dengan BIN standar sebelum flash)",
        )

    return Definition(
        name=path.stem,
        vehicle=description,
        ecu_id="",
        rom_size=0,
        checksum=checksum,
        tables=tables,
        source=str(path),
        notes="Diimpor dari TunerPro XDF",
    )


_CHECKSUM_ALIASES = {
    "honda8": "honda8",
    "additive_16bit": "add16_be",
    "additive16": "add16_be",
    "crc16": "crc16_ibm",
    "crc16_ibm": "crc16_ibm",
}


def load_definition(path: str | Path) -> Definition:
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix == ".json":
        return load_json_definition(path)
    if suffix == ".xdf":
        return load_xdf_definition(path)
    raise ValueError(f"Format definisi tidak didukung: {suffix} (gunakan .json atau .xdf)")


def discover_definitions(dirs: Iterable[str | Path]) -> list[Path]:
    """Cari file definisi (.json / .xdf) di sejumlah folder."""
    found: list[Path] = []
    for d in dirs:
        base = Path(d)
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*")):
            if p.is_file() and p.suffix.lower() in (".json", ".xdf"):
                if p.name.lower() in ("checksum_database.json",):
                    continue
                found.append(p)
    return found


_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


def safe_filename(name: str) -> str:
    return _SAFE_NAME.sub("_", name).strip("_") or "ecu"
