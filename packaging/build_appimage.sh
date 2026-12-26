#!/usr/bin/env bash
# Build a portable x86_64 AppImage for SonWav.
# Usage: ./packaging/build_appimage.sh
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION="$(sed -n 's/^__version__ = "\([^"]*\)"/\1/p' "$PROJECT_DIR/sonwav/__init__.py")"
ARCH="x86_64"
OUT="$PROJECT_DIR/SonWav-${VERSION}-${ARCH}.AppImage"
BUILD_DIR="${SONWAV_APPIMAGE_BUILD:-$PROJECT_DIR/build}"
APPDIR="$BUILD_DIR/AppDir"

TOOL="${APPIMAGETOOL:-}"
if [[ -z "$TOOL" ]]; then
  TOOL="$BUILD_DIR/appimagetool-x86_64.AppImage"
  if [[ ! -x "$TOOL" ]]; then
    mkdir -p "$BUILD_DIR"
    curl -fsSL \
      "https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage" \
      -o "$TOOL"
    chmod +x "$TOOL"
  fi
fi

rm -rf "$APPDIR"
mkdir -p "$APPDIR/usr/share/sonwav" \
         "$APPDIR/usr/share/applications" \
         "$APPDIR/usr/share/icons/hicolor/512x512/apps" \
         "$APPDIR/usr/share/doc/sonwav"

cp "$PROJECT_DIR/main.py" "$APPDIR/usr/share/sonwav/main.py"
(
  cd "$PROJECT_DIR"
  find sonwav -type f \
    ! -path '*/__pycache__/*' \
    ! -name '*.pyc' \
    -exec cp --parents {} "$APPDIR/usr/share/sonwav/" \;
)
cp "$PROJECT_DIR/README.md" "$APPDIR/usr/share/doc/sonwav/README.md"
cp "$PROJECT_DIR/sonwav.desktop" \
  "$APPDIR/usr/share/applications/io.github.sonwav.Player.desktop"
cp "$PROJECT_DIR/sonwav/assets/sonwav.png" \
  "$APPDIR/usr/share/icons/hicolor/512x512/apps/io.github.sonwav.Player.png"

cat > "$APPDIR/AppRun" <<'EOF'
#!/bin/sh
# Portable SonWav launcher: uses the host Python/GTK/GStreamer stack.
APPDIR="$(CDPATH= cd -- "$(dirname -- "$(readlink -f "$0")")" && pwd)"
export PYTHONPATH="$APPDIR/usr/share/sonwav${PYTHONPATH:+:$PYTHONPATH}"
export XDG_DATA_DIRS="$APPDIR/usr/share${XDG_DATA_DIRS:+:$XDG_DATA_DIRS}"
exec python3 "$APPDIR/usr/share/sonwav/main.py" "$@"
EOF
chmod 755 "$APPDIR/AppRun"

cat > "$APPDIR/io.github.sonwav.Player.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Name=SonWav
Comment=Offline Linux Music Player
Exec=AppRun
Icon=io.github.sonwav.Player
Terminal=false
Categories=AudioVideo;Audio;Player;
StartupWMClass=io.github.sonwav.Player
EOF
cp "$APPDIR/io.github.sonwav.Player.desktop" "$APPDIR/usr/share/applications/"
cp "$PROJECT_DIR/sonwav/assets/sonwav.png" "$APPDIR/io.github.sonwav.Player.png"
cp "$PROJECT_DIR/sonwav/assets/sonwav.png" "$APPDIR/.DirIcon"

find "$APPDIR" -type d -exec chmod 755 {} +
find "$APPDIR" -type f -exec chmod 644 {} +
chmod 755 "$APPDIR/AppRun"

ARCH="$ARCH" "$TOOL" --appimage-extract-and-run "$APPDIR" "$OUT"
echo "Built: $OUT"
