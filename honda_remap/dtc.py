"""Kode DTC Honda PGM-FI (dari eculib/honda.py, dengan terjemahan Indonesia)."""

from __future__ import annotations

DTC: dict[str, tuple[str, str]] = {
    "01-01": ("MAP sensor circuit low voltage", "Rangkaian sensor MAP tegangan rendah"),
    "01-02": ("MAP sensor circuit high voltage", "Rangkaian sensor MAP tegangan tinggi"),
    "02-01": ("MAP sensor performance problem", "Kinerja sensor MAP abnormal"),
    "07-01": ("ECT sensor circuit low voltage", "Rangkaian sensor suhu mesin (ECT) tegangan rendah"),
    "07-02": ("ECT sensor circuit high voltage", "Rangkaian sensor suhu mesin (ECT) tegangan tinggi"),
    "08-01": ("TP sensor circuit low voltage", "Rangkaian sensor TPS tegangan rendah"),
    "08-02": ("TP sensor circuit high voltage", "Rangkaian sensor TPS tegangan tinggi"),
    "09-01": ("IAT sensor circuit low voltage", "Rangkaian sensor suhu udara (IAT) tegangan rendah"),
    "09-02": ("IAT sensor circuit high voltage", "Rangkaian sensor suhu udara (IAT) tegangan tinggi"),
    "11-01": ("VS sensor no signal", "Sensor kecepatan kendaraan (VSS) tanpa sinyal"),
    "12-01": ("No.1 primary injector circuit malfunction", "Gangguan rangkaian injektor utama No.1"),
    "13-01": ("No.2 primary injector circuit malfunction", "Gangguan rangkaian injektor utama No.2"),
    "14-01": ("No.3 primary injector circuit malfunction", "Gangguan rangkaian injektor utama No.3"),
    "15-01": ("No.4 primary injector circuit malfunction", "Gangguan rangkaian injektor utama No.4"),
    "16-01": ("No.1 secondary injector circuit malfunction", "Gangguan rangkaian injektor sekunder No.1"),
    "17-01": ("No.2 secondary injector circuit malfunction", "Gangguan rangkaian injektor sekunder No.2"),
    "18-01": ("CMP sensor no signal", "Sensor posisi camshaft (CMP) tanpa sinyal"),
    "19-01": ("CKP sensor no signal", "Sensor posisi crankshaft (CKP) tanpa sinyal"),
    "21-01": ("O2 sensor malfunction", "Gangguan sensor O2 (lambda)"),
    "23-01": ("O2 sensor heater malfunction", "Gangguan pemanas sensor O2"),
    "25-02": ("Knock sensor circuit malfunction", "Gangguan rangkaian sensor knock"),
    "25-03": ("Knock sensor circuit malfunction", "Gangguan rangkaian sensor knock"),
    "29-01": ("IACV circuit malfunction", "Gangguan rangkaian IACV (idle air control)"),
    "33-02": ("ECM EEPROM malfunction", "Gangguan EEPROM ECU"),
    "34-01": ("ECV POT low voltage malfunction", "Gangguan ECV POT tegangan rendah"),
    "34-02": ("ECV POT high voltage malfunction", "Gangguan ECV POT tegangan tinggi"),
    "35-01": ("EGCA malfunction", "Gangguan EGCA"),
    "48-01": ("No.3 secondary injector circuit malfunction", "Gangguan rangkaian injektor sekunder No.3"),
    "49-01": ("No.4 secondary injector circuit malfunction", "Gangguan rangkaian injektor sekunder No.4"),
    "51-01": ("HESD linear solenoid malfunction", "Gangguan solenoid linier HESD"),
    "54-01": ("Bank angle sensor circuit low voltage", "Sensor kemiringan tegangan rendah"),
    "54-02": ("Bank angle sensor circuit high voltage", "Sensor kemiringan tegangan tinggi"),
    "56-01": ("Knock sensor IC malfunction", "Gangguan IC sensor knock"),
    "86-01": ("Serial communication malfunction", "Gangguan komunikasi serial ECU"),
}


def describe(code: str) -> str:
    en, idn = DTC.get(code, ("Unknown DTC", "Kode DTC tidak dikenal"))
    return f"{code}: {idn} ({en})"
