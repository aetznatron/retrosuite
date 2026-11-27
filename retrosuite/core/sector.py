"""Rohsektoren für CDs: MODE1 mit EDC und ECC (Reed-Solomon P/Q).

Ein ISO hat 2048 Byte je Sektor, eine CD-Spur 2352. PSXPackager (und damit der
Weg zu EBOOT/POPS) akzeptiert nur Rohsektoren; die Prüfbytes landen wirklich im
EBOOT, deshalb werden sie hier korrekt berechnet statt mit Nullen gefüllt.

Aufbau eines MODE1-Sektors (2352 Byte):

    0    .. 11    Synchronisation  00 FF ×10 00
    12   .. 14    Adresse (BCD: Minute, Sekunde, Frame, LBA+150)
    15            Modus (1)
    16   .. 2063  Nutzdaten (2048)
    2064 .. 2067  EDC (CRC-32, Little Endian, über 0..2063)
    2068 .. 2075  acht Nullbytes
    2076 .. 2247  P-Parität (172)
    2248 .. 2351  Q-Parität (104)

Die Tabellen und Blockmaße folgen der klassischen ECC-Berechnung (Neill
Corletts ``ecm``): GF(2^8) mit 0x11D, EDC-Polynom 0xD8018001.
"""
from __future__ import annotations

SYNC = b"\x00" + b"\xff" * 10 + b"\x00"
RAW = 2352
USER = 2048
EDC_POLY = 0xD8018001

_F: bytearray = bytearray(256)
_B: bytearray = bytearray(256)
_EDC: list[int] = [0] * 256
# Vier Tabellen für die CRC-Berechnung vier Bytes auf einmal (rund 3× schneller)
_EDC4: list[list[int]] = [[0] * 256 for _ in range(4)]


def _init() -> None:
    for value in range(256):
        folded = ((value << 1) ^ (0x11D if value & 0x80 else 0)) & 0xFF
        _F[value] = folded
        _B[value ^ folded] = value
        edc = value
        for _ in range(8):
            edc = (edc >> 1) ^ (EDC_POLY if edc & 1 else 0)
        _EDC[value] = edc
    _EDC4[0][:] = _EDC
    for level in range(1, 4):
        previous = _EDC4[level - 1]
        current = _EDC4[level]
        for value in range(256):
            step = previous[value]
            current[value] = (step >> 8) ^ _EDC[step & 0xFF]


_init()


def edc(data: "bytes | bytearray", start: int = 0, counting: int = 0) -> int:
    """CRC-32 nach CD-Standard (ECMA-130), vier Bytes je Schritt."""
    end = start + counting if counting else len(data)
    block = data[start:end]
    value = 0
    t0, t1, t2, t3 = _EDC4
    position = 0
    limit = len(block) - 3
    while position < limit:
        value ^= block[position] | (block[position + 1] << 8) | (block[position + 2] << 16) | (
            block[position + 3] << 24
        )
        value = t3[value & 0xFF] ^ t2[(value >> 8) & 0xFF] ^ t1[(value >> 16) & 0xFF] ^ t0[(value >> 24) & 0xFF]
        position += 4
    while position < len(block):
        value = (value >> 8) ^ t0[(value ^ block[position]) & 0xFF]
        position += 1
    return value


_INDEX_CACHE: dict[tuple[int, int, int, int], tuple[tuple[int, ...], ...]] = {}


def _ecc_indices(major_count: int, minor_count: int, major_mult: int, minor_inc: int) -> tuple[tuple[int, ...], ...]:
    """Sprungfolgen der Parität einmal berechnen (je Blockform immer gleich)."""
    key = (major_count, minor_count, major_mult, minor_inc)
    cached = _INDEX_CACHE.get(key)
    if cached is not None:
        return cached
    size = major_count * minor_count
    rows: list[tuple[int, ...]] = []
    for major in range(major_count):
        index = (major >> 1) * major_mult + (major & 1)
        steps: list[int] = []
        for _minor in range(minor_count):
            steps.append(index)
            index += minor_inc
            if index >= size:
                index -= size
        rows.append(tuple(steps))
    result = tuple(rows)
    _INDEX_CACHE[key] = result
    return result


def _ecc_block(src: "bytes | bytearray", major_count: int, minor_count: int, major_mult: int, minor_inc: int,
               dest: bytearray, dest_offset: int) -> None:
    lut_f = _F
    lut_b = _B
    for major, steps in enumerate(_ecc_indices(major_count, minor_count, major_mult, minor_inc)):
        ecc_a = 0
        ecc_b = 0
        for index in steps:
            temp = src[index]
            ecc_b ^= temp
            ecc_a = lut_f[ecc_a ^ temp]
        ecc_a = lut_b[lut_f[ecc_a] ^ ecc_b]
        dest[dest_offset + major] = ecc_a
        dest[dest_offset + major + major_count] = ecc_a ^ ecc_b


def _bcd(value: int) -> int:
    if not 0 <= value <= 99:
        raise ValueError(f"BCD-Wert außerhalb 0..99: {value}")
    return ((value // 10) << 4) | (value % 10)


def address(lba: int) -> bytes:
    """Adressfeld (Minute, Sekunde, Frame in BCD) für ein LBA — CDs starten bei 150."""
    frames = lba + 150
    return bytes((_bcd(frames // (60 * 75)), _bcd((frames // 75) % 60), _bcd(frames % 75)))


def mode1(payload: bytes, lba: int) -> bytes:
    """2048 Nutzbytes zu einem vollständigen MODE1-Rohsektor machen."""
    if len(payload) != USER:
        raise ValueError(f"MODEnutzlast muss {USER} Byte sein, nicht {len(payload)}")
    sector = bytearray(RAW)
    sector[0:12] = SYNC
    sector[12:15] = address(lba)
    sector[15] = 1
    sector[16:2064] = payload
    value = edc(sector, 0, 2064)
    sector[2064:2068] = value.to_bytes(4, "little")
    # 2068..2075 bleiben Null
    _ecc_block(sector[0x0C:], 86, 24, 2, 86, sector, 0x81C)
    _ecc_block(sector[0x0C:], 52, 43, 86, 88, sector, 0x81C + 172)
    return bytes(sector)


SUBHEADER_FORM1 = b"\x00\x00\x08\x00\x00\x00\x08\x00"


def mode2_form1(payload: bytes, lba: int, subheader: bytes = SUBHEADER_FORM1) -> bytes:
    """2048 Nutzbytes zu einem MODE2/Form1-Rohsektor machen (wie PS1-Datenspuren).

    Aufbau: Sync, Adresse, Modus 2, 8-Byte-Subheader, 2048 Nutzdaten, EDC über
    Subheader+Nutzdaten, danach P/Q-Parität.
    """
    if len(payload) != USER:
        raise ValueError(f"Modenutzlast muss {USER} Byte sein, nicht {len(payload)}")
    if len(subheader) != 8:
        raise ValueError("Subheader muss 8 Byte lang sein")
    sector = bytearray(RAW)
    sector[0:12] = SYNC
    sector[12:15] = address(lba)
    sector[15] = 2
    sector[16:24] = subheader
    sector[24:2072] = payload
    value = edc(sector, 0x10, 0x808)
    sector[2072:2076] = value.to_bytes(4, "little")
    _ecc_block(sector[0x0C:], 86, 24, 2, 86, sector, 0x81C)
    _ecc_block(sector[0x0C:], 52, 43, 86, 88, sector, 0x81C + 172)
    return bytes(sector)


def mode2_raw(block2336: bytes, lba: int) -> bytes:
    """2336-Byte-Block (MODE2/2336) zu einem 2352-Rohsektor ergänzen.

    Es werden nur Sync, Adresse und Modus vorangestellt — Subheader, Nutzdaten
    und Prüfbytes bleiben bytegleich, weil sie den Kopf nicht abdecken.
    """
    if len(block2336) != 2336:
        raise ValueError(f"Block muss 2336 Byte haben, nicht {len(block2336)}")
    sector = bytearray(RAW)
    sector[0:12] = SYNC
    sector[12:15] = address(lba)
    sector[15] = 2
    sector[16:2352] = block2336
    return bytes(sector)


def check_mode2_form1(sector: bytes) -> tuple[bool, str]:
    """EDC/ECC eines MODE2/Form1-Rohsektors prüfen."""
    if len(sector) != RAW:
        return False, f"Sektor ist {len(sector)} statt {RAW} Byte lang"
    if sector[0:12] != SYNC:
        return False, "Synchronisation fehlt"
    if sector[15] != 2:
        return False, f"kein MODE2-Sektor (Modus {sector[15]})"
    if sector[18] & 0x20:
        return False, "Form2-Sektor (keine EDC/ECC nach Form1-Art)"
    expected = edc(sector, 0x10, 0x808)
    actual = int.from_bytes(sector[2072:2076], "little")
    if expected != actual:
        return False, f"EDC weicht ab ({actual:08x} statt {expected:08x})"
    rebuilt = mode2_form1(sector[24:2072], lba_of(sector), sector[16:24])
    if rebuilt[2076:] != sector[2076:]:
        return False, "ECC weicht ab"
    return True, "EDC und ECC stimmen"


def check_mode1(sector: bytes) -> tuple[bool, str]:
    """Prüfen, ob EDC und ECC eines vorhandenen Rohsektors stimmen."""
    if len(sector) != RAW:
        return False, f"Sektor ist {len(sector)} statt {RAW} Byte lang"
    if sector[0:12] != SYNC:
        return False, "Synchronisation fehlt"
    if sector[15] != 1:
        return False, f"kein MODE1-Sektor (Modus {sector[15]})"
    expected = edc(sector, 0, 2064)
    actual = int.from_bytes(sector[2064:2068], "little")
    if expected != actual:
        return False, f"EDC weicht ab ({actual:08x} statt {expected:08x})"
    rebuilt = mode1(sector[16:2064], lba_of(sector))
    if rebuilt[2068:] != sector[2068:]:
        return False, "ECC weicht ab"
    return True, "EDC und ECC stimmen"


def lba_of(sector: bytes) -> int:
    """LBA eines Rohsektors aus dem Adressfeld (BCD); -1, wenn das Feld kein BCD ist."""
    digits = []
    for byte in sector[12:15]:
        high, low = byte >> 4, byte & 0x0F
        if high > 9 or low > 9:
            return -1
        digits.append(high * 10 + low)
    minute, second, frame = digits
    if second > 59 or frame > 74:
        return -1
    return minute * 60 * 75 + second * 75 + frame - 150
