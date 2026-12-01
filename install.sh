#!/usr/bin/env bash
set -euo pipefail

SRC_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
CFG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/pkgclean"
APP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"

(( EUID != 0 )) || { echo "Run with: bash install.sh (not sudo)." >&2; exit 1; }
command -v pacman >/dev/null 2>&1 || { echo "Error: pacman not found (Arch/CachyOS required)." >&2; exit 1; }
command -v sudo   >/dev/null 2>&1 || { echo "Error: sudo is required to install dependencies and system files." >&2; exit 1; }
sudo -v || { echo "Error: working sudo access is required." >&2; exit 1; }

MISSING=()
command -v python3   >/dev/null 2>&1 || MISSING+=(python)
command -v pactree   >/dev/null 2>&1 || MISSING+=(pacman-contrib)
command -v trash-put >/dev/null 2>&1 || MISSING+=(trash-cli)
[[ -f /usr/share/icons/hicolor/index.theme ]] || MISSING+=(hicolor-icon-theme)
if (( ${#MISSING[@]} )); then
  echo "Installing missing dependencies: ${MISSING[*]}"
  sudo pacman -S --needed -- "${MISSING[@]}"
fi

sudo install -Dm 755 "$SRC_DIR/pkgclean"                 /usr/local/bin/pkgclean
sudo install -Dm 755 "$SRC_DIR/pkgclean-tui.py"          /usr/local/lib/pkgclean-tui.py
sudo install -Dm 644 "$SRC_DIR/hooks/pkgclean-pre.hook"  /etc/pacman.d/hooks/pkgclean-pre.hook
sudo install -Dm 644 "$SRC_DIR/hooks/pkgclean-post.hook" /etc/pacman.d/hooks/pkgclean-post.hook

if [[ -f "$SRC_DIR/assets/pkgclean.png" ]]; then
  sudo rm -f /usr/share/icons/hicolor/scalable/apps/pkgclean.svg
  sudo install -Dm 644 "$SRC_DIR/assets/pkgclean.png" /usr/share/icons/hicolor/256x256/apps/pkgclean.png
elif [[ -f "$SRC_DIR/assets/pkgclean.svg" ]]; then
  sudo rm -f /usr/share/icons/hicolor/256x256/apps/pkgclean.png
  sudo install -Dm 644 "$SRC_DIR/assets/pkgclean.svg" /usr/share/icons/hicolor/scalable/apps/pkgclean.svg
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
  sudo gtk-update-icon-cache -f -t /usr/share/icons/hicolor 2>/dev/null || true
fi

mkdir -p "$APP_DIR" "$CFG_DIR/themes"
if command -v kitty >/dev/null 2>&1; then
  install -m 644 "$SRC_DIR/pkgclean.desktop" "$APP_DIR/pkgclean.desktop"
else
  sed -e 's|^Exec=.*|Exec=pkgclean|' -e 's|^Terminal=false|Terminal=true|' \
    "$SRC_DIR/pkgclean.desktop" > "$APP_DIR/pkgclean.desktop"
  chmod 644 "$APP_DIR/pkgclean.desktop"
fi
if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$APP_DIR" 2>/dev/null || true
fi

if [[ -f "$SRC_DIR/config/config.toml" && ! -e "$CFG_DIR/config.toml" ]]; then
  install -m 644 "$SRC_DIR/config/config.toml" "$CFG_DIR/config.toml"
fi
if [[ -d "$SRC_DIR/config/themes" ]]; then
  find "$SRC_DIR/config/themes" -maxdepth 1 -type f -name '*.toml' -exec install -m 644 {} "$CFG_DIR/themes/" \;
fi

bash -n /usr/local/bin/pkgclean
python3 -B -c "import py_compile, tempfile, os
fd, p = tempfile.mkstemp(prefix='pkgclean-chk-', suffix='.pyc', dir='/tmp')
os.close(fd)
try:
    py_compile.compile('/usr/local/lib/pkgclean-tui.py', cfile=p, doraise=True)
finally:
    if os.path.exists(p): os.remove(p)"

echo "Installed cleanly: $(pkgclean --version)"
