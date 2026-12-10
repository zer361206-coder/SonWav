#!/usr/bin/env bash
# Build an installable .deb for SonWav. Run from anywhere:
#   ./packaging/build_deb.sh
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION="$(sed -n 's/^__version__ = "\([^"]*\)"/\1/p' "$PROJECT_DIR/sonwav/__init__.py")"
DEB_NAME="sonwav_${VERSION}.deb"
DEB_PATH="$PROJECT_DIR/$DEB_NAME"

BUILD_DIR="$(mktemp -d /tmp/sonwav-deb.XXXXXX)"
trap 'rm -rf "$BUILD_DIR"' EXIT
ROOT="$BUILD_DIR/root"

mkdir -p "$ROOT/DEBIAN" \
         "$ROOT/usr/bin" \
         "$ROOT/usr/share/sonwav" \
         "$ROOT/usr/share/applications" \
         "$ROOT/usr/share/icons/hicolor/512x512/apps" \
         "$ROOT/usr/share/doc/sonwav"

cat > "$ROOT/DEBIAN/control" <<EOF
Package: sonwav
Version: ${VERSION}
Section: sound
Priority: optional
Architecture: all
Depends: python3 (>= 3.11), python3-gi, gir1.2-gtk-4.0, gir1.2-adw-1,
 gir1.2-gstreamer-1.0, python3-gst-1.0, python3-mutagen, python3-pil,
 gstreamer1.0-plugins-base, gstreamer1.0-plugins-good
Recommends: gstreamer1.0-plugins-bad, gstreamer1.0-libav
Maintainer: SonWav <sonwav@localhost>
Description: lightweight offline music player for Linux
 SonWav is an offline music player built with GTK 4 and libadwaita.
 It scans a local library, manages playlists and queue, plays audio via
 GStreamer, and shows synchronised lyrics in a full-screen view.
EOF

cat > "$ROOT/DEBIAN/postinst" <<'EOF'
#!/bin/sh
set -e
if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database /usr/share/applications >/dev/null 2>&1 || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
  gtk-update-icon-cache -q /usr/share/icons/hicolor >/dev/null 2>&1 || true
fi
EOF
cat > "$ROOT/DEBIAN/postrm" <<'EOF'
#!/bin/sh
set -e
if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database /usr/share/applications >/dev/null 2>&1 || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
  gtk-update-icon-cache -q /usr/share/icons/hicolor >/dev/null 2>&1 || true
fi
EOF
chmod 755 "$ROOT/DEBIAN/postinst" "$ROOT/DEBIAN/postrm"

cp "$PROJECT_DIR/main.py" "$ROOT/usr/share/sonwav/main.py"
cp "$PROJECT_DIR/README.md" "$ROOT/usr/share/doc/sonwav/README.md"
cp "$PROJECT_DIR/sonwav.desktop" "$ROOT/usr/share/applications/io.github.sonwav.Player.desktop"
cp "$PROJECT_DIR/sonwav/assets/sonwav.png" "$ROOT/usr/share/icons/hicolor/512x512/apps/io.github.sonwav.Player.png"
cp "$PROJECT_DIR/packaging/sonwav" "$ROOT/usr/bin/sonwav"
chmod 755 "$ROOT/usr/bin/sonwav"

# Ship only source: no local venv, bytecode or test caches.
(
  cd "$PROJECT_DIR"
  find sonwav -type f \
    ! -path '*/__pycache__/*' \
    ! -name '*.pyc' \
    -exec cp --parents {} "$ROOT/usr/share/sonwav/" \;
)

# Normalise permissions: source files inherit the user's umask (002 here),
# which would otherwise ship world-writable directories in the package.
find "$ROOT" -type d -exec chmod 755 {} +
find "$ROOT/usr/share" -type f -exec chmod 644 {} +
chmod 644 "$ROOT/DEBIAN/control"
chmod 755 "$ROOT/usr/bin/sonwav" "$ROOT/DEBIAN/postinst" "$ROOT/DEBIAN/postrm"

dpkg-deb --build --root-owner-group "$ROOT" "$DEB_PATH"
echo "Built: $DEB_PATH"
