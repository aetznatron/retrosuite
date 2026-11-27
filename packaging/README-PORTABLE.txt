Retro Suite — portable Windows-Fassung
=====================================

Es wird nichts installiert. Alles, was das Programm anlegt, liegt in diesem Ordner:

  RetroSuite.exe        Programm
  _internal\            mitgelieferte Bibliotheken (nicht verändern)
  data\bin\             Werkzeuge, die du im Programm über "Konfiguration -> Werkzeugstatus"
                        holst (chdman, 7z, xorriso, extract-xiso, PSXPackager ...)
  data\dolphin\         dolphin-tool
  data\wit\             Wiimms ISO Tools
  data\xorriso\         xorriso (liegt mit seinen Laufzeitdateien zusammen)
  data\cache\           Zwischenlager (entpackte Images, Prüfungen, Hash-Listen)
  data\tmp\             temporäre Dateien (TEMP zeigt bei laufendem Programm hierher)
  config\               Einstellungen, Profile, Oberflächen-INI
  log\                  Protokolle, falls vorhanden

Es wird weder die Registry benutzt noch %LOCALAPPDATA%, %APPDATA% oder das Benutzerprofil
beschrieben. Verschieben oder kopieren des Ordners nimmt alles mit (USB-Stick, anderes Laufwerk).

Wichtig: Der Ordner muss beschreibbar sein. In C:\Program Files oder unter einem
schreibgeschützten Netzlaufwerk startet das Programm nicht — dann bitte an einen Platz wie
D:\Programme\RetroSuite kopieren.

Werkzeuge aus einer früheren Installation (früher unter %LOCALAPPDATA%\Retro Suite) werden
beim ersten Start einmalig hierher übernommen; danach wird der alte Ordner nicht mehr benutzt
und kann gelöscht werden.
