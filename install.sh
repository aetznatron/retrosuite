#!/usr/bin/env bash
# Install Retro Suite for the current user (no root needed).
#   ./install.sh              install / update
#   ./install.sh --tools      additionally fetch chdman (mame-tools), wit, dolphin-tool … (no root)
#                             ./install.sh --tools 7z   fetches a single tool by name
#   ./install.sh --uninstall  remove launcher, desktop entry and data
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DATA="${RETROSUITE_DATA:-$HOME/.local/share/retrosuite}"
PYTHON="${PYTHON:-/usr/bin/python3.12}"
VENV="$DATA/venv"
PYSIDE="PySide6-Essentials==6.12.0"
APP_ID="de.aetznatron.RetroSuite"

ICON_DIR="$HOME/.local/share/icons/hicolor/scalable/apps"
DESKTOP="$HOME/.local/share/applications/$APP_ID.desktop"

# --- Umzug von "Disc Studio" (bis 0.7.x) ------------------------------
# Datenordner und Einstellungen übernehmen, alte Verknüpfungen entfernen.
ALT_DATA="$HOME/.local/share/discstudio"
ALT_CONFIG="$HOME/.config/discstudio"
ALT_APP_ID="de.aetznatron.DiscStudio"
if [[ "${1:-}" != "--tools" && "${1:-}" != "--uninstall" ]]; then
    if [[ -d "$ALT_DATA" && ! -d "$DATA" ]]; then
        mv "$ALT_DATA" "$DATA"
        echo "Daten übernommen: $ALT_DATA → $DATA"
    fi
    if [[ -d "$ALT_CONFIG" && ! -d "$HOME/.config/retrosuite" ]]; then
        cp -a "$ALT_CONFIG" "$HOME/.config/retrosuite"
        echo "Einstellungen übernommen: $ALT_CONFIG → ~/.config/retrosuite"
    fi
    rm -f "$HOME/.local/bin/discstudio" \
          "$HOME/.local/share/applications/$ALT_APP_ID.desktop" \
          "$ICON_DIR/discstudio.svg"
fi

if [[ "${1:-}" == "--uninstall" ]]; then
    rm -rf "$DATA"
    rm -f "$HOME/.local/bin/retrosuite" "$DESKTOP" "$ICON_DIR/retrosuite.svg"
    gtk-update-icon-cache -f -t "$HOME/.local/share/icons/hicolor" >/dev/null 2>&1 || true
    update-desktop-database "$HOME/.local/share/applications" >/dev/null 2>&1 || true
    echo "Retro Suite entfernt."
    exit 0
fi

fetch_chdman() {
    command -v apt-get >/dev/null && command -v dpkg-deb >/dev/null || {
        echo "apt-get/dpkg-deb fehlen — chdman bitte mit: sudo apt install mame-tools" >&2
        return 1
    }
    local tmp
    tmp="$(mktemp -d)"
    mkdir -p "$DATA/bin" "$DATA/lib"
    if ! ( cd "$tmp" && apt-get download mame-tools >/dev/null 2>&1 && dpkg-deb -x ./*.deb x ); then
        echo "mame-tools konnte nicht geladen werden (sudo apt install mame-tools)" >&2
        rm -rf "$tmp"
        return 1
    fi
    install -m 0755 "$tmp/x/usr/bin/chdman" "$DATA/bin/chdman"
    rm -rf "$tmp"
    if ! ldconfig -p 2>/dev/null | grep -q 'libutf8proc\.so\.3'; then
        tmp="$(mktemp -d)"
        if ( cd "$tmp" && apt-get download libutf8proc3 >/dev/null 2>&1 && dpkg-deb -x ./*.deb "$DATA/lib" ); then
            echo "libutf8proc mitgeliefert"
        else
            echo "WARNUNG: libutf8proc3 fehlt — chdman startet evtl. nicht" >&2
        fi
        rm -rf "$tmp"
    fi
    LD_LIBRARY_PATH="$DATA/lib/usr/lib/x86_64-linux-gnu" "$DATA/bin/chdman" 2>&1 | head -1
}

fetch_wit() {
    command -v apt-get >/dev/null && command -v dpkg-deb >/dev/null || {
        echo "apt-get/dpkg-deb fehlen — wit bitte mit: sudo apt install wit" >&2
        return 1
    }
    local tmp
    tmp="$(mktemp -d)"
    mkdir -p "$DATA/bin" "$DATA/lib"
    if ! ( cd "$tmp" && apt-get download wit >/dev/null 2>&1 && dpkg-deb -x ./*.deb x ); then
        echo "wit konnte nicht geladen werden (sudo apt install wit)" >&2
        rm -rf "$tmp"
        return 1
    fi
    install -m 0755 "$tmp/x/usr/bin/wit" "$DATA/bin/wit"
    install -m 0755 "$tmp/x/usr/bin/wwt" "$DATA/bin/wwt" 2>/dev/null || true
    rm -rf "$tmp"
    if ! ldconfig -p 2>/dev/null | grep -q 'libmhash\.so\.2'; then
        tmp="$(mktemp -d)"
        if ( cd "$tmp" && apt-get download libmhash2 >/dev/null 2>&1 && dpkg-deb -x ./*.deb "$DATA/lib" ); then
            echo "libmhash mitgeliefert"
        else
            echo "WARNUNG: libmhash2 fehlt — wit startet evtl. nicht" >&2
        fi
        rm -rf "$tmp"
    fi
    LD_LIBRARY_PATH="$DATA/lib/usr/lib/x86_64-linux-gnu" "$DATA/bin/wit" --version 2>&1 | head -1
}

fetch_dolphin() {
    # Das offizielle AppImage enthält usr/bin/dolphin-tool samt Bibliotheken.
    # Es wird nur entpackt (kein FUSE, kein root) und über einen Wrapper
    # gestartet, der LD_LIBRARY_PATH auf das Bündel setzt.
    local version="${DOLPHIN_VERSION:-}"
    if [[ -z "$version" ]]; then
        version="$(curl -fsSL --max-time 30 https://dolphin-emu.org/download/ 2>/dev/null \
            | grep -oE 'releases/[0-9]+[0-9a-z]*/dolphin-[0-9]+[0-9a-z]*-x64\.AppImage' \
            | head -1 | cut -d/ -f2)"
    fi
    version="${version:-2609b}"
    local url="https://dl.dolphin-emu.org/releases/$version/dolphin-$version-x64.AppImage"
    local tmp
    tmp="$(mktemp -d)"
    echo "lade Dolphin $version (AppImage) …"
    if ! curl -fsSL --max-time 900 -o "$tmp/dolphin.AppImage" "$url"; then
        echo "Dolphin-AppImage nicht ladbar ($url) — bitte Flatpak oder Eigenbau" >&2
        rm -rf "$tmp"
        return 1
    fi
    chmod +x "$tmp/dolphin.AppImage"
    if ! ( cd "$tmp" && ./dolphin.AppImage --appimage-extract >/dev/null 2>&1 ) || [[ ! -x "$tmp/squashfs-root/usr/bin/dolphin-tool" ]]; then
        echo "AppImage ließ sich nicht entpacken" >&2
        rm -rf "$tmp"
        return 1
    fi
    rm -rf "$DATA/dolphin"
    mkdir -p "$DATA/dolphin" "$DATA/bin"
    mv "$tmp/squashfs-root/usr" "$DATA/dolphin/usr"
    printf '%s\n' "$version" > "$DATA/dolphin/VERSION"
    cat > "$DATA/bin/dolphin-tool" <<WRAPPER
#!/bin/sh
# Von Retro Suite erzeugt: startet dolphin-tool aus dem entpackten AppImage.
BUNDLE="$DATA/dolphin"
if [ "\${1:-}" = "--ds-version" ]; then
    cat "\$BUNDLE/VERSION"
    exit 0
fi
LD_LIBRARY_PATH="\$BUNDLE/usr/lib\${LD_LIBRARY_PATH:+:\$LD_LIBRARY_PATH}"
export LD_LIBRARY_PATH
exec "\$BUNDLE/usr/bin/dolphin-tool" "\$@"
WRAPPER
    chmod +x "$DATA/bin/dolphin-tool"
    rm -rf "$tmp"
    "$DATA/bin/dolphin-tool" --ds-version | sed 's/^/dolphin-tool /'
}

fetch_xorriso() {
    command -v apt-get >/dev/null && command -v dpkg-deb >/dev/null || {
        echo "apt-get/dpkg-deb fehlen — xorriso bitte mit: sudo apt install xorriso" >&2
        return 1
    }
    local tmp
    tmp="$(mktemp -d)"
    mkdir -p "$DATA/bin" "$DATA/lib"
    if ! ( cd "$tmp" && apt-get download xorriso libisoburn1t64 >/dev/null 2>&1 && for deb in ./*.deb; do dpkg-deb -x "$deb" x || exit 1; done ); then
        echo "xorriso/libisoburn konnten nicht geladen werden (sudo apt install xorriso)" >&2
        rm -rf "$tmp"
        return 1
    fi
    install -m 0755 "$tmp/x/usr/bin/xorriso" "$DATA/bin/xorriso"
    # libisoburn liegt in keinem Systempfad, wenn das Paket nicht installiert ist
    cp -a "$tmp/x/usr/lib/x86_64-linux-gnu/." "$DATA/lib/usr/lib/x86_64-linux-gnu/" 2>/dev/null || true
    rm -rf "$tmp"
    LD_LIBRARY_PATH="$DATA/lib/usr/lib/x86_64-linux-gnu" "$DATA/bin/xorriso" -version 2>&1 | head -1
}

fetch_psxpackager() {
    # Selbstenthaltenes .NET-Programm; es braucht den Ordner Resources neben
    # dem Binary (BASE.PBP, ICON0.PNG, gameInfo.db) — ohne ihn bricht es ab.
    local version="${PSXPACKAGER_VERSION:-}"
    if [[ -z "$version" ]]; then
        version="$(curl -fsSL --max-time 30 https://api.github.com/repos/RupertAvery/PSXPackager/releases/latest 2>/dev/null \
            | grep -oE '"tag_name":\s*"[^"]+"' | head -1 | cut -d'"' -f4)"
    fi
    version="${version:-v1.8.0}"
    local url="https://github.com/RupertAvery/PSXPackager/releases/download/$version/psxpackager-linux-x64.tar.gz"
    local tmp
    tmp="$(mktemp -d)"
    echo "lade PSXPackager $version …"
    if ! curl -fsSL --max-time 600 -o "$tmp/p.tgz" "$url"; then
        echo "PSXPackager nicht ladbar ($url)" >&2
        rm -rf "$tmp"
        return 1
    fi
    if ! ( cd "$tmp" && tar xzf p.tgz ); then
        echo "PSXPackager-Archiv nicht entpackbar" >&2
        rm -rf "$tmp"
        return 1
    fi
    rm -rf "$DATA/psxpackager"
    mkdir -p "$DATA/psxpackager" "$DATA/bin"
    cp -a "$tmp"/psxpackager-linux-x64/. "$DATA/psxpackager/"
    chmod +x "$DATA/psxpackager/psxpackager"
    printf '%s\n' "$version" > "$DATA/psxpackager/VERSION"
    cat > "$DATA/bin/psxpackager" <<WRAPPER
#!/bin/sh
# Von Retro Suite erzeugt: startet PSXPackager aus dem entpackten Release.
if [ "\${1:-}" = "--ds-version" ]; then
    cat "$DATA/psxpackager/VERSION"
    exit 0
fi
exec "$DATA/psxpackager/psxpackager" "\$@"
WRAPPER
    chmod +x "$DATA/bin/psxpackager"
    rm -rf "$tmp"
    "$DATA/bin/psxpackager" --ds-version | sed 's/^/PSXPackager /'
}

MAXCSO_VERSION="v1.13.0"
# ps3iso-utils: vorgebaute Linux-Binaries (Estwald/Bucanero) für PS3-Ordner <-> ISO
PS3ISO_URL="https://github.com/bucanero/ps3iso-utils/releases/download/277db7de/ps3iso-277db7de-ubuntu.zip"
CDIRIP_COMMIT="97dd0a9b1861638b39ea87a56fa0c8725db9d7c8"

build_maxcso_from_source() {
    command -v g++ >/dev/null && command -v make >/dev/null || {
        echo "maxcso wird aus den Quellen gebaut — dafür fehlen g++ und make (sudo apt install g++ make)" >&2
        return 1
    }
    local tmp dev src
    tmp="$(mktemp -d)"
    dev="$tmp/dev"
    mkdir -p "$DATA/bin" "$dev"
    # Header der Dev-Pakete ohne root holen; installiert wird nichts, nur entpackt.
    if ! ( cd "$dev" && apt-get download zlib1g-dev liblz4-dev libuv1-dev >/dev/null 2>&1 ); then
        echo "maxcso: zlib1g-dev, liblz4-dev und libuv1-dev ließen sich nicht laden" >&2
        rm -rf "$tmp"
        return 1
    fi
    for deb in "$dev"/*.deb; do
        dpkg-deb -x "$deb" "$dev/root" || { rm -rf "$tmp"; return 1; }
    done
    if ! ( cd "$tmp" && curl -fsSL -o src.tar.gz \
            "https://github.com/unknownbrackets/maxcso/archive/refs/tags/$MAXCSO_VERSION.tar.gz" \
           && tar xzf src.tar.gz ); then
        echo "maxcso-Quellen ließen sich nicht laden" >&2
        rm -rf "$tmp"
        return 1
    fi
    src="$(echo "$tmp"/maxcso-*)"
    # Das Makefile compiliert mit den Headern aus dem entpackten Dev-Paket, nimmt beim
    # Linken aber kein LDFLAGS — deshalb danach selbst linken.
    ( cd "$src" && make -j"$(nproc)" maxcso CXXFLAGS="-O2 -I$dev/root/usr/include" >/dev/null 2>&1 || true )
    if ! ( cd "$src" && g++ -o maxcso -pthread src/*.o cli/*.o zopfli/src/zopfli/*.o \
            7zip/7zip.a libdeflate/libdeflate.a -L"$dev/root/usr/lib/x86_64-linux-gnu" -luv -llz4 -lz ); then
        echo "maxcso ließ sich nicht bauen" >&2
        rm -rf "$tmp"
        return 1
    fi
    install -m 0755 "$src/maxcso" "$DATA/bin/maxcso"
    rm -rf "$tmp"
    "$DATA/bin/maxcso" --help 2>&1 | head -1
}

fetch_maxcso_package() {
    # Vorgebautes x86_64-Paket aus dem offiziellen Arch-Repository: kein Compiler nötig.
    # GitHub liefert für maxcso nur Windows-Binärdateien, Arch baut es für Linux.
    local version pkg zv libdir tmp
    libdir="$DATA/lib/usr/lib/x86_64-linux-gnu"
    version="${MAXCSO_PKG_VERSION:-}"
    if [[ -z "$version" ]]; then
        version="$(curl -fsSL --max-time 30 'https://archlinux.org/packages/search/json/?name=maxcso' 2>/dev/null \
            | python3 -c 'import json,sys; r=json.load(sys.stdin)["results"][0]; print(r["pkgver"]+"-"+str(r["pkgrel"]))' 2>/dev/null)"
    fi
    version="${version:-1.13.0-4}"
    pkg="maxcso-$version-x86_64.pkg.tar.zst"
    tmp="$(mktemp -d)"
    mkdir -p "$DATA/bin" "$libdir"
    echo "lade maxcso $version (Arch-Binärpaket) …"
    if ! curl -fsSL --max-time 300 -o "$tmp/$pkg" "https://geo.mirror.pkgbuild.com/extra/os/x86_64/$pkg"; then
        echo "maxcso-Paket nicht ladbar" >&2
        rm -rf "$tmp"
        return 1
    fi
    if ! tar --zstd -xf "$tmp/$pkg" -C "$tmp"; then
        echo "maxcso-Paket ließ sich nicht entpacken" >&2
        rm -rf "$tmp"
        return 1
    fi
    install -m 0755 "$tmp/usr/bin/maxcso" "$DATA/bin/maxcso"
    # libzopfli fehlt in den meisten Systemen — aus dem passenden Arch-Paket mitnehmen
    zv="${ZOPFLI_PKG_VERSION:-}"
    if [[ -z "$zv" ]]; then
        zv="$(curl -fsSL --max-time 30 'https://archlinux.org/packages/search/json/?name=zopfli' 2>/dev/null \
            | python3 -c 'import json,sys; r=json.load(sys.stdin)["results"][0]; print(r["pkgver"]+"-"+str(r["pkgrel"]))' 2>/dev/null)"
    fi
    zv="${zv:-1.0.3-5}"
    if curl -fsSL --max-time 120 -o "$tmp/zopfli.pkg.tar.zst" \
            "https://geo.mirror.pkgbuild.com/extra/os/x86_64/zopfli-$zv-x86_64.pkg.tar.zst"; then
        mkdir -p "$tmp/zop"
        tar --zstd -xf "$tmp/zopfli.pkg.tar.zst" -C "$tmp/zop" 2>/dev/null || true
        install -m 0644 "$tmp"/zop/usr/lib/libzopfli.so.1* "$libdir/" 2>/dev/null || true
    fi
    rm -rf "$tmp"
    # maxcso --version liefert Rückgabewert 1, obwohl es funktioniert — Ausgabe prüfen
    # maxcso endet mit Rückgabewert 1; ohne das `|| true` würde pipefail die Prüfung kippen
    if { LD_LIBRARY_PATH="$libdir" "$DATA/bin/maxcso" --version 2>&1 || true; } | grep -q "maxcso v"; then
        LD_LIBRARY_PATH="$libdir" "$DATA/bin/maxcso" --version 2>&1 | head -1
        return 0
    fi
    echo "Paket-Binary läuft hier nicht — baue aus den Quellen" >&2
    return 1
}

fetch_maxcso() {
    fetch_maxcso_package && return 0
    build_maxcso_from_source
}

# Offizielles 7-Zip für Linux x64. Das Archiv enthält 7zz (dynamisch) und 7zzs
# (statisch gelinkt); mitgeliefert wird 7zzs als $DATA/bin/7zz, damit es ohne
# zusätzliche Bibliotheken läuft. Das System-7z (p7zip) wird nicht mehr gebraucht.
fetch_cdirip() {
    # Kein Paket in Debian/Arch/Fedora, keine Release-Assets — einziger Quellbau
    command -v gcc >/dev/null || {
        echo "cdirip wird aus dem Quelltext gebaut — dafür fehlt gcc (sudo apt install gcc)" >&2
        return 1
    }
    local tmp src
    tmp="$(mktemp -d)"
    mkdir -p "$DATA/bin"
    echo "lade cdirip-Quellen ($CDIRIP_COMMIT) …"
    if ! ( cd "$tmp" && curl -fsSL -o src.tar.gz \
            "https://github.com/jozip/cdirip/archive/$CDIRIP_COMMIT.tar.gz" && tar xzf src.tar.gz ); then
        echo "cdirip-Quellen ließen sich nicht laden" >&2
        rm -rf "$tmp"
        return 1
    fi
    src="$(echo "$tmp"/cdirip-*)"
    if ! ( cd "$src" && gcc -O2 -w -o cdirip *.c ); then
        echo "cdirip ließ sich nicht bauen" >&2
        rm -rf "$tmp"
        return 1
    fi
    install -m 0755 "$src/cdirip" "$DATA/bin/cdirip"
    rm -rf "$tmp"
    "$DATA/bin/cdirip" 2>&1 | head -1
}

fetch_7zip() {
    # Quelle: offizielles GitHub-Spiegel-Repository (ip7z/7zip)
    local version="${SEVENZIP_VERSION:-}"
    if [[ -z "$version" ]]; then
        version="$(curl -fsSL --max-time 30 https://api.github.com/repos/ip7z/7zip/releases/latest 2>/dev/null \
            | grep -oE '"tag_name":\s*"[^"]+"' | head -1 | cut -d'"' -f4)"
    fi
    version="${version:-26.06}"
    local url="https://github.com/ip7z/7zip/releases/download/$version/7z${version//./}-linux-x64.tar.xz"
    local tmp
    tmp="$(mktemp -d)"
    mkdir -p "$DATA/bin" "$DATA/7zip"
    echo "lade 7-Zip $version …"
    if ! curl -fsSL --max-time 300 -o "$tmp/7z.tar.xz" "$url"; then
        echo "7-Zip $version nicht ladbar ($url) — bitte mit: sudo apt install p7zip-full" >&2
        rm -rf "$tmp"
        return 1
    fi
    if ! ( cd "$tmp" && tar xJf 7z.tar.xz ); then
        echo "7-Zip-Archiv ließ sich nicht entpacken" >&2
        rm -rf "$tmp"
        return 1
    fi
    install -m 0755 "$tmp/7zzs" "$DATA/bin/7zz"
    install -m 0644 "$tmp/License.txt" "$DATA/7zip/License.txt" 2>/dev/null || true
    install -m 0644 "$tmp/readme.txt" "$DATA/7zip/readme.txt" 2>/dev/null || true
    printf '%s\n' "$version" > "$DATA/7zip/VERSION"
    rm -rf "$tmp"
    "$DATA/bin/7zz" --help 2>&1 | grep -m1 '7-Zip' || echo "7-Zip $version installiert"
}

fetch_ps3iso() {
    local tmp
    tmp="$(mktemp -d)"
    mkdir -p "$DATA/bin"
    if ! curl -fsSL -o "$tmp/ps3iso.zip" "$PS3ISO_URL"; then
        echo "ps3iso-utils ließen sich nicht laden" >&2
        rm -rf "$tmp"
        return 1
    fi
    if ! ( cd "$tmp" && unzip -q -o ps3iso.zip && tar xzf build.tar.gz ); then
        echo "ps3iso-utils: Archiv nicht lesbar" >&2
        rm -rf "$tmp"
        return 1
    fi
    # Die Archive legen je Werkzeug einen Unterordner an.
    for tool in makeps3iso extractps3iso patchps3iso splitps3iso; do
        if [[ -f "$tmp/$tool/$tool" ]]; then
            install -m 0755 "$tmp/$tool/$tool" "$DATA/bin/$tool"
        fi
    done
    rm -rf "$tmp"
    "$DATA/bin/extractps3iso" </dev/null 2>&1 | grep -m1 "EXTRACTPS3ISO" || echo "ps3iso-utils installiert"
}

unpack_zip() {  # $1 = Archiv, $2 = Zielordner (unzip, sonst Python)
    mkdir -p "$2"
    if command -v unzip >/dev/null; then
        unzip -o -q "$1" -d "$2"
    else
        python3 - "$1" "$2" <<'PYZIP'
import sys, zipfile
zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])
PYZIP
    fi
}

fetch_extract_xiso() {
    # Fertiges Binary aus dem GitHub-Release; Bauen aus den Quellen nur als Rückfall
    local tag url tmp
    tag="$(curl -fsSL --max-time 30 https://api.github.com/repos/XboxDev/extract-xiso/releases/latest 2>/dev/null \
        | grep -oE '"tag_name":\s*"[^"]+"' | head -1 | cut -d'"' -f4)"
    tag="${tag:-build-202609111233}"
    url="https://github.com/XboxDev/extract-xiso/releases/download/$tag/extract-xiso_Linux.zip"
    tmp="$(mktemp -d)"
    mkdir -p "$DATA/bin"
    echo "lade extract-xiso ($tag, Linux-Release) …"
    if curl -fsSL --max-time 300 -o "$tmp/x.zip" "$url" && unpack_zip "$tmp/x.zip" "$tmp/x" \
        && [[ -x "$tmp/x/extract-xiso" ]]; then
        install -m 0755 "$tmp/x/extract-xiso" "$DATA/bin/extract-xiso"
        rm -rf "$tmp"
        "$DATA/bin/extract-xiso" -v 2>&1 | head -1
        return 0
    fi
    rm -rf "$tmp"
    echo "Release nicht ladbar — baue aus den Quellen" >&2
    if [[ -x "$SRC/bin/extract-xiso" ]]; then
        install -m 0755 "$SRC/bin/extract-xiso" "$DATA/bin/extract-xiso"
        echo "extract-xiso übernommen: $SRC/bin/extract-xiso"
        return 0
    fi
    command -v cc >/dev/null || { echo "cc/gcc fehlt (sudo apt install build-essential)" >&2; return 1; }
    local build="$SRC/.build/extract-xiso"
    if [[ ! -f "$build/extract-xiso.c" ]]; then
        mkdir -p "$(dirname "$build")"
        command -v git >/dev/null || { echo "git fehlt (sudo apt install git)" >&2; return 1; }
        git clone --depth 1 https://github.com/xboxdev/extract-xiso.git "$build" || return 1
    fi
    cc -O2 -D__LINUX__ -o "$DATA/bin/extract-xiso" "$build/extract-xiso.c" || return 1
    echo "extract-xiso selbst gebaut: $DATA/bin/extract-xiso"
}

fetch_ps3dec() {
    # Rust-Release von Redrrx/ps3dec (MIT): ps3dec-x86_64-unknown-linux-gnu.tar.gz
    # enthält ./ps3dec, ./LICENSE, ./README.md. Lizenz liegt danach neben dem Binary.
    local tag url tmp
    tag="$(curl -fsSL --max-time 30 https://api.github.com/repos/Redrrx/ps3dec/releases/latest 2>/dev/null \
        | grep -oE '"tag_name":\s*"[^"]+"' | head -1 | cut -d'"' -f4)"
    tag="${tag:-v3.0.0}"
    url="https://github.com/Redrrx/ps3dec/releases/download/$tag/ps3dec-x86_64-unknown-linux-gnu.tar.gz"
    tmp="$(mktemp -d)"
    mkdir -p "$DATA/bin"
    echo "lade ps3dec ($tag, Linux-Release) …"
    if curl -fsSL --max-time 300 -o "$tmp/p.tar.gz" "$url" \
        && tar xzf "$tmp/p.tar.gz" -C "$tmp" && [[ -x "$tmp/ps3dec" ]]; then
        install -m 0755 "$tmp/ps3dec" "$DATA/bin/ps3dec"
        install -m 0644 "$tmp/LICENSE" "$DATA/bin/ps3dec-LICENSE.txt" 2>/dev/null || true
        rm -rf "$tmp"
        "$DATA/bin/ps3dec" --version 2>&1 | head -1
        return 0
    fi
    rm -rf "$tmp"
    echo "ps3dec-Release nicht ladbar ($url)" >&2
    return 1
}

if [[ "${1:-}" == "--tools" ]]; then
    mkdir -p "$DATA/bin"
    shift
    ONLY=("$@")
    # Ohne Argumente werden alle Werkzeuge geholt, sonst nur die genannten
    # (./install.sh --tools 7z). "7z"/"7zip" bezeichnen dasselbe Werkzeug.
    want() {
        [[ ${#ONLY[@]} -eq 0 ]] && return 0
        local name
        for name in "${ONLY[@]}"; do
            [[ "$name" == "$1" ]] && return 0
            if [[ "$1" == "7z" && ( "$name" == "7zip" || "$name" == "p7zip" ) ]]; then
                return 0
            fi
        done
        return 1
    }
    if want chdman; then fetch_chdman || true; fi
    if want wit; then fetch_wit || true; fi
    if want dolphin-tool; then fetch_dolphin || true; fi
    if want xorriso; then fetch_xorriso || true; fi
    if want psxpackager; then fetch_psxpackager || true; fi
    if want maxcso; then fetch_maxcso || true; fi
    if want ps3iso; then fetch_ps3iso || true; fi
    if want cdirip; then fetch_cdirip || true; fi
    if want 7z; then fetch_7zip || true; fi
    if want ps3dec; then fetch_ps3dec || true; fi
    if want extract-xiso; then fetch_extract_xiso || true; fi
    echo "Werkzeuge liegen in $DATA/bin — Status prüfen mit: retrosuite --list-tools"
    exit 0
fi

[[ -x "$PYTHON" ]] || { echo "Python fehlt: $PYTHON" >&2; exit 1; }

mkdir -p "$DATA" "$DATA/bin" "$DATA/assets" "$HOME/.local/bin" "$(dirname "$DESKTOP")" "$ICON_DIR"
# Der Werkzeugdialog ruft diesen Installer auf — er muss also neben dem Programm liegen
install -m 0755 "$SRC/install.sh" "$DATA/install.sh"

# --- Python environment ------------------------------------------------
if ! "$VENV/bin/python" -c 'import PySide6' >/dev/null 2>&1; then
    echo "Richte Python-Umgebung ein ($DATA/venv) …"
    rm -rf "$VENV"
    "$PYTHON" -m venv --without-pip "$VENV"
    if "$VENV/bin/python" -m ensurepip --upgrade >/dev/null 2>&1; then
        "$VENV/bin/python" -m pip install --quiet "$PYSIDE"
    elif command -v pip >/dev/null 2>&1 && pip --python "$VENV/bin/python" install --quiet "$PYSIDE"; then
        :
    else
        cat >&2 <<'EOF'
PySide6 konnte nicht installiert werden.
Bitte einmalig ausführen:
    sudo apt install python3-venv python3-pip
und danach install.sh erneut starten.
EOF
        exit 1
    fi
fi
"$VENV/bin/python" -c 'import PySide6; print("PySide6", PySide6.__version__)' || exit 1

# --- Qt 6.5+ needs libxcb-cursor0; bundle it if the system lacks it ----
if ! ldconfig -p 2>/dev/null | grep -q 'libxcb-cursor\.so\.0'; then
    echo "libxcb-cursor0 fehlt — lege es nach $DATA/lib"
    mkdir -p "$DATA/lib"
    tmp="$(mktemp -d)"
    if ( cd "$tmp" && apt-get download libxcb-cursor0 >/dev/null 2>&1 && dpkg-deb -x ./*.deb "$DATA/lib" ); then
        echo "libxcb-cursor0 mitgeliefert (kein sudo nötig)"
    else
        echo "WARNUNG: libxcb-cursor0 konnte nicht geholt werden." >&2
        echo "         Bitte ausführen: sudo apt install libxcb-cursor0" >&2
    fi
    rm -rf "$tmp"
fi

# --- application files -------------------------------------------------
rm -rf "$DATA/retrosuite"
cp -r "$SRC/retrosuite" "$DATA/retrosuite"
find "$DATA/retrosuite" -name '__pycache__' -type d -prune -exec rm -rf {} +
install -m 0644 "$SRC/assets/retrosuite.svg" "$DATA/assets/"
install -m 0644 "$SRC/README.md" "$DATA/README.md" 2>/dev/null || true

# --- extract-xiso ------------------------------------------------------
fetch_extract_xiso

# --- launcher, icon, desktop entry ------------------------------------
cat > "$HOME/.local/bin/retrosuite" <<EOF
#!/bin/sh
cd "$DATA" || exit 1
LIBDIR="$DATA/lib/usr/lib/x86_64-linux-gnu"
if [ -d "\$LIBDIR" ]; then
    LD_LIBRARY_PATH="\$LIBDIR\${LD_LIBRARY_PATH:+:\$LD_LIBRARY_PATH}"
    export LD_LIBRARY_PATH
fi
exec "$VENV/bin/python" -m retrosuite "\$@"
EOF
chmod 0755 "$HOME/.local/bin/retrosuite"
install -m 0644 "$SRC/assets/retrosuite.svg" "$ICON_DIR/retrosuite.svg"

cat > "$DESKTOP" <<EOF
[Desktop Entry]
Type=Application
Name=Retro Suite
Comment=Discs und ROMs erkennen, umwandeln und prüfen (XISO, CHD, PBP, RVZ, CSO, N64, SNES …)
Exec=$HOME/.local/bin/retrosuite %F
Icon=retrosuite
Terminal=false
Categories=Utility;FileTools;
MimeType=application/x-cd-image;application/x-iso9660-image;
Keywords=iso;xiso;chd;pbp;rvz;cso;disc;image;rom;n64;snes;
StartupWMClass=retrosuite
EOF

gtk-update-icon-cache -f -t "$HOME/.local/share/icons/hicolor" >/dev/null 2>&1 || true
update-desktop-database "$HOME/.local/share/applications" >/dev/null 2>&1 || true

echo
echo "Installiert:"
echo "  Start:     $HOME/.local/bin/retrosuite"
echo "  Programm:  $DATA"
echo "  Menü:      Retro Suite (Utility)"
case ":$PATH:" in
    *":$HOME/.local/bin:"*) ;;
    *) echo "  Hinweis:   ~/.local/bin liegt nicht im PATH — Aufruf über $HOME/.local/bin/retrosuite" ;;
esac
