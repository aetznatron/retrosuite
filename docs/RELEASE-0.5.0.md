# Retro Suite 0.5.0 — alle Disc-Plattformen

**Stand:** 26. November 2026 · vorherige Fassung: 0.4.21

Mit 0.5.0 ist die Arbeit an den optischen Datenträgern abgeschlossen. Alle 17 Plattformen der
Sammlung werden erkannt, und jede bekommt nur die Karten, die auf dieser Konsole auch Sinn
ergeben — keine CSO-Karte für eine PS1, kein ISO für einen Saturn, kein GDI für irgendetwas
außer Dreamcast.

## Plattformen (17)

| Plattform | Erkennung | Karten |
|---|---|---|
| PS1 | `SYSTEM.CNF` / Disc-Kennung, PBP über `PARAM.SFO` | CHD (CD), PBP, Ordner, Playlist |
| PS2 | `SYSTEM.CNF`, Disc-Kennung | CHD (CD/DVD), CSO/ZSO, Ordner, Playlist |
| PS3 | `PS3_DISC.SFB`, `PS3_GAME` | ISO (ps3iso), Ordner (JB), ISO-Teile (4 GB) |
| PSP | ISO9660/UDF, PBP `CATEGORY MG` | CHD (DVD), CSO/ZSO, Ordner, Playlist |
| Xbox | XDVDFS (`default.xbe`) | XISO, Ordner, Verkleinern, Media-Patch |
| Xbox 360 | XDVDFS (`default.xex`) | XISO, Ordner |
| GameCube | Magic `0xC2339F3D` | WBFS, WIA, RVZ, ISO, Ordner |
| Wii | Magic `0x5D1C9EA3`, Dual-Layer über `0x60`/RVZ | WBFS, WIA, RVZ, ISO, Ordner |
| Dreamcast | CD-Kopf, GDI/CUE | GDI, CUE + BIN, CDI auspacken, CHD |
| Saturn | Disc-Kennung `SEGA SEGASATURN` | CHD (CD), CUE + BIN |
| Mega-CD · PC Engine CD · Neo Geo CD · 3DO · Jaguar CD · CD-i | Disc-Kennung je System | CHD (CD), CUE + BIN, Playlist |
| **Amiga CD32** | ISO9660-Systemkennung `CDTV` | CHD (CD), CUE + BIN aus ISO, Playlist |

## Was seit 0.4.21 dazukam

**Formate und Werkzeuge** — CSO/ZSO (maxcso, eigene Python-Entpackroutine für die Prüfung),
WBFS/WIA (wit), RVZ (dolphin-tool), PBP in beide Richtungen (PSXPackager, Mehrfach-Disc aus M3U),
PS3-ISO über ps3iso-utils, Xbox/360 als XDVDFS über extract-xiso, GDI für Dreamcast, CDI über
cdirip, eigener EDC/ECC-Schreiber für PS1-EBOOTs aus ISOs.

**Prüfen statt hoffen** — jeder Auftrag hat Preflight (Werkzeug da, Ziel frei, Platz, `.old`)
und eine Nachprüfung: `chdman verify`, `wit diff`, SHA1 der Disc-Inhalte bei RVZ, SHA1-Vergleich
bei CSO, Sektorvergleich bei Rohspuren, Baumvergleich bei Ordnern.

**Bedienung** — Bibliothek mit Sätzen statt Einzeldateien, Zielkarten mit Plattformfilter,
Trockenlauf, Warteschlange mit Fortschritt je Auftrag, Verlauf/Journal (JSONL, append-only),
„Aus Verlauf fortsetzen", Profile je Plattform, CUE/M3U-Editor, „Inhalt ansehen" (ISO9660-Walker
mit Textdokument), Prüfsummen (SHA-256/SHA-1/MD5/CRC32) als eigene Zeile unter den Zielkarten.

## Messwerte aus echten Läufen

| Vorgang | Quelle | Ergebnis | Dauer |
|---|---|---|---|
| PS2 → CSO | CoD Finest Hour, 4,26 GiB | 1.727.813.604 B (37,8 %) | 397 s |
| PS2-CHD → ZSO | MvC2, 133 MB CHD | 168.808.537 B (80,6 %) | 41 s |
| CD-CHD → CUE/BIN | American Pool | 29.323.264 B, SHA1 gleich | 0,9 s |
| CHD-Roundtrip | American Pool | 938.834 B (3,2 %), bytegleich | 1,1 s |
| Dreamcast CHD → GDI | Midway Vol. 1 | 5 Spuren, 1.187.870.544 B, gleiche SHA1 | — |
| CD32 CUE/BIN → ISO → CUE/BIN | Wendetta 2175 | 40.416.768 B **bytegleich** | 19 s |
| CD32 CHD | Tales from Heaven | 18.146.051 B (24,5 %) | 13,5 s |
| ISO → Rohspur (MODE1) | 17.184 Sektoren | EDC/ECC gültig, Nutzdaten gleich | 16,2 s (≈1.060/s) |

## Was bewusst nicht drin ist

- **CSO/ZSO nur für PS2 und PSP.** Nur OPL und PSP-Custom-Firmware lesen das Format.
- **GDI nur für Dreamcast.** GDEMU/MODE lesen GDI, Saturn nicht.
- **ISO als Ausgabe nur, wo kein Ton verloren geht.** Bei CD32 und den CD-Konsolen fehlt die
  Karte, weil ein ISO Audio-Spuren stillschweigend wegwirft; CHD behält alles.
- **Xbox/Xbox 360 sind kein ISO9660.** xorriso ist dort gesperrt; Ordner werden zu XDVDFS.
- **PS3 nicht über xorriso.** `PS3_DISC.SFB`, Volume-Label `PS3VOLUME` und Dateien über 4 GB
  brauchen `makeps3iso`.

## Bekannte Grenzen

- **ECC-Tempo:** ~1.060 Sektoren/s, also rund 5 Minuten für eine volle CD. Für Massenläufe wäre
  ein Stapelverfahren in `_cue_to_iso` der nächste Schritt.
- **Netzwerk:** Schreiben über die SMB-Freigabe (gvfs) läuft mit ~7 MB/s, Lesen mit 18,5 MB/s.
  Das ist die Leitung, nicht das Programm — jede NAS-Konvertierung erbt es.
- **Discs ohne Kennung** (z. B. Homebrew) bleiben bei „Plattform unklar" statt zu raten; sie
  bekommen dann die plattformfreien Karten.

## Als Nächstes (0.6)

Steckmodul-Plattformen: Archive lesen (ZIP/RAR), ROM-Erkennung über Endung und Kopf,
ZIP ↔ entpackt, Byteswap (`.z64`/`.n64`), Prüfsumme gegen NoIntro-DAT. Erst danach die
Plattformen einzeln: SNES (2.291), Mega Drive (1.033), N64 (287), Neo Geo (80), PC Engine (62),
32X (48), Jaguar (6), NES (4), Master System (4), Atari 7800 (1).
