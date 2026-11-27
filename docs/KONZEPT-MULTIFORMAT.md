# Konzept: Ein GUI für alle Disc- und Image-Formate

Stand: 24.11.2026 · Basis: XISO Packer 0.2.0 (funktioniert, bleibt bis zur Ablösung lauffähig)

Ziel: aus dem XISO-Werkzeug ein Werkzeug für **XISO, CHD, PBP, RVZ, WIA, WBFS, CSO/ZSO,
ISO9660/UDF, BIN/CUE, GDI, NRG/MDF/CCD** machen — einzelne Dateien und ganze Sammlungen,
mit Vorprüfung, Verifikation und Rückweg.

---

## 1. Leitidee

Drei Sätze, an denen sich das ganze GUI aufhängt:

1. **Der Nutzer wählt ein Ziel, kein Format.** „Kleiner machen“, „für Batocera vorbereiten“,
   „auf die Xbox bringen“, „entpacken“, „prüfen“ — nicht „chdman createcd mit Level 9“.
2. **Ein Set ist die Einheit, nicht eine Datei.** `Spiel.cue` + `Spiel (Track 1).bin` + `(Track 2).bin`,
   `Spiel.gdi` + drei Tracks, `FF7 Disc 1..3` + `.m3u`, gesplittete `Spiel.1.iso/.2.iso` —
   alles ein Eintrag mit aufklappbarer Dateiliste.
3. **Nichts wird vernichtet, alles wird geprüft.** Quelle bleibt (oder wandert in den Papierkorb),
   Ziel wird atomar geschrieben, danach verifiziert, und der Vorgang ist umkehrbar.

---

## 2. Formate und Werkzeuge (recherchiert, Stand 11/2026)

### 2.1 Was wird gelesen/geschrieben

| Format | typische Plattformen | Lesen | Schreiben | Anmerkung |
|---|---|---|---|---|
| XISO (rebuild) | Xbox | `extract-xiso` | `extract-xiso -c/-r` | kleinste Variante, einzelne Titel brauchen Disc-Zusatzsektoren |
| Redump-ISO (voll) | Xbox, PS2, Wii | `extract-xiso`, `chdman`, `wit` | — (nur dumpen) | 7,29 GB bei Xbox, Videopartition 387 MiB |
| ISO9660/UDF | PC, PS1-Daten, PS2 | `isoinfo`, `7z`, `xorriso` | `xorriso`, `genisoimage` | UDF für >4-GB-Dateien |
| BIN/CUE, IMG/CCD, NRG, MDF | PS1, Saturn, Mega-CD, PCE-CD, 3DO | `chdman`, `bchunk`, `ccd2iso`, `mdf2iso`, `nrg2iso` | `chdman extractcd` | Cue ist die Wahrheit, nie das .bin allein laden |
| GDI | Dreamcast | `chdman createcd` | `chdman extractcd` | GDI statt CUE verwenden |
| CHD (CD) | PS1, Saturn, DC, Mega-CD, PCE | `chdman extractcd` | `chdman createcd` | verlustfrei, ~40–60 % kleiner |
| CHD (DVD) | PS2, PSP-UMD, DVD-Systeme | `chdman extractdvd` | `chdman createdvd` | PCSX2/RetroArch lesen es, Dolphin nicht |
| CHD (HDD/raw) | PS2-HDD, Arcade | `chdman extracthd/raw` | `createhd/createraw` | später, Nische |
| CSO / ZSO | PSP, PS2 (Emu) | `maxcso --decompress` | `maxcso` | Blockgröße 2048 für max. Kompatibilität |
| RVZ / WIA / GCZ | GameCube, Wii | `dolphin-tool convert -f iso` | `dolphin-tool convert -f rvz/wia` | zstd Level 5, Block 128 KiB als Default |
| WBFS | Wii (USB-Loader) | `wit copy` | `wit copy/convert` | für Wii-Konsole, nicht für Dolphin nötig |
| PBP | PS1 (EBOOT), PSP | `psxpackager` | `psxpackager` | PS1-PBP ≠ PSP-EBOOT — Erkennung muss unterscheiden |
| 7z/ZIP/RAR | Container | `7z` | `7z` | Sammlungen entpacken, Images darin erkennen |

### 2.2 Erlaubte Wege (Plattform-Grenzen)

| Quelle | Ziele |
|---|---|
| Xbox (XISO/Redump/Ordner) | Ordner, XISO (rebuild), Redump-ISO (truncated), Split-XISO für FATX |
| PS1 | BIN/CUE, CHD(CD), PBP, ISO (nur Datentracks), M3U (Multi-Disc) |
| PS2 | ISO, CHD(DVD), CSO (Emulator) |
| PSP | ISO, CSO/ZSO, CHD(DVD) |
| GameCube/Wii | ISO, RVZ, WIA, WBFS, GCZ |
| Dreamcast / Saturn / Mega-CD | GDI bzw. CUE/BIN, CHD(CD) |
| beliebig | ISO9660/UDF neu bauen, Archiv entpacken, prüfen, hashen |

Bewusst **nicht** angeboten: Xbox → CHD (kein Xbox-Emulator/BIOS liest das), PS1 → RVZ,
GameCube → PBP. Unmögliche Kombinationen werden ausgegraut **mit Begründung**, nicht versteckt.

### 2.3 Konkrete Befehle (verifiziert bzw. aus offizieller Doku)

```sh
# PS1/Saturn/DC-CD
chdman createcd -i "Spiel.cue" -o "Spiel.chd"       # Default: cdlz,cdzl,cdfl, 8 Sektoren/Hunk
chdman extractcd -i "Spiel.chd" -o "Spiel.cue"      # erzeugt cue + bin
chdman verify -i "Spiel.chd"
# DVD-basiert
chdman createdvd -i "Spiel.iso" -o "Spiel.chd"
chdman extractdvd -i "Spiel.chd" -o "Spiel.iso"
# PS1-EBOOT
psxpackager -i "Spiel.cue" -o ./out -l 5            # -l 0..9
psxpackager -i "Spiel.pbp" -o ./out -d 1            # Disc 1 extrahieren
# PSP
maxcso "Spiel.iso" -o "Spiel.cso"                   # Standard cso1, 2048er Blöcke
maxcso --decompress "Spiel.cso" -o "Spiel.iso"
# GameCube/Wii
dolphin-tool convert -i "Spiel.iso" -o "Spiel.rvz" -f rvz -b 131072 -c zstd -l 5
dolphin-tool convert -i "Spiel.rvz" -o "Spiel.iso" -f iso
dolphin-tool verify -i "Spiel.rvz"
# Wii-Konsole
wit copy "Spiel.iso" "Spiel.wbfs"
# Xbox (wie heute)
extract-xiso -r "Spiel.iso"        # immer mit cwd = Ordner des Images!
extract-xiso -c "./Spiel" "Spiel.iso"
```

---

## 3. Fensteraufbau

Ein Fenster, drei Zonen, unten die Warteschlange:

```
┌───────────────────────────────────────────────────────────────────────────────┐
│  Retro Suite                         [Profile ▾]  [Werkzeuge]  [⚙]   ─ □ ✕   │
├──────────────────────┬────────────────────────────────────────────────────────┤
│ QUELLEN (3)          │  Ziel für „Final Fantasy VII – Disc 1“                 │
│ [+ Dateien] [+ Ordner]│  ┌───────────────────────────────────────────────────┐ │
│ ┌──────────────────┐ │  │ PS1 · BIN/CUE · 2 Tracks · 712 MB · Disc-ID SLES… │ │
│ │ FF7 Disc 1       │ │  │ 12 Dateien · SYSTEM.CNF gefunden · [Inspizieren]  │ │
│ │ PS1 · CUE · 712MB│ │  └───────────────────────────────────────────────────┘ │
│ ├──────────────────┤ │  ( ) CHD (CD)     ✓ chdman 0.264   ~410 MB   [Level 9] │
│ │ Sonic CD         │ │  (•) PBP (EBOOT)  ⚠ fehlt: PSXPackager (.NET 10)      │
│ │ SegaCD · CUE     │ │  ( ) BIN/CUE      ✓ eingebaut      1:1                 │
│ ├──────────────────┤ │  ( ) ISO (Daten)  ✓ xorriso        nur Datentracks      │
│ │ Amped 2          │ │  ─────────────────────────────────────────────────────  │
│ │ XBOX · XGD1 7,3GB│ │  Quelle: [behalten ▾]   Nachher: [x] prüfen [ ] hashen │
│ └──────────────────┘ │  Zielordner: [neben Quelle ▾]   Name: [%TITLE% (%DISC%)]│
│                      │                          [ In Warteschlange ]          │
├──────────────────────┴────────────────────────────────────────────────────────┤
│ AUFTRÄGE                                                  [Pause] [Alles stoppen]│
│ ● Amped 2 → XISO     ██████████░░░ 78 %  entpacke 719 Dateien…   2:10 übrig  ✕ │
│ ○ FF7 D1  → CHD      wartet · 1 Schritt (chdman createcd)                       │
│ ✓ SonicCD → CHD      412 MB · 38 s · verify ok · .old behalten   [Zurückholen]  │
├───────────────────────────────────────────────────────────────────────────────┤
│ Protokoll  [Alle ▾]  chdman: Compressing hunk 812/1204 (67 %)   [Befehl kopieren]│
└───────────────────────────────────────────────────────────────────────────────┘
```

**Warum so:**

- **Links die Sets, rechts das Ziel.** Der Nutzer arbeitet eine Sammlung ab, ohne Dialoge zu
  durchlaufen; jedes Ziel ist eine Zeile mit Verfügbarkeit, Größe und Optionen.
- **Ziele sind Karten mit Ehrlichkeit:** „✓ vorhanden“, „⚠ Tool fehlt → Installieren…“,
  „— für diese Plattform nicht sinnvoll“ (mit Grund als Tooltip). Kein stilles Ausgrauen.
- **Optionen sind pro Ziel, nicht global.** CHD hat Level/Hunk, RVZ hat zstd-Level/Blockgröße,
  CSO hat Blockgröße, PBP hat Level und Multi-Disc-Modus, XISO hat Skip/Media-Patch.
- **Die Warteschlange zeigt die Pipeline**, nicht nur den Fortschritt: „1. cue mergen →
  2. chdman createcd → 3. verify“. Aufklappbar pro Auftrag.
- **Protokoll unten, ein Filter, „Befehl kopieren“** — damit du jeden Vorgang auf der
  Kommandozeile reproduzieren kannst.

### 3.1 Modi

- **Einfach (Default):** Dateien reinwerfen → Erkennung → ein oder zwei sinnvolle Ziele
  vorausgewählt (Profil pro Plattform: Xbox→XISO, PS1→CHD, GC/Wii→RVZ, PSP→CSO) → Start.
- **Experte:** mehrere Ziele gleichzeitig („XISO behalten **und** CHD erzeugen“), eigene
  Schrittfolgen, Namens-/Ordner-Templates, Nach-Aktionen (hashen, verschieben, Quelle löschen).
- **Profil** = gespeicherte Kombination aus Zielformat + Optionen + Namensschema + Nach-Aktionen,
  als JSON teilbar („PS1-Sammlung → CHD 9 + m3u + SHA256-Liste“).

### 3.2 Inspektor (Seitenleiste, per Klick auf „Inspizieren“)

```
┌ Inspector – Sonic CD ───────────────────────────────┐
│ [Dateien] [Metadaten] [Prüfen] [Cue/GDI] [Rohdump]  │
│ /                                                   │
│ ├ AUDIO/            (12 Dateien)                    │
│ ├ DATA/             (3 Dateien)                     │
│ ├ SONIC.CUE                                         │
│ └ 1 Track (CD-DA, 44,1 kHz) · 2 Track (Mode1/2352)  │
│ Disc-ID: SLES-00000 · Region: PAL · 412 MB          │
│ [Prüfen (verify)]  [Cue bearbeiten]  [Hash kopieren]│
└─────────────────────────────────────────────────────┘
```

- Dateibaum aus dem Image (ohne es zu entpacken).
- Metadaten je Format: PS1 Disc-ID/Region, PBP-Titel/ICON0/Region, CHD-Metadaten
  (`chdman dumpmeta`), RVZ-Kompression/Blockgröße (`dolphin-tool header`), Wii Game-ID.
- Prüfen: `chdman verify`, `dolphin-tool verify`, `extract-xiso -l` + Größenvergleich,
  CSO-CRC, SHA256 des ganzen Images.
- Cue/GDI-Editor: Trackliste korrigieren, Pfade reparieren, .m3u für Multi-Disc erzeugen.

---

## 4. Technik dahinter

### 4.1 Projektstruktur (aus dem heutigen Code ableitbar)

```
retrosuite/
  core/
    tools.py        Tool-Registry: Pfad, Version, Fähigkeiten, Optionen, Fortschritts-Parser,
                    Installationshinweis (apt/flatpak/Quellbau), „Befehl kopieren“
    detect.py       Magic + Set-Bildung (cue→bins, gdi→tracks, m3u→discs, split .1/.2) + Plattform-Heuristik
    model.py        MediaSet, Step, Plan, Job, Preset
    pipeline.py     Planner: (Set, Ziel, Optionen) → Plan mit Schritten und Intermediates
    runner.py       Ausführung: Prozessgruppen, Temp auf Ziel-Dateisystem, atomares Rename,
                    Journal (JSONL), Abbruch, Resume nach Absturz
    verify.py       formatspezifische Verifikation + Baum-Hash (sortiert Pfad+Größe+CRC)
  ui/               Fenster, Bibliothek, Ziel-Panel, Warteschlange, Inspector, Werkzeug-Dialog
  presets/          JSON-Profile
```

Der heutige `xiso_core.py` wird zu `core/tools/extract_xiso.py` (Job-Modell, Runner und
Layout-Erkennung sind schon toolkit-frei und bleiben).

### 4.2 Pipeline-Beispiele

| Auftrag | Schritte |
|---|---|
| PS1 CUE → CHD | 1. cue prüfen (bins vorhanden) 2. `chdman createcd` 3. `chdman verify` |
| PS1 CUE → PBP | 1. cue prüfen 2. `psxpackager -l5` 3. PBP-Header lesen (Disc-Anzahl) |
| PBP → CHD | 1. `psxpackager -d n` (bin/cue) 2. `chdman createcd` 3. verify 4. Zwischenordner löschen |
| PSP ISO → CSO | 1. `maxcso` 2. Vergleich ISO↔CSO beim Dekomprimieren (CRC) |
| GC ISO → RVZ | 1. `dolphin-tool convert -f rvz` 2. `dolphin-tool verify` |
| Wii ISO → WBFS | 1. `wit copy` 2. `wit verify` |
| Xbox XGD1 → XISO | 1. Layout erkennen 2. `extract-xiso -r` 3. optimiert-Tag + Dateibaum vergleichen 4. `.old` behalten |

Intermediates liegen immer in einem Temp-Ordner **auf dem Ziel-Dateisystem** (atomares
Verschieben, keine 7-GB-Kopien über Mount-Grenzen). Nach Erfolg wird der Plan als Ganzes
bestätigt, erst dann wird die Quelle nach Policy behandelt (behalten / Papierkorb / löschen).

### 4.3 Erkennung (nicht raten, prüfen)

1. Magic: `MICROSOFT*XBOX*MEDIA` an den vier Xbox-Offsets, `CD001`@0x8001, `BEA01` (UDF),
   `MComprHD` (CHD), `CISO`/`ZISO`, `\0PBP`, `WBFS`, RVZ-/WIA-Header, 7z/ZIP/RAR.
2. Set-Bildung: Cue referenziert Bins, GDI referenziert Tracks, M3U referenziert Discs,
   `.1.iso/.2.iso` gehören zusammen.
3. Plattform: Disc-ID aus `SYSTEM.CNF` (PS1), `default.xbe`-Titel-ID (Xbox),
   Game-ID im Wii/GC-Header, `UMD_DATA.BIN` (PSP). Unbekannt ist erlaubt und wird angezeigt.
4. Endungen sind nur Hinweis — deine Sammlung zeigt, warum: `.iso` ist dort XISO, Redump und
   PS2-ISO gleichzeitig.

### 4.4 Sicherheit und Rückweg

- Platzprüfung vor dem Start (geschätzte Zielgröße + Marge), Abbruch bei zu wenig Platz.
- Kein Überschreiben ohne Ansage; vorhandene Ziele werden im Plan rot markiert.
- `.old`/Papierkorb-Policy wie heute, aber pro Auftrag sichtbar und mit „Zurückholen“
  (Journal merkt sich Quelle, Ziel, Zeitpunkt, Tool-Version).
- Prüfung ist Default, nicht Option; Fehlschlag ⇒ Auftrag „fehlerhaft“, Quelle unangetastet.
- Journal (JSONL) macht Abbrüche wiederholbar: „15 von 139 fertig, beim nächsten Start weiter“.

---

## 5. Abhängigkeiten (Stand dieses Rechners)

| Zweck | Werkzeug | Bezug | Status hier |
|---|---|---|---|
| Xbox | `extract-xiso` | selbst gebaut | **vorhanden** |
| CHD (CD/DVD) | `chdman` | `apt install mame-tools` (0.264) | fehlt, Paket verfügbar |
| ISO9660/UDF | `xorriso` | `apt install xorriso` | fehlt, Paket verfügbar |
| BIN/CUE → ISO | `bchunk` | apt | fehlt, verfügbar |
| CCD/MDF/NRG | `ccd2iso`, `mdf2iso`, `nrg2iso` | apt | fehlt, verfügbar |
| Wii/GC (WBFS/WIA) | `wit` | apt (3.01a) | fehlt, verfügbar |
| CSO/ZSO | `maxcso` | Quellbau (make, zlib, lz4) | fehlt, baubar |
| RVZ/WIA/GCZ | `dolphin-tool` | Flatpak/Quellbau | fehlt |
| PBP | `psxpackager` (.NET 10) oder `popstation-md` | Release/Quellbau | fehlt |
| Archive | `7z` | vorhanden | **vorhanden** |

Der GUI-Start prüft die Registry und zeigt im Werkzeug-Dialog: Version, Pfad, Status,
„Installationsbefehl kopieren“ (kein sudo im GUI — du klebst ihn selbst ins Terminal).

---

## 6. Toolkit-Entscheidung

| Option | Vorteil | Nachteil |
|---|---|---|
| **Qt 6 / PySide6** (Empfehlung) | ein Code für Linux **und** Windows, moderne Tabellen/Bäume/Dialoge, PyInstaller-fähig | ~120 MB Wheel, Neubau der UI-Schicht |
| GTK3 / PyGObject (heute) | läuft, sieht unter Mint/Cinnamon nativ aus, keine Zusatz-Dependency | praktisch Linux-only (Windows-Port sehr mühsam) |
| Web/Tauri | sehr flexibel, Windows einfach | doppelter Stack (Rust/Node + Web), Overkill für Dateioperationen |

Der Core ist bereits toolkit-frei. Wenn Windows später ein Thema ist (SPT-Rechner), ist **jetzt**
der richtige Moment für Qt — danach wird es teuer.

---

## 7. Roadmap

| Stufe | Inhalt | Abnahmekriterium |
|---|---|---|
| 0.3 | Fundament: Tool-Registry, Erkennung, Plan/Pipeline, universelle Auftragsliste; XISO-Funktionen darin aufgehen | XISO entpacken/packen/verkleinern läuft im neuen Fenster, alle heutigen Tests grün |
| 0.4 | CHD komplett (createcd/createdvd/extract/verify, Level, Hunk), PS1/DC/Saturn/PS2 | CUE→CHD→CUE verlustfrei (Baum-Hash gleich) |
| 0.5 | CSO/ZSO + wit (WBFS/WIA) + xorriso (ISO9660/UDF-Export) | ISO→CSO→ISO bytegleich; Wii ISO↔WBFS mit `wit verify` |
| 0.6 | RVZ/WIA (dolphin-tool) + PBP (PSXPackager) | RVZ→ISO→RVZ konsistent, `dolphin-tool verify` ok; PBP Multi-Disc hin und zurück |
| 0.7 | Komfort: Profile, Inspector, Cue/M3U-Editor, Journal/Undo, Hashes, Trockenlauf | Ein Profil verarbeitet 20 Sets unbeaufsichtigt und meldet einen Fehlerbericht |
| 1.0 | Paketierung (AppImage/deb, optional Windows-Build), Doku, Release | Frische Installation erkennt fehlende Tools und führt durch die Einrichtung |

---

## 8. Vergleich mit vorhandenen Werkzeugen

- **OpenROM** (Flutter, GPLv3, Linux/Windows/macOS, CLI + GUI, 20+ Pfade) deckt viel davon schon ab.
  Ehrliche Konsequenz: erst dort schauen, ob es reicht. Unser Vorteil wäre die enge Passung
  (deutsche Oberfläche, NAS-Pfade, Xbox-Rewrite mit `.old`/Verify, Profile, Journal) und ein
  kleiner, nachvollziehbarer Code ohne Fremd-Stack.
- **Repackinator / OGXRepacker** (Windows/.NET) sind die Referenz für Xbox-Formate (CCI, Split, Attacher).
- **PSXPackager**, **maxcso**, **chdman**, **dolphin-tool**, **wit** bleiben die ausführenden Werkzeuge —
  das GUI orchestriert nur, es ersetzt sie nicht.

---

## 9. Offene Entscheidungen

1. Toolkit: Qt6 (Windows-fähig) oder GTK3 (Linux-nativ, kein Windows)?
2. Reihenfolge: CHD zuerst (größter Nutzen für PS1/Dreamcast), oder CSO+Wii zuerst?
3. Name: „Retro Suite“, „ImageForge“, „ROM-Schmiede“, oder weiter „XISO Packer“?
4. Umfang der ersten Ausbaustufe: nur Konvertieren + Verifizieren, oder sofort Inspector/Editor?
