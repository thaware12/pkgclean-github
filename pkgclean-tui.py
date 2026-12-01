#!/usr/bin/env python3
"""pkgclean 0.6.2 - btop-style TUI with TOML themes, mouse support, PTY runner & audit."""

import codecs
import datetime
import fcntl
import os
import pty
import re
import select
import shlex
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import termios
import textwrap
import time

try:
    import curses
except ImportError:
    print("pkgclean: Python curses support is unavailable; use CLI commands (pkgclean --help).", file=sys.stderr)
    sys.exit(1)

try:
    import tomllib
except ImportError:
    tomllib = None

VERSION = "0.6.2"
PKGCLEAN_BIN = os.environ.get("PKGCLEAN_BIN", "/usr/local/bin/pkgclean")
ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
VALID_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9@._+-]*$")
THEME_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,39}$")
STRIP_SUFFIX_RE = re.compile(r"-(bin|git|hg|svn|appimage|nightly|beta|dev|stable)$", re.I)
SIZE_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*(bytes?|[KMGT]?i?B)", re.I)
CTRL_UP_RE = re.compile(r"^(\[1;5(:[12])?A|\[5A|O5A)$")
CTRL_DN_RE = re.compile(r"^(\[1;5(:[12])?B|\[5B|O5B)$")

TABS = ["All", "Pacman", "Foreign", "Flatpak", "AppMan", "AppImage"]
TABS_COMPACT = ["All", "Pac", "Fgn", "Fpk", "AppM", "AImg"]
VIEW_MODES = ["Applications", "Pacman:Explicit + Other", "Pacman:All + Other"]
VIEW_NOTCHES = [("¹apps", 0), ("²explicit", 0), ("³all", 0)]
SORT_MODES = ["name", "size", "source"]
SORT_LABELS = {"name": "← name →", "size": "← size ↓ →", "source": "← source →"}
AUDIT_TABS = ["All", "Orphans", "Cache", "Leftovers", "Trash", "Links", "System"]

PROTECTED_COMPONENTS = {
    "downloads", "documents", "pictures", "videos", "music", "desktop",
    ".ssh", ".gnupg", ".pki", ".password-store",
}
PROTECTED_TOP_ENTRIES = PROTECTED_COMPONENTS | {
    ".local", ".config", ".cache", ".var", ".zshrc", ".bashrc",
    ".bash_profile", ".profile", ".zprofile", ".zshenv",
    ".inputrc", ".gitconfig", ".xresources",
}

# Core OS/XDG/desktop directories never flagged as unmatched leftover candidates in Audit
AUDIT_SYSTEM_ALLOW = {
    "applications", "autostart", "icons", "themes", "fonts", "trash", "mime",
    "dconf", "pulse", "pipewire", "wireplumber", "systemd", "dbus-1",
    "glib-2.0", "gtk-2.0", "gtk-3.0", "gtk-4.0", "fontconfig", "thumbnails",
    "mesa_shader_cache", "mesa_shader_cache_db", "nvidia", "nv", "vulkan",
    "keyrings", "gvfs-metadata", "recently-used.xbel", "user-dirs.dirs",
    "user-dirs.locale", "environment.d", "menus", "desktop-directories",
    "gstreamer-1.0", "ca-certificates", "certificates", "pki", "nssdb",
    "sounds", "color", "icc", "wayland-sessions", "xsessions",
    "shader-cache", "radv_builtin_shaders", "radv_builtin_shaders64",
    "pkgclean", "flatpak", "appman", "shoji", "shojiwm", "shoji_wm",
    "shoji-bar", "shoji-bar-4", "xcompose", "fish", "zsh", "bash",
    "kdedefaults", "xdg-desktop-portal", "ibus", "fcitx", "fcitx5", "imsettings",
    "procps", "lesshst", "wget-hsts", "python_history", "bash_history",
    "zsh_history", "history", "gvfs", "doc", "info", "man", "locale",
    "bash-completion", "zsh-completions", "wireplumber-state", "alsa",
    "qtproject.conf", "trolltech.conf", "mimeapps.list", "pavucontrol.ini",
}

SIZE_MULT = {
    "b": 1, "byte": 1, "bytes": 1, "kb": 1000, "kib": 1024, "mb": 1000**2, "mib": 1024**2,
    "gb": 1000**3, "gib": 1024**3, "tb": 1000**4, "tib": 1024**4,
}

BOX_SETS = {
    "rounded": ("╭", "╮", "╰", "╯", "─", "│", "┐", "┌", "┘", "└"),
    "sharp":   ("┌", "┐", "└", "┘", "─", "│", "┐", "┌", "┘", "└"),
    "double":  ("╔", "╗", "╚", "╝", "═", "║", "╗", "╔", "╝", "╚"),
    "heavy":   ("┏", "┓", "┗", "┛", "━", "┃", "┓", "┏", "┛", "┗"),
    "ascii":   ("+", "+", "+", "+", "-", "|", "[", "]", "[", "]"),
}

METER_SETS = {
    "braille": ("⣀", "⣤", "⣶", "⣿"),
    "blocks":  ("░", "▒", "▓", "█"),
    "bars":    ("▁", "▃", "▅", "█"),
    "dots":    ("·", "∘", "○", "●"),
}

NAMED_COLORS = {
    "default": -1, "transparent": -1, "none": -1,
    "black": 0, "red": 1, "green": 2, "yellow": 3,
    "blue": 4, "magenta": 5, "cyan": 6, "white": 7,
}

BUILTIN_THEMES = {
    "btop-crimson": {
        "description": "Classic btop++ charcoal frames, crimson bar & sage-coral meters",
        "colors": {
            "bg": -1, "border": 240, "border_act": 246, "border_sel": 132,
            "title": 253, "hotkey": 167, "dim": 243, "text": 252,
            "row_cur_fg": 255, "row_cur_bg": 88,
            "row_sel_fg": 255, "row_sel_bg": 53,
            "row_marked": 114,
            "meter_low": 108, "meter_mid": 179, "meter_high": 167, "meter_empty": 238,
            "badge_pac": 109, "badge_fgn": 176, "badge_fp": 110,
            "badge_appm": 179, "badge_aimg": 114, "badge_dep": 243,
            "warn": 179, "err": 167, "ok": 114,
            "tab_act_fg": 255, "tab_act_bg": 238,
            "search_fg": 255, "search_bg": 237,
            "term_border": 167, "term_title": 253,
        },
        "style": {
            "box": "rounded", "meter": "braille", "notch": True,
            "mark_char": "✓", "pointer": "▸", "scrollbar": "┃",
            "show_dashboard": True,
        },
    },
    "catppuccin-mocha": {
        "description": "Soft pastel Mocha palette (mauve, sapphire, green, peach)",
        "colors": {
            "bg": -1, "border": "#45475a", "border_act": "#89b4fa", "border_sel": "#cba6f7",
            "title": "#cdd6f4", "hotkey": "#f38ba8", "dim": "#6c7086", "text": "#cdd6f4",
            "row_cur_fg": "#1e1e2e", "row_cur_bg": "#cba6f7",
            "row_sel_fg": "#1e1e2e", "row_sel_bg": "#f38ba8",
            "row_marked": "#a6e3a1",
            "meter_low": "#a6e3a1", "meter_mid": "#f9e2af", "meter_high": "#f38ba8", "meter_empty": "#313244",
            "badge_pac": "#89dceb", "badge_fgn": "#cba6f7", "badge_fp": "#89b4fa",
            "badge_appm": "#fab387", "badge_aimg": "#a6e3a1", "badge_dep": "#6c7086",
            "warn": "#f9e2af", "err": "#f38ba8", "ok": "#a6e3a1",
            "tab_act_fg": "#1e1e2e", "tab_act_bg": "#89b4fa",
            "search_fg": "#cdd6f4", "search_bg": "#313244",
            "term_border": "#cba6f7", "term_title": "#cdd6f4",
        },
        "style": {
            "box": "rounded", "meter": "braille", "notch": True,
            "mark_char": "✓", "pointer": "▸", "scrollbar": "┃",
            "show_dashboard": True,
        },
    },
    "tokyo-night": {
        "description": "Crisp electric blue, cyan & magenta Tokyo Night aesthetic",
        "colors": {
            "bg": -1, "border": "#3b4261", "border_act": "#7aa2f7", "border_sel": "#bb9af7",
            "title": "#c0caf5", "hotkey": "#f7768e", "dim": "#565f89", "text": "#c0caf5",
            "row_cur_fg": "#c0caf5", "row_cur_bg": "#283457",
            "row_sel_fg": "#1a1b26", "row_sel_bg": "#bb9af7",
            "row_marked": "#9ece6a",
            "meter_low": "#73daca", "meter_mid": "#e0af68", "meter_high": "#f7768e", "meter_empty": "#292e42",
            "badge_pac": "#7dcfff", "badge_fgn": "#bb9af7", "badge_fp": "#7aa2f7",
            "badge_appm": "#ff9e64", "badge_aimg": "#9ece6a", "badge_dep": "#565f89",
            "warn": "#e0af68", "err": "#f7768e", "ok": "#9ece6a",
            "tab_act_fg": "#1a1b26", "tab_act_bg": "#7aa2f7",
            "search_fg": "#c0caf5", "search_bg": "#292e42",
            "term_border": "#7dcfff", "term_title": "#c0caf5",
        },
        "style": {
            "box": "rounded", "meter": "braille", "notch": True,
            "mark_char": "✓", "pointer": "▸", "scrollbar": "┃",
            "show_dashboard": True,
        },
    },
    "gruvbox-dark": {
        "description": "Warm retro Gruvbox (amber, aqua, olive, terracotta)",
        "colors": {
            "bg": -1, "border": "#504945", "border_act": "#a89984", "border_sel": "#d3869b",
            "title": "#ebdbb2", "hotkey": "#fe8019", "dim": "#928374", "text": "#ebdbb2",
            "row_cur_fg": "#ebdbb2", "row_cur_bg": "#9d0006",
            "row_sel_fg": "#282828", "row_sel_bg": "#d79921",
            "row_marked": "#b8bb26",
            "meter_low": "#b8bb26", "meter_mid": "#fabd2f", "meter_high": "#fb4934", "meter_empty": "#3c3836",
            "badge_pac": "#8ec07c", "badge_fgn": "#d3869b", "badge_fp": "#83a598",
            "badge_appm": "#fe8019", "badge_aimg": "#b8bb26", "badge_dep": "#928374",
            "warn": "#fabd2f", "err": "#fb4934", "ok": "#b8bb26",
            "tab_act_fg": "#282828", "tab_act_bg": "#d79921",
            "search_fg": "#ebdbb2", "search_bg": "#3c3836",
            "term_border": "#fe8019", "term_title": "#ebdbb2",
        },
        "style": {
            "box": "sharp", "meter": "blocks", "notch": True,
            "mark_char": "✓", "pointer": "▸", "scrollbar": "┃",
            "show_dashboard": True,
        },
    },
    "nord": {
        "description": "Arctic frost blues, snow white & aurora accents",
        "colors": {
            "bg": -1, "border": "#4c566a", "border_act": "#88c0d0", "border_sel": "#b48ead",
            "title": "#eceff4", "hotkey": "#bf616a", "dim": "#616e88", "text": "#e5e9f0",
            "row_cur_fg": "#eceff4", "row_cur_bg": "#434c5e",
            "row_sel_fg": "#2e3440", "row_sel_bg": "#b48ead",
            "row_marked": "#a3be8c",
            "meter_low": "#a3be8c", "meter_mid": "#ebcb8b", "meter_high": "#bf616a", "meter_empty": "#3b4252",
            "badge_pac": "#88c0d0", "badge_fgn": "#b48ead", "badge_fp": "#81a1c1",
            "badge_appm": "#d08770", "badge_aimg": "#a3be8c", "badge_dep": "#616e88",
            "warn": "#ebcb8b", "err": "#bf616a", "ok": "#a3be8c",
            "tab_act_fg": "#2e3440", "tab_act_bg": "#88c0d0",
            "search_fg": "#eceff4", "search_bg": "#3b4252",
            "term_border": "#88c0d0", "term_title": "#eceff4",
        },
        "style": {
            "box": "rounded", "meter": "braille", "notch": True,
            "mark_char": "✓", "pointer": "▸", "scrollbar": "┃",
            "show_dashboard": True,
        },
    },
    "cyber-emerald": {
        "description": "High-contrast obsidian & emerald green terminal look",
        "colors": {
            "bg": -1, "border": 239, "border_act": 42, "border_sel": 48,
            "title": 255, "hotkey": 48, "dim": 242, "text": 252,
            "row_cur_fg": 16, "row_cur_bg": 42,
            "row_sel_fg": 16, "row_sel_bg": 50,
            "row_marked": 48,
            "meter_low": 42, "meter_mid": 220, "meter_high": 196, "meter_empty": 237,
            "badge_pac": 44, "badge_fgn": 177, "badge_fp": 39,
            "badge_appm": 220, "badge_aimg": 48, "badge_dep": 242,
            "warn": 220, "err": 196, "ok": 48,
            "tab_act_fg": 16, "tab_act_bg": 42,
            "search_fg": 255, "search_bg": 236,
            "term_border": 42, "term_title": 255,
        },
        "style": {
            "box": "heavy", "meter": "bars", "notch": True,
            "mark_char": "●", "pointer": "▸", "scrollbar": "┃",
            "show_dashboard": True,
        },
    },
}


# ------------------------------------------------------- theme & config engine
def rgb_to_xterm256(r, g, b):
    levels = (0, 95, 135, 175, 215, 255)
    best_idx = 16
    best_dist = 10**9
    for ri, rv in enumerate(levels):
        for gi, gv in enumerate(levels):
            for bi, bv in enumerate(levels):
                d = (r - rv) ** 2 + (g - gv) ** 2 + (b - bv) ** 2
                if d < best_dist:
                    best_dist = d
                    best_idx = 16 + 36 * ri + 6 * gi + bi
    for i in range(24):
        gv = 8 + i * 10
        d = (r - gv) ** 2 + (g - gv) ** 2 + (b - gv) ** 2
        if d < best_dist:
            best_dist = d
            best_idx = 232 + i
    return best_idx


def resolve_color(val, fallback):
    if isinstance(val, int):
        return val if -1 <= val <= 255 else fallback
    if isinstance(val, str):
        s = val.strip().lower()
        if s in NAMED_COLORS:
            return NAMED_COLORS[s]
        if s.startswith("#") and len(s) == 7:
            try:
                return rgb_to_xterm256(int(s[1:3], 16), int(s[3:5], 16), int(s[5:7], 16))
            except ValueError:
                return fallback
        if s.startswith("#") and len(s) == 4:
            try:
                return rgb_to_xterm256(int(s[1] * 2, 16), int(s[2] * 2, 16), int(s[3] * 2, 16))
            except ValueError:
                return fallback
        try:
            n = int(s)
            if -1 <= n <= 255:
                return n
        except ValueError:
            pass
    return fallback


def get_config_paths():
    home = os.environ.get("HOME", "")
    home_real = os.path.realpath(home) if home else ""
    home_norm = os.path.normpath(home) if home else ""
    xdg_cfg = os.environ.get("XDG_CONFIG_HOME", "")
    if xdg_cfg and os.path.isabs(xdg_cfg):
        xn = os.path.normpath(xdg_cfg)
        if home_norm and xn.startswith(home_norm + os.sep):
            cfg_root = os.path.join(home_real, os.path.relpath(xn, home_norm))
        else:
            cfg_root = xn
    else:
        cfg_root = os.path.join(home_real, ".config") if home_real else ""
    if not home_real or not cfg_root.startswith(home_real + os.sep):
        cfg_root = os.path.join(home_real, ".config") if home_real else ""
    base = os.path.join(cfg_root, "pkgclean") if cfg_root else ""
    return base, os.path.join(base, "config.toml") if base else "", os.path.join(base, "themes") if base else ""


def validate_config_write_path(target_path):
    """Verify every existing component from HOME down to target_path is non-symlink, safe & same-mount."""
    home = os.environ.get("HOME", "")
    home_real = os.path.realpath(home) if home else ""
    if not home_real or not target_path:
        return False, "HOME is not set"
    norm = os.path.normpath(target_path)
    if not norm.startswith(home_real + os.sep):
        return False, "Refusing to write config outside HOME"
    rel = os.path.relpath(norm, home_real)
    cur = home_real
    last_existing = home_real
    for part in rel.split(os.sep):
        if part in ("", "."):
            continue
        cur = os.path.join(cur, part)
        if os.path.islink(cur):
            return False, f"Refusing to follow symlinked path: {cur}"
        if os.path.exists(cur):
            last_existing = cur
    real_p = os.path.realpath(norm)
    if not real_p.startswith(home_real + os.sep) or is_protected_home_path(real_p, home_real, check_top_level=True):
        return False, "Refusing to write inside a protected directory"
    if not is_same_mount(os.path.realpath(last_existing), home_real):
        return False, "Refusing to write config on a different mounted filesystem"
    return True, real_p


def merge_theme_spec(base_spec, custom_data, source_label="custom"):
    merged_colors = dict(base_spec["colors"])
    merged_style = dict(base_spec["style"])
    if isinstance(custom_data.get("colors"), dict):
        merged_colors.update(custom_data["colors"])
    if isinstance(custom_data.get("style"), dict):
        merged_style.update(custom_data["style"])
    return {
        "description": str(custom_data.get("description") or f"Custom theme ({source_label})"),
        "source": source_label,
        "colors": merged_colors,
        "style": merged_style,
    }


def load_all_themes():
    themes = {}
    base_default = BUILTIN_THEMES["btop-crimson"]
    for name, spec in BUILTIN_THEMES.items():
        themes[name] = merge_theme_spec(base_default, spec, source_label="built-in")

    _, _, themes_dir = get_config_paths()
    if tomllib and themes_dir and os.path.isdir(themes_dir) and not os.path.islink(themes_dir):
        try:
            entries = sorted(os.scandir(themes_dir), key=lambda e: e.name.lower())
            for entry in entries:
                if not entry.name.endswith(".toml") or entry.is_symlink():
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
                tname = entry.name[:-5]
                if not THEME_NAME_RE.match(tname):
                    continue
                try:
                    with open(entry.path, "rb") as fh:
                        data = tomllib.load(fh)
                    if isinstance(data, dict):
                        themes[tname] = merge_theme_spec(base_default, data, source_label=entry.path)
                except (OSError, ValueError):
                    continue
        except OSError:
            pass
    return themes


def load_user_config():
    cfg = {
        "theme": "btop-crimson",
        "default_view": "apps",
        "default_sort": "name",
        "embed_runner": True,
        "mouse": True,
        "colors": {},
        "style": {},
    }
    _, cfg_file, _ = get_config_paths()
    if tomllib and cfg_file and os.path.isfile(cfg_file) and not os.path.islink(cfg_file):
        try:
            with open(cfg_file, "rb") as fh:
                data = tomllib.load(fh)
            if isinstance(data, dict):
                if isinstance(data.get("theme"), str) and data["theme"].strip():
                    cfg["theme"] = data["theme"].strip()
                if data.get("default_view") in ("apps", "explicit", "all"):
                    cfg["default_view"] = data["default_view"]
                if data.get("default_sort") in SORT_MODES:
                    cfg["default_sort"] = data["default_sort"]
                if isinstance(data.get("embed_runner"), bool):
                    cfg["embed_runner"] = data["embed_runner"]
                if isinstance(data.get("mouse"), bool):
                    cfg["mouse"] = data["mouse"]
                if isinstance(data.get("colors"), dict):
                    cfg["colors"] = dict(data["colors"])
                if isinstance(data.get("style"), dict):
                    cfg["style"] = dict(data["style"])
        except (OSError, ValueError):
            pass
    return cfg


def save_config_theme(theme_name):
    cfg_dir, cfg_file, themes_dir = get_config_paths()
    if not cfg_dir or not cfg_file:
        return False, "HOME is not set"
    for target_chk in (cfg_dir, themes_dir, cfg_file):
        ok_p, msg_p = validate_config_write_path(target_chk)
        if not ok_p:
            return False, msg_p
    tmp_path = ""
    try:
        os.makedirs(cfg_dir, exist_ok=True)
        os.makedirs(themes_dir, exist_ok=True)
        ok_p, msg_p = validate_config_write_path(cfg_file)
        if not ok_p:
            return False, msg_p
        if os.path.isfile(cfg_file):
            with open(cfg_file, "r", encoding="utf-8", errors="ignore") as fh:
                lines = fh.readlines()
            replaced = False
            new_lines = []
            in_root = True
            for ln in lines:
                stripped = ln.strip()
                if stripped.startswith("["):
                    in_root = False
                if in_root and re.match(r"^theme\s*=", stripped):
                    new_lines.append(f'theme = "{theme_name}"\n')
                    replaced = True
                else:
                    new_lines.append(ln)
            if not replaced:
                new_lines.insert(0, f'theme = "{theme_name}"\n')
            content = "".join(new_lines)
        else:
            content = (
                f'# pkgclean {VERSION} TUI configuration\n'
                f'# Drop custom theme files into: {themes_dir}/*.toml\n\n'
                f'theme = "{theme_name}"\n'
                f'default_view = "apps"       # apps | explicit | all\n'
                f'default_sort = "name"       # name | size | source\n'
                f'embed_runner = true         # true = run actions inside TUI, false = classic terminal\n'
                f'mouse = true                # true = mouse clicks & scroll wheel (Shift+drag copies text)\n\n'
                f'# Optional inline overrides (take priority over active theme):\n'
                f'# [colors]\n'
                f'# bg = "default"            # "default" (transparent) or #RRGGBB or 0..255\n'
                f'# row_cur_bg = "#870000"\n'
                f'# hotkey = "#d75f5f"\n'
                f'#\n'
                f'# [style]\n'
                f'# box = "rounded"           # rounded | sharp | double | heavy | ascii\n'
                f'# meter = "braille"         # braille | blocks | bars | dots\n'
                f'# notch = true              # btop-style frame notches\n'
                f'# show_dashboard = true\n'
            )
        fd, tmp_path = tempfile.mkstemp(prefix=".pkgclean-cfg-", dir=cfg_dir)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, cfg_file)
        return True, cfg_file
    except OSError as exc:
        try:
            if tmp_path and os.path.exists(tmp_path) and not os.path.islink(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        return False, str(exc)


def export_theme_file(new_name, base_theme):
    if not THEME_NAME_RE.match(new_name):
        return False, "Theme name must start with alphanumeric and use only letters, digits, . _ -"
    cfg_dir, _, themes_dir = get_config_paths()
    if not cfg_dir or not themes_dir:
        return False, "HOME is not set"
    out_path = os.path.join(themes_dir, f"{new_name}.toml")
    for target_chk in (cfg_dir, themes_dir, out_path):
        ok_p, msg_p = validate_config_write_path(target_chk)
        if not ok_p:
            return False, msg_p
    tmp_path = ""
    try:
        os.makedirs(themes_dir, exist_ok=True)
        ok_p, msg_p = validate_config_write_path(out_path)
        if not ok_p:
            return False, msg_p
        if os.path.exists(out_path):
            return False, f"Theme '{new_name}' already exists; choose a different name"
        c = base_theme["colors"]
        s = base_theme["style"]

        def fmt_v(v):
            if isinstance(v, bool):
                return "true" if v else "false"
            if isinstance(v, int):
                return str(v)
            return f'"{str(v)}"'

        lines = [
            f'# Custom pkgclean theme: {new_name}',
            '# Colors accept: "default" (transparent), #RRGGBB hex, or xterm 0..255 integers.',
            '# Edit freely, then press "R" inside pkgclean Theme Manager (t) to hot-reload.',
            f'description = "Custom theme ({new_name})"',
            '',
            '[colors]',
        ]
        for k, v in c.items():
            lines.append(f'{k} = {fmt_v(v)}')
        lines.append('')
        lines.append('[style]')
        lines.append('# box: rounded | sharp | double | heavy | ascii')
        lines.append('# meter: braille | blocks | bars | dots')
        for k, v in s.items():
            lines.append(f'{k} = {fmt_v(v)}')
        lines.append('')
        fd, tmp_path = tempfile.mkstemp(prefix=".pkgclean-theme-", dir=themes_dir)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines))
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, out_path)
        return True, out_path
    except OSError as exc:
        try:
            if tmp_path and os.path.exists(tmp_path) and not os.path.islink(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        return False, str(exc)


def apply_theme(theme_spec, user_cfg=None):
    default_c = BUILTIN_THEMES["btop-crimson"]["colors"]
    default_s = BUILTIN_THEMES["btop-crimson"]["style"]
    raw_c = dict(default_c)
    raw_c.update(theme_spec.get("colors", {}))
    raw_s = dict(default_s)
    raw_s.update(theme_spec.get("style", {}))
    if user_cfg:
        raw_c.update(user_cfg.get("colors", {}))
        raw_s.update(user_cfg.get("style", {}))

    box_name = str(raw_s.get("box", "rounded")).lower()
    meter_name = str(raw_s.get("meter", "braille")).lower()
    style = {
        "box_name": box_name if box_name in BOX_SETS else "rounded",
        "box": BOX_SETS.get(box_name, BOX_SETS["rounded"]),
        "meter_name": meter_name if meter_name in METER_SETS else "braille",
        "meter": METER_SETS.get(meter_name, METER_SETS["braille"]),
        "notch": bool(raw_s.get("notch", True)),
        "mark_char": (sanitize_text(str(raw_s.get("mark_char", "✓"))) or "✓")[0],
        "pointer": (sanitize_text(str(raw_s.get("pointer", "▸"))) or "▸")[0],
        "scrollbar": (sanitize_text(str(raw_s.get("scrollbar", "┃"))) or "┃")[0],
        "show_dashboard": bool(raw_s.get("show_dashboard", True)),
    }

    pal = {k: 0 for k in (
        "bg", "border", "border_act", "border_sel", "title", "hotkey", "dim", "text",
        "row_cur", "row_cur_sel", "row_marked", "meter_low", "meter_mid",
        "meter_high", "meter_empty", "badge_pac", "badge_fgn", "badge_fp",
        "badge_appm", "badge_aimg", "badge_dep", "warn", "err", "ok",
        "tab_act", "search_act", "term_border", "term_title",
    )}

    if not curses.has_colors():
        pal["row_cur"] = curses.A_REVERSE | curses.A_BOLD
        pal["row_cur_sel"] = curses.A_REVERSE | curses.A_BOLD
        pal["tab_act"] = curses.A_REVERSE | curses.A_BOLD
        pal["search_act"] = curses.A_REVERSE
        pal["dim"] = curses.A_DIM
        return pal, style

    curses.start_color()
    curses.use_default_colors()

    if curses.COLORS >= 256 and curses.COLOR_PAIRS >= 32:
        bg = resolve_color(raw_c.get("bg", -1), -1)
        rc = lambda k, fb: resolve_color(raw_c.get(k, fb), fb)
        defs = [
            (1, rc("border", 240), bg),
            (2, rc("border_act", 246), bg),
            (3, rc("border_sel", 132), bg),
            (4, rc("title", 253), bg),
            (5, rc("hotkey", 167), bg),
            (6, rc("dim", 243), bg),
            (7, rc("text", 252), bg),
            (8, rc("row_cur_fg", 255), rc("row_cur_bg", 88)),
            (9, rc("row_sel_fg", 255), rc("row_sel_bg", 53)),
            (10, rc("row_marked", 114), bg),
            (11, rc("meter_low", 108), bg),
            (12, rc("meter_mid", 179), bg),
            (13, rc("meter_high", 167), bg),
            (14, rc("meter_empty", 238), bg),
            (15, rc("badge_pac", 109), bg),
            (16, rc("badge_fgn", 176), bg),
            (17, rc("badge_fp", 110), bg),
            (18, rc("badge_appm", 179), bg),
            (19, rc("badge_aimg", 114), bg),
            (20, rc("badge_dep", 243), bg),
            (21, rc("warn", 179), bg),
            (22, rc("err", 167), bg),
            (23, rc("ok", 114), bg),
            (24, rc("tab_act_fg", 255), rc("tab_act_bg", 238)),
            (25, rc("search_fg", 255), rc("search_bg", 237)),
            (26, rc("term_border", 167), bg),
            (27, rc("term_title", 253), bg),
            (28, rc("text", 252), bg),
        ]
        for idx, fg, b_col in defs:
            try:
                curses.init_pair(idx, fg, b_col)
            except curses.error:
                pass
        pal.update({
            "bg": curses.color_pair(28),
            "border": curses.color_pair(1),
            "border_act": curses.color_pair(2),
            "border_sel": curses.color_pair(3),
            "title": curses.color_pair(4) | curses.A_BOLD,
            "hotkey": curses.color_pair(5) | curses.A_BOLD,
            "dim": curses.color_pair(6),
            "text": curses.color_pair(7),
            "row_cur": curses.color_pair(8) | curses.A_BOLD,
            "row_cur_sel": curses.color_pair(9) | curses.A_BOLD,
            "row_marked": curses.color_pair(10) | curses.A_BOLD,
            "meter_low": curses.color_pair(11),
            "meter_mid": curses.color_pair(12),
            "meter_high": curses.color_pair(13),
            "meter_empty": curses.color_pair(14),
            "badge_pac": curses.color_pair(15) | curses.A_BOLD,
            "badge_fgn": curses.color_pair(16) | curses.A_BOLD,
            "badge_fp": curses.color_pair(17) | curses.A_BOLD,
            "badge_appm": curses.color_pair(18) | curses.A_BOLD,
            "badge_aimg": curses.color_pair(19) | curses.A_BOLD,
            "badge_dep": curses.color_pair(20),
            "warn": curses.color_pair(21) | curses.A_BOLD,
            "err": curses.color_pair(22) | curses.A_BOLD,
            "ok": curses.color_pair(23) | curses.A_BOLD,
            "tab_act": curses.color_pair(24) | curses.A_BOLD,
            "search_act": curses.color_pair(25) | curses.A_BOLD,
            "term_border": curses.color_pair(26),
            "term_title": curses.color_pair(27) | curses.A_BOLD,
        })
    else:
        curses.init_pair(1, curses.COLOR_CYAN, -1)
        curses.init_pair(2, curses.COLOR_GREEN, -1)
        curses.init_pair(3, curses.COLOR_YELLOW, -1)
        curses.init_pair(4, curses.COLOR_RED, -1)
        curses.init_pair(5, curses.COLOR_MAGENTA, -1)
        curses.init_pair(6, curses.COLOR_WHITE, curses.COLOR_RED)
        pal.update({
            "bg": curses.A_NORMAL,
            "border": curses.A_DIM,
            "border_act": curses.A_NORMAL,
            "border_sel": curses.color_pair(5),
            "title": curses.A_BOLD,
            "hotkey": curses.color_pair(4) | curses.A_BOLD,
            "dim": curses.A_DIM,
            "text": curses.A_NORMAL,
            "row_cur": curses.color_pair(6) | curses.A_BOLD,
            "row_cur_sel": curses.color_pair(5) | curses.A_REVERSE | curses.A_BOLD,
            "row_marked": curses.color_pair(2) | curses.A_BOLD,
            "meter_low": curses.color_pair(2),
            "meter_mid": curses.color_pair(3),
            "meter_high": curses.color_pair(4),
            "meter_empty": curses.A_DIM,
            "badge_pac": curses.color_pair(1) | curses.A_BOLD,
            "badge_fgn": curses.color_pair(5) | curses.A_BOLD,
            "badge_fp": curses.color_pair(1),
            "badge_appm": curses.color_pair(3) | curses.A_BOLD,
            "badge_aimg": curses.color_pair(2) | curses.A_BOLD,
            "badge_dep": curses.A_DIM,
            "warn": curses.color_pair(3) | curses.A_BOLD,
            "err": curses.color_pair(4) | curses.A_BOLD,
            "ok": curses.color_pair(2) | curses.A_BOLD,
            "tab_act": curses.A_REVERSE | curses.A_BOLD,
            "search_act": curses.A_REVERSE,
            "term_border": curses.color_pair(4),
            "term_title": curses.A_BOLD,
        })
    return pal, style


# ----------------------------------------------------------- helpers & parsing
def sanitize_text(text):
    if not isinstance(text, str):
        text = str(text)
    text = ANSI_RE.sub("", text)
    text = text.replace("\t", " ")
    return CTRL_RE.sub("?", text)


def run_capture(cmd, env=None):
    try:
        res = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
            check=False,
        )
        return res.returncode, res.stdout, res.stderr
    except OSError as exc:
        return 127, "", str(exc)


def parse_size_to_bytes(text):
    if not text:
        return 0
    m = SIZE_RE.search(text.replace(",", ""))
    if not m:
        return 0
    val = float(m.group(1))
    unit = m.group(2).lower()
    return int(val * SIZE_MULT.get(unit, 1))


def fmt_bytes(size, compact=False):
    if size <= 0:
        return "—" if compact else "0 B"
    if compact:
        if size < 1024:
            return f"{size}B"
        if size < 1024**2:
            return f"{size / 1024:.0f}K"
        if size < 1024**3:
            mb = size / (1024**2)
            return f"{mb:.0f}M" if mb >= 100 else f"{mb:.1f}M"
        return f"{size / (1024**3):.1f}G"
    for unit in ("B", "KiB", "MiB", "GiB"):
        if size < 1024 or unit == "GiB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{size} B"
        size /= 1024.0
    return f"{size:.1f} GiB"


def fast_dir_size(path, max_secs=0.18):
    if not os.path.isdir(path) or os.path.islink(path):
        return 0, 0, False
    total = 0
    files = 0
    deadline = time.monotonic() + max_secs
    stack = [path]
    while stack:
        if time.monotonic() > deadline:
            return total, files, True
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                            files += 1
                        elif entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                    except OSError:
                        pass
        except OSError:
            pass
    return total, files, False


def is_protected_home_path(real_p, home_real, check_top_level=False):
    if not home_real or not real_p.startswith(home_real + os.sep):
        return True
    rel_str = real_p[len(home_real) + 1:].lower()
    parts = rel_str.split(os.sep)
    if check_top_level and len(parts) == 1 and parts[0] in PROTECTED_TOP_ENTRIES:
        return True
    if any(part in PROTECTED_COMPONENTS for part in parts):
        return True
    wrapped = f"/{rel_str}/"
    if "/.local/share/trash/" in wrapped:
        return True
    return False


def mount_root_of(real_p):
    best = ""
    try:
        with open("/proc/self/mountinfo", "r", encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) < 5:
                    continue
                target = (
                    parts[4]
                    .replace("\\040", " ")
                    .replace("\\011", "\t")
                    .replace("\\012", "\n")
                    .replace("\\134", "\\")
                )
                if real_p == target or (target == "/" and real_p.startswith("/")) or real_p.startswith(target + "/"):
                    if len(target) > len(best):
                        best = target
    except OSError:
        return ""
    return best


def is_same_mount(real_p, home_real):
    try:
        if os.stat(real_p).st_dev != os.stat(home_real).st_dev:
            return False
    except OSError:
        return False
    home_mnt = mount_root_of(home_real)
    path_mnt = mount_root_of(real_p)
    if not home_mnt or not path_mnt or home_mnt != path_mnt:
        return False
    return True


def has_nested_mount(real_p):
    """Return True (refuse) if real_p is a mount point or contains a nested mount."""
    try:
        with open("/proc/self/mountinfo", "r", encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) < 5:
                    continue
                target = (
                    parts[4]
                    .replace("\\040", " ")
                    .replace("\\011", "\t")
                    .replace("\\012", "\n")
                    .replace("\\134", "\\")
                )
                if target == real_p or target.startswith(real_p + "/"):
                    return True
    except OSError:
        return True
    return False


def is_safe_unmounted_path(real_p, home_real):
    return is_same_mount(real_p, home_real) and not has_nested_mount(real_p)


def get_xdg_trash_dir(home_real):
    """Resolve XDG home Trash directory ($XDG_DATA_HOME/Trash, fallback ~/.local/share/Trash)."""
    if not home_real:
        return ""
    xdg_data = os.environ.get("XDG_DATA_HOME", "")
    if xdg_data and os.path.isabs(xdg_data) and not os.path.islink(xdg_data):
        data_real = os.path.realpath(xdg_data)
        if data_real.startswith(home_real + os.sep) and not is_protected_home_path(data_real, home_real):
            return os.path.join(data_real, "Trash")
    return os.path.join(home_real, ".local", "share", "Trash")


def trash_empty_supports_dir():
    """Verify trash-empty supports --trash-dir before ever offering Trash cleanup."""
    if not shutil.which("trash-empty"):
        return False
    rc, out, err = run_capture(["trash-empty", "--help"])
    return rc == 0 and "--trash-dir" in (out + "\n" + err)


def parse_desktop_file(path):
    in_entry = False
    data = {}
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as fh:
            for raw in fh:
                line = raw.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("["):
                    in_entry = (line == "[Desktop Entry]")
                    continue
                if not in_entry or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                if k in ("Name", "Type", "NoDisplay", "Hidden", "Exec", "StartupWMClass") and k not in data:
                    data[k] = v.strip()
    except OSError:
        return None
    return data


def get_pending_count():
    rc, out, _ = run_capture([PKGCLEAN_BIN, "pending-count"])
    if rc == 3:
        return 0, "Pacman transaction in progress — pending review paused", False
    if rc != 0:
        return 0, "Pending review status unavailable (validation/read error) — press 'r'", True
    try:
        return int(out.strip()), None, False
    except ValueError:
        return 0, "Pending review status returned invalid output — press 'r'", True


def parse_pacman_qi_blocks(stdout):
    result = {}
    cur = {}
    last_key = None
    for line in stdout.splitlines():
        if not line.strip():
            if "Name" in cur:
                result[cur["Name"]] = cur
            cur = {}
            last_key = None
            continue
        if " : " in line and not line.startswith(" "):
            k, v = line.split(" : ", 1)
            last_key = k.strip()
            cur[last_key] = sanitize_text(v.strip())
        elif last_key and line.startswith(" "):
            cur[last_key] = cur[last_key] + " " + sanitize_text(line.strip())
    if "Name" in cur:
        result[cur["Name"]] = cur
    return result


def fetch_pacman_qi_bulk(pkgs=None):
    env = dict(os.environ, LC_ALL="C")
    if pkgs is None:
        rc, out, _ = run_capture(["pacman", "-Qi"], env=env)
        return parse_pacman_qi_blocks(out) if rc == 0 else {}
    merged = {}
    chunk = 150
    for i in range(0, len(pkgs), chunk):
        _, out, _ = run_capture(["pacman", "-Qi", "--", *pkgs[i:i + chunk]], env=env)
        if out:
            merged.update(parse_pacman_qi_blocks(out))
    return merged


# ----------------------------------------------------------- inventory loaders
def load_desktop_pacman_apps():
    warnings = []
    desktop_files = []
    desktop_names = {}
    for d in ("/usr/share/applications", "/usr/local/share/applications"):
        if not os.path.isdir(d):
            continue
        try:
            for entry in os.scandir(d):
                if not entry.name.endswith(".desktop"):
                    continue
                if not entry.is_file(follow_symlinks=True):
                    continue
                meta = parse_desktop_file(entry.path)
                if not meta:
                    continue
                if meta.get("Type", "Application") != "Application":
                    continue
                if meta.get("NoDisplay", "").lower() == "true":
                    continue
                if meta.get("Hidden", "").lower() == "true":
                    continue
                desktop_files.append(entry.path)
                desktop_names[entry.path] = sanitize_text(meta.get("Name") or entry.name[:-8])
        except OSError:
            continue

    if not desktop_files:
        return [], warnings

    desktop_files.sort()
    env = dict(os.environ, LC_ALL="C")
    pkg_to_info = {}
    qo_failed = False
    chunk = 150
    for i in range(0, len(desktop_files), chunk):
        rc, out, err = run_capture(["pacman", "-Qo", "--", *desktop_files[i:i + chunk]], env=env)
        if rc != 0:
            real_errs = [ln for ln in err.splitlines() if ln.strip() and "No package owns" not in ln]
            if rc != 1 or real_errs:
                qo_failed = True
        for line in out.splitlines():
            if " is owned by " not in line:
                continue
            fpath, rest = line.split(" is owned by ", 1)
            parts = rest.strip().split(None, 1)
            if not parts:
                continue
            pkg = parts[0]
            ver = parts[1] if len(parts) > 1 else ""
            app_name = desktop_names.get(fpath.strip(), pkg)
            if pkg not in pkg_to_info:
                pkg_to_info[pkg] = {"names": [app_name], "ver": ver}
            elif app_name not in pkg_to_info[pkg]["names"]:
                pkg_to_info[pkg]["names"].append(app_name)

    if qo_failed:
        warnings.append("pacman -Qo query error; desktop app list may be incomplete")
    if not pkg_to_info:
        return [], warnings

    qm_rc, foreign_out, foreign_err = run_capture(["pacman", "-Qmq"], env=env)
    foreign_unknown = False
    if qm_rc not in (0, 1) or (qm_rc == 1 and foreign_err.strip()):
        foreign_unknown = True
        foreign = set()
        warnings.append("pacman -Qmq failed; Pacman/Foreign badges could not be verified")
    else:
        foreign = set(foreign_out.splitlines())

    qi_map = fetch_pacman_qi_bulk(sorted(pkg_to_info.keys()))
    items = []
    for pkg in sorted(pkg_to_info):
        entry = pkg_to_info[pkg]
        names = entry["names"]
        ver = entry["ver"]
        qi = qi_map.get(pkg, {})
        sz_bytes = parse_size_to_bytes(qi.get("Installed Size", ""))
        is_foreign = (pkg in foreign) if not foreign_unknown else False
        base_scan = STRIP_SUFFIX_RE.sub("", pkg)
        display = names[0] if len(names) == 1 else f"{names[0]} (+{len(names) - 1})"
        if foreign_unknown:
            badge, source_label, tab = "PAC?", "Pacman (origin unverified)", "Pacman"
        elif is_foreign:
            badge, source_label, tab = "FGN", "Foreign (AUR/Local)", "Foreign"
        else:
            badge, source_label, tab = "PAC", "Pacman", "Pacman"
        items.append({
            "badge": badge, "source_label": source_label, "tab": tab,
            "name": sanitize_text(display), "id": pkg, "version": sanitize_text(ver),
            "size_bytes": sz_bytes, "cli_target": f"pacman:{pkg}",
            "scan_terms": list(dict.fromkeys([pkg, base_scan])),
            "is_pacman": True, "launchers": names, "qi": qi,
        })
    return items, warnings


def load_pacman_packages(include_deps=False):
    warnings = []
    seen_pac = set()
    items = []
    env = dict(os.environ, LC_ALL="C")
    qi_map = fetch_pacman_qi_bulk(None)
    queries = [
        (["pacman", "-Qen"], "-Qen", "PAC", "Pacman", "Pacman"),
        (["pacman", "-Qem"], "-Qem", "FGN", "Foreign (AUR/Local)", "Foreign"),
    ]
    if include_deps:
        queries.extend([
            (["pacman", "-Qdn"], "-Qdn", "DEP", "Pacman (dep)", "Pacman"),
            (["pacman", "-Qdm"], "-Qdm", "DEP", "Foreign (dep)", "Foreign"),
        ])
    for cmd, flag, badge, label, tab in queries:
        rc, out, err = run_capture(cmd, env=env)
        if rc not in (0, 1) or (rc == 1 and err.strip()):
            warnings.append(f"pacman {flag} failed; package list may be incomplete")
            continue
        for line in out.splitlines():
            parts = line.split(None, 1)
            if not parts:
                continue
            pkg = parts[0]
            ver = parts[1] if len(parts) > 1 else ""
            if pkg in seen_pac:
                continue
            seen_pac.add(pkg)
            qi = qi_map.get(pkg, {})
            sz_bytes = parse_size_to_bytes(qi.get("Installed Size", ""))
            base_scan = STRIP_SUFFIX_RE.sub("", pkg)
            items.append({
                "badge": badge, "source_label": label, "tab": tab,
                "name": sanitize_text(pkg), "id": pkg, "version": sanitize_text(ver),
                "size_bytes": sz_bytes, "cli_target": f"pacman:{pkg}",
                "scan_terms": list(dict.fromkeys([pkg, base_scan])),
                "is_pacman": True, "qi": qi,
            })
    return items, warnings


def load_appimages(home_real):
    if not home_real or not os.path.isdir(home_real):
        return []
    found_imgs = set()
    apps_dir = os.path.join(home_real, "Applications")
    if os.path.isdir(apps_dir) and not os.path.islink(apps_dir):
        real_apps = os.path.realpath(apps_dir)
        if not is_protected_home_path(real_apps, home_real) and is_same_mount(real_apps, home_real):
            try:
                for entry in os.scandir(real_apps):
                    if entry.is_symlink():
                        continue
                    if entry.is_file(follow_symlinks=False) and entry.name.lower().endswith(".appimage"):
                        rp = os.path.realpath(entry.path)
                        if is_same_mount(rp, home_real):
                            found_imgs.add(rp)
                    elif entry.is_dir(follow_symlinks=False):
                        sub_dir = os.path.realpath(entry.path)
                        if not is_same_mount(sub_dir, home_real):
                            continue
                        try:
                            for sub in os.scandir(sub_dir):
                                if sub.is_symlink():
                                    continue
                                if sub.is_file(follow_symlinks=False) and sub.name.lower().endswith(".appimage"):
                                    rp = os.path.realpath(sub.path)
                                    if is_same_mount(rp, home_real):
                                        found_imgs.add(rp)
                        except OSError:
                            pass
            except OSError:
                pass

    xdg_data = os.environ.get("XDG_DATA_HOME", os.path.join(home_real, ".local", "share"))
    user_apps = os.path.join(os.path.realpath(xdg_data), "applications")
    if os.path.isdir(user_apps) and not is_protected_home_path(user_apps, home_real):
        try:
            for entry in os.scandir(user_apps):
                if not entry.name.endswith(".desktop") or entry.is_symlink():
                    continue
                meta = parse_desktop_file(entry.path)
                if not meta or "Exec" not in meta:
                    continue
                try:
                    tokens = shlex.split(meta["Exec"])
                except ValueError:
                    tokens = meta["Exec"].split()
                for tok in tokens:
                    if tok.lower().endswith(".appimage") and os.path.isfile(tok) and not os.path.islink(tok):
                        rp = os.path.realpath(tok)
                        if not is_protected_home_path(rp, home_real, check_top_level=True) and is_same_mount(rp, home_real):
                            found_imgs.add(rp)
                        break
        except OSError:
            pass

    items = []
    for img_path in sorted(found_imgs):
        if is_protected_home_path(img_path, home_real, check_top_level=True) or not is_same_mount(img_path, home_real):
            continue
        fname = os.path.basename(img_path)
        stem = re.sub(r"\.appimage$", "", fname, flags=re.I)
        stem = re.sub(r"[-_.]?(x86_64|amd64|aarch64|linux).*$", "", stem, flags=re.I)
        stem = re.sub(r"[-_]v?[0-9].*$", "", stem)
        try:
            sz_bytes = os.path.getsize(img_path)
        except OSError:
            sz_bytes = 0
        items.append({
            "badge": "AIMG", "source_label": "AppImage", "tab": "AppImage",
            "name": sanitize_text(fname), "id": img_path, "version": "AppImage",
            "size_bytes": sz_bytes, "cli_target": img_path,
            "scan_terms": [stem.lower()] if stem else [fname.lower()],
            "is_pacman": False,
        })
    return items


def load_inventory(view_mode=0):
    items = []
    warnings = []
    home = os.environ.get("HOME", "")
    home_real = os.path.realpath(home) if home else ""

    if shutil.which("pacman"):
        if view_mode == 0:
            pac_items, pac_warns = load_desktop_pacman_apps()
        elif view_mode == 1:
            pac_items, pac_warns = load_pacman_packages(include_deps=False)
        else:
            pac_items, pac_warns = load_pacman_packages(include_deps=True)
        items.extend(pac_items)
        warnings.extend(pac_warns)

    if shutil.which("flatpak"):
        for scope, badge, label, prefix in (
            ("--user", "FP-U", "Flatpak (user)", "flatpak-user"),
            ("--system", "FP-S", "Flatpak (system)", "flatpak-system"),
        ):
            rc, out, _ = run_capture([
                "flatpak", "list", "--app", scope,
                "--columns=application,name,version,size",
            ])
            if rc != 0:
                warnings.append(f"flatpak ({scope}) query failed")
                continue
            for line in out.splitlines():
                cols = line.split("\t")
                if not cols or not cols[0].strip():
                    continue
                app_id = cols[0].strip()
                app_name = cols[1].strip() if len(cols) > 1 and cols[1].strip() else app_id
                ver = cols[2].strip() if len(cols) > 2 else ""
                sz_str = cols[3].strip() if len(cols) > 3 else ""
                leaf = app_id.rsplit(".", 1)[-1]
                items.append({
                    "badge": badge, "source_label": label, "tab": "Flatpak",
                    "name": sanitize_text(app_name), "id": app_id,
                    "version": sanitize_text(ver),
                    "size_bytes": parse_size_to_bytes(sz_str),
                    "cli_target": f"{prefix}:{app_id}",
                    "scan_terms": list(dict.fromkeys([app_id, leaf])),
                    "is_pacman": False, "flatpak_scope": scope,
                })

    if shutil.which("appman"):
        rc, out, _ = run_capture(["appman", "-f", "--byname"])
        if rc != 0:
            warnings.append("appman -f --byname query failed")
        else:
            skip_words = {"appname", "name", "application", "total", "installed"}
            seen_am = set()
            for raw_line in out.splitlines():
                clean = ANSI_RE.sub("", raw_line).strip()
                clean = re.sub(r"^[◆•]\s+", "", clean)
                if not clean or clean.startswith(("-", "=", "─", "│", "┌", "└")):
                    continue
                parts = clean.split()
                if not parts:
                    continue
                cand = parts[0]
                if cand.lower() in skip_words or not VALID_NAME_RE.match(cand):
                    continue
                if cand.lower() in seen_am:
                    continue
                seen_am.add(cand.lower())
                items.append({
                    "badge": "APPM", "source_label": "AppMan", "tab": "AppMan",
                    "name": sanitize_text(cand), "id": cand,
                    "version": sanitize_text(parts[1]) if len(parts) > 1 and parts[1] != "|" else "",
                    "size_bytes": 0, "cli_target": f"appman:{cand}",
                    "scan_terms": [cand.lower()], "is_pacman": False,
                })

    items.extend(load_appimages(home_real))
    return items, warnings


def collect_telemetry(items):
    home = os.environ.get("HOME", "")
    home_real = os.path.realpath(home) if home else ""

    try:
        du = shutil.disk_usage("/")
        disk_total, disk_used = du.total, du.used
        disk_pct = (disk_used / disk_total) if disk_total else 0.0
    except OSError:
        disk_total = disk_used = 0
        disk_pct = 0.0

    trash_root = get_xdg_trash_dir(home_real)
    trash_dir = os.path.join(trash_root, "files") if trash_root else ""
    trash_bytes, trash_files, trash_partial = fast_dir_size(trash_dir, max_secs=0.20)

    cache_bytes = 0
    cache_pkgs = 0
    cache_dir = "/var/cache/pacman/pkg"
    if os.path.isdir(cache_dir):
        try:
            with os.scandir(cache_dir) as it:
                for entry in it:
                    if entry.is_file(follow_symlinks=False):
                        try:
                            cache_bytes += entry.stat(follow_symlinks=False).st_size
                            cache_pkgs += 1
                        except OSError:
                            pass
        except OSError:
            pass

    total_pac_pkgs = 0
    if shutil.which("pacman"):
        rc, out, _ = run_capture(["pacman", "-Qq"])
        if rc == 0:
            total_pac_pkgs = len(out.splitlines())

    tab_counts = {t: 0 for t in TABS[1:]}
    for it in items:
        if it["tab"] in tab_counts:
            tab_counts[it["tab"]] += 1

    return {
        "disk_total": disk_total, "disk_used": disk_used, "disk_pct": disk_pct,
        "trash_bytes": trash_bytes, "trash_files": trash_files, "trash_partial": trash_partial,
        "cache_bytes": cache_bytes, "cache_pkgs": cache_pkgs,
        "total_pac_pkgs": total_pac_pkgs, "tab_counts": tab_counts,
        "items_total_bytes": sum(it.get("size_bytes", 0) for it in items),
    }


def fetch_info(item, cache):
    key = item["cli_target"]
    if key in cache:
        return cache[key]

    meta = [
        ("Source", sanitize_text(item["source_label"])),
        ("Target", sanitize_text(item["cli_target"])),
    ]
    if item.get("launchers"):
        meta.append(("Launchers", sanitize_text(", ".join(item["launchers"]))))

    deps_info = {"req": None, "opt": None, "direct": [], "reason": ""}

    if item["is_pacman"]:
        fields = item.get("qi")
        if not fields:
            env = dict(os.environ, LC_ALL="C")
            rc, out, _ = run_capture(["pacman", "-Qi", "--", item["id"]], env=env)
            fields = parse_pacman_qi_blocks(out).get(item["id"], {}) if rc == 0 else {}
        if fields:
            for k in ("Version", "Installed Size", "Description"):
                if k in fields:
                    meta.append((k, fields[k]))
            deps_info["reason"] = fields.get("Install Reason", "")
            deps_info["req"] = fields.get("Required By", "None")
            deps_info["opt"] = fields.get("Optional For", "None")
            dep_str = fields.get("Depends On", "")
            if dep_str and dep_str != "None":
                deps_info["direct"] = dep_str.split()
    elif item["tab"] == "Flatpak":
        scope = item.get("flatpak_scope", "--user")
        rc, out, _ = run_capture(["flatpak", "info", scope, "--", item["id"]])
        if rc == 0:
            for line in out.splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    k = k.strip()
                    if k in ("ID", "Version", "Installed", "Runtime", "Origin"):
                        meta.append((k, sanitize_text(v.strip())))
        data_dir = os.path.join(os.path.realpath(os.environ.get("HOME", "")), ".var", "app", item["id"])
        meta.append(("Data Dir", sanitize_text(data_dir) if os.path.isdir(data_dir) else "(none)"))
    elif item["tab"] == "AppMan":
        if item["version"]:
            meta.append(("Details", sanitize_text(item["version"])))
        meta.append(("Removal", sanitize_text(f"appman -r {item['id']}")))
    elif item["tab"] == "AppImage":
        meta.append(("File Size", fmt_bytes(item.get("size_bytes", 0))))
        meta.append(("Path", sanitize_text(item["id"])))

    res = (meta, deps_info)
    cache[key] = res
    return res


def sort_items(items, sort_mode):
    tab_order = {t: idx for idx, t in enumerate(TABS)}
    if sort_mode == "size":
        return sorted(items, key=lambda x: (-x.get("size_bytes", 0), x["name"].lower()))
    if sort_mode == "source":
        return sorted(items, key=lambda x: (tab_order.get(x["tab"], 99), x["name"].lower()))
    return sorted(items, key=lambda x: x["name"].lower())


# ----------------------------------------------------------- system junk audit
def build_known_app_tokens(home_real):
    known = set(AUDIT_SYSTEM_ALLOW)
    pac_ok = False
    if shutil.which("pacman"):
        rc, out, _ = run_capture(["pacman", "-Qq"])
        if rc == 0 and out.strip():
            pac_ok = True
            for pkg in out.splitlines():
                p = pkg.strip().lower()
                if not p:
                    continue
                known.add(p)
                base = STRIP_SUFFIX_RE.sub("", p)
                known.add(base)
                known.add(base.replace("-", ""))
                known.add(base.replace("_", ""))

    for pdir in os.environ.get("PATH", "/usr/bin:/usr/local/bin").split(":"):
        if not pdir or not os.path.isdir(pdir):
            continue
        try:
            for e in os.scandir(pdir):
                n = e.name.lower()
                known.add(n)
                known.add(n.replace("-", ""))
        except OSError:
            pass

    d_dirs = ["/usr/share/applications", "/usr/local/share/applications"]
    if home_real:
        d_dirs.append(os.path.join(home_real, ".local", "share", "applications"))
        d_dirs.append(os.path.join(home_real, ".local", "share", "flatpak", "exports", "share", "applications"))
    d_dirs.append("/var/lib/flatpak/exports/share/applications")

    for dd in d_dirs:
        if not os.path.isdir(dd):
            continue
        try:
            for e in os.scandir(dd):
                if not e.name.endswith(".desktop"):
                    continue
                stem = e.name[:-8].lower()
                known.add(stem)
                if "." in stem:
                    known.add(stem.rsplit(".", 1)[-1])
                meta = parse_desktop_file(e.path) or {}
                for field in ("Name", "StartupWMClass"):
                    val = meta.get(field, "").strip().lower()
                    if val:
                        known.add(val)
                        known.add(val.replace(" ", ""))
                        known.add(val.replace(" ", "-"))
                        known.add(val.split()[0])
                ex = meta.get("Exec", "").strip()
                if ex:
                    try:
                        toks = shlex.split(ex)
                    except ValueError:
                        toks = ex.split()
                    for tok in toks:
                        if tok.startswith("%") or "=" in tok or tok.startswith("-"):
                            continue
                        b = os.path.basename(tok).lower()
                        if b == "env":
                            continue
                        known.add(b)
                        break
        except OSError:
            pass

    def _dir_has_entries(p):
        if not p:
            return False
        if os.path.islink(p):
            return True
        if not os.path.isdir(p):
            return False
        try:
            with os.scandir(p) as it:
                return any(True for _ in it)
        except OSError:
            return True

    fp_ids = set()
    fp_installed = bool(shutil.which("flatpak"))
    fp_ok = False
    fp_has_footprint = bool(home_real) and (
        any(
            os.path.islink(d) for d in (
                os.path.join(home_real, ".var"),
                os.path.join(home_real, ".local", "share", "flatpak"),
                "/var/lib/flatpak",
            )
        )
        or any(
            _dir_has_entries(d) for d in (
                os.path.join(home_real, ".var", "app"),
                os.path.join(home_real, ".local", "share", "flatpak", "app"),
                "/var/lib/flatpak/app",
            )
        )
    )
    if fp_installed:
        fp_ok = True
        for scope in ("--user", "--system"):
            rc, out, _ = run_capture(["flatpak", "list", "--app", scope, "--columns=application,name"])
            if rc != 0:
                fp_ok = False
                continue
            for ln in out.splitlines():
                cols = ln.split("\t")
                if not cols or not cols[0].strip():
                    continue
                aid = cols[0].strip()
                fp_ids.add(aid)
                known.add(aid.lower())
                known.add(aid.rsplit(".", 1)[-1].lower())
                if len(cols) > 1 and cols[1].strip():
                    known.add(cols[1].strip().lower())
                    known.add(cols[1].strip().lower().replace(" ", ""))

    am_installed = bool(shutil.which("appman"))
    am_ok = False
    xdg_cfg_am = os.environ.get("XDG_CONFIG_HOME", os.path.join(home_real, ".config") if home_real else "")
    am_has_footprint = bool(home_real) and any(
        os.path.lexists(d) for d in (
            os.path.join(xdg_cfg_am, "appman") if xdg_cfg_am else "",
            os.path.join(home_real, ".config", "appman"),
        ) if d
    )
    if am_installed:
        rc, out, _ = run_capture(["appman", "-f", "--byname"])
        if rc == 0:
            am_ok = True
            for ln in out.splitlines():
                clean = re.sub(r"^[◆•]\s+", "", ANSI_RE.sub("", ln).strip())
                parts = clean.split()
                if parts and VALID_NAME_RE.match(parts[0]):
                    known.add(parts[0].lower())

    for ai in load_appimages(home_real):
        for term in ai.get("scan_terms", []):
            known.add(term.lower())

    return known, fp_ids, fp_installed, fp_ok, fp_has_footprint, pac_ok, am_installed, am_ok, am_has_footprint


def is_known_folder_name(folder_name, known):
    raw_n = folder_name.lower()
    norm_n = re.sub(r"[^a-z0-9]", "", raw_n)
    return (
        raw_n in known
        or norm_n in known
        or raw_n.lstrip(".") in known
        or raw_n.split("-")[0] in known
        or raw_n.split("_")[0] in known
        or raw_n.split(".")[0] in known
        or (norm_n.endswith("software") and norm_n[:-8] in known)
        or (norm_n.endswith("project") and norm_n[:-7] in known)
    )


def audit_inventory_failures(fp_installed, fp_ok, fp_has_footprint, pac_ok, am_installed, am_ok, am_has_footprint):
    failed = []
    if not pac_ok:
        failed.append("Pacman")
    if fp_installed and not fp_ok:
        failed.append("Flatpak")
    elif not fp_installed and fp_has_footprint:
        failed.append("Flatpak (command missing)")
    if am_installed and not am_ok:
        failed.append("AppMan")
    elif not am_installed and am_has_footprint:
        failed.append("AppMan (command missing)")
    return failed


def dir_tree_snapshot(path, max_entries=5000):
    """Complete per-entry metadata snapshot; returns None on error, cross-device entry, or limit exceeded."""
    try:
        st = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISDIR(st.st_mode):
        return None
    root_dev = st.st_dev
    records = [(".", st.st_dev, st.st_ino, st.st_mode, st.st_size, st.st_mtime_ns, st.st_ctime_ns, None)]
    count = 0
    stack = [(path, "")]
    while stack:
        cur_dir, rel_prefix = stack.pop()
        entries = []
        remaining = max_entries - count
        try:
            with os.scandir(cur_dir) as it:
                for entry in it:
                    if len(entries) >= remaining:
                        return None
                    entries.append(entry)
        except OSError:
            return None
        entries.sort(key=lambda e: e.name)
        count += len(entries)
        subdirs = []
        for entry in entries:
            rel_path = f"{rel_prefix}/{entry.name}" if rel_prefix else entry.name
            try:
                est = entry.stat(follow_symlinks=False)
                link_target = os.readlink(entry.path) if stat.S_ISLNK(est.st_mode) else None
            except OSError:
                return None
            if est.st_dev != root_dev:
                return None
            records.append((
                rel_path,
                est.st_dev,
                est.st_ino,
                est.st_mode,
                est.st_size,
                est.st_mtime_ns,
                est.st_ctime_ns,
                link_target,
            ))
            if stat.S_ISDIR(est.st_mode):
                subdirs.append((entry.path, rel_path))
        for sd in reversed(subdirs):
            stack.append(sd)
    return tuple(records)


def run_system_audit():
    findings = []
    home = os.environ.get("HOME", "")
    home_real = os.path.realpath(home) if home else ""
    env = dict(os.environ, LC_ALL="C")

    if not shutil.which("pacman"):
        findings.append({
            "cat": "System", "badge": "WARN",
            "name": "Pacman command unavailable — could not check orphans",
            "size_bytes": 0,
            "detail": "pacman executable was not found on PATH; orphan dependency check skipped.",
            "target": "pacman -Qdtq",
            "cmd": None,
            "confirm_title": "Audit Warning",
            "confirm_lines": ["Informational warning."],
        })
    else:
        rc, out, err = run_capture(["pacman", "-Qdtq"], env=env)
        if rc == 0 and out.strip():
            orphans = [p.strip() for p in out.splitlines() if p.strip()]
            qi_map = fetch_pacman_qi_bulk(orphans)
            for pkg in orphans:
                qi = qi_map.get(pkg, {})
                sz = parse_size_to_bytes(qi.get("Installed Size", ""))
                opt_for = qi.get("Optional For", "None")
                desc = qi.get("Description", "")
                detail = f"Optional for: {opt_for}" if (opt_for and opt_for != "None") else (desc or "No installed package requires this dependency.")
                tag = "ORPHAN (opt)" if (opt_for and opt_for != "None") else "ORPHAN"
                findings.append({
                    "cat": "Orphans", "badge": tag, "name": pkg, "kind": "pacman_op",
                    "size_bytes": sz, "detail": sanitize_text(detail),
                    "target": f"pacman:{pkg}",
                    "cmd": [PKGCLEAN_BIN, "rm", f"pacman:{pkg}"],
                    "confirm_title": f"Remove Orphan: {pkg}",
                    "confirm_lines": [
                        f"Remove orphaned dependency '{pkg}' ({fmt_bytes(sz, True)}) via pkgclean?",
                        f"Note: {detail}",
                        "",
                        "Leftovers will be offered to move to Trash.",
                    ],
                })
        elif not (rc == 1 and not out.strip() and not err.strip()):
            err_detail = sanitize_text(err.strip()) if err.strip() else f"exit status {rc}"
            findings.append({
                "cat": "System", "badge": "WARN",
                "name": "Pacman orphan check failed (pacman -Qdtq)",
                "size_bytes": 0,
                "detail": f"Could not verify orphaned packages: {err_detail}",
                "target": "pacman -Qdtq",
                "cmd": None,
                "confirm_title": "Audit Warning",
                "confirm_lines": ["Informational warning."],
            })

    if shutil.which("paccache"):
        for label, flag_dry, cmd_real, desc in (
            ("Uninstalled package cache", ["paccache", "-dk0", "-u"], ["sudo", "paccache", "-ruk0"],
             "Cached .pkg.tar.zst installers for packages no longer installed."),
            ("Old cached versions (keep latest 2)", ["paccache", "-dk2"], ["sudo", "paccache", "-rk2"],
             "Older package archives in /var/cache/pacman/pkg beyond the latest 2 versions."),
        ):
            rc, out, _ = run_capture(flag_dry, env=env)
            if rc == 0 and "no candidate packages" not in out.lower():
                m_sz = re.search(r"disk space saved:\s*([0-9.]+\s*[KMGT]?i?B)", out, re.I)
                m_cnt = re.search(r"(\d+)\s+packages", out, re.I)
                sz = parse_size_to_bytes(m_sz.group(1)) if m_sz else 0
                cnt_txt = f"{m_cnt.group(1)} files" if m_cnt else "candidates found"
                if sz > 0 or m_cnt:
                    findings.append({
                        "cat": "Cache", "badge": "CACHE", "name": f"{label} ({cnt_txt})", "kind": "pacman_op",
                        "size_bytes": sz, "detail": desc,
                        "target": shlex.join(cmd_real),
                        "cmd": cmd_real,
                        "confirm_title": "Clean Pacman Cache",
                        "confirm_lines": [
                            f"Run: {shlex.join(cmd_real)}",
                            f"Estimated space freed: {fmt_bytes(sz, True)} ({cnt_txt})",
                            "",
                            desc,
                        ],
                    })

    p_cnt, p_msg, p_err = get_pending_count()
    if p_msg:
        findings.append({
            "cat": "System", "badge": "WARN" if p_err else "LOCK",
            "name": "Pending hook status unavailable" if p_err else "Pacman transaction in progress",
            "size_bytes": 0, "detail": sanitize_text(p_msg),
            "target": "pkgclean review",
            "cmd": None,
            "confirm_title": "Pending Hook Status",
            "confirm_lines": [sanitize_text(p_msg)],
        })
    elif p_cnt > 0:
        findings.append({
            "cat": "Leftovers", "badge": "HOOKS", "name": f"Pending hook cleanups ({p_cnt} item(s))",
            "size_bytes": 0, "detail": "Recorded by Pacman hooks from previous package removals.",
            "target": "pkgclean review",
            "cmd": [PKGCLEAN_BIN, "review"],
            "confirm_title": "Review Pending Hook Cleanups",
            "confirm_lines": [
                f"Launch 'pkgclean review' to inspect {p_cnt} pending leftover item(s)?",
                "Each folder will ask [y/N] before moving to Trash.",
            ],
        })

    trash_root = get_xdg_trash_dir(home_real) if home_real else ""
    trash_root_real = os.path.realpath(trash_root) if (trash_root and os.path.isdir(trash_root) and not os.path.islink(trash_root)) else ""
    if home_real and trash_root_real and is_safe_unmounted_path(trash_root_real, home_real):
        trash_files_dir = os.path.join(trash_root_real, "files")
        trash_info_dir = os.path.join(trash_root_real, "info")
        info_safe = (
            not os.path.lexists(trash_info_dir)
            or (
                not os.path.islink(trash_info_dir)
                and os.path.isdir(trash_info_dir)
                and is_safe_unmounted_path(os.path.realpath(trash_info_dir), home_real)
            )
        )
        if not os.path.islink(trash_files_dir) and os.path.isdir(trash_files_dir) and is_safe_unmounted_path(os.path.realpath(trash_files_dir), home_real):
            t_bytes, t_files, t_part = fast_dir_size(trash_files_dir, max_secs=0.25)
            if t_files > 0 or t_bytes > 0:
                pref = ">" if t_part else ""
                disp_trash = trash_root_real.replace(home_real, "~", 1)
                can_empty = info_safe and trash_empty_supports_dir()
                if not info_safe:
                    trash_detail = f"Holding {pref}{fmt_bytes(t_bytes, True)} in {disp_trash}/files (Trash/info failed symlink/mount safety check)."
                elif can_empty:
                    trash_detail = f"Holding {pref}{fmt_bytes(t_bytes, True)} in {disp_trash}/files."
                else:
                    trash_detail = f"Holding {pref}{fmt_bytes(t_bytes, True)} in {disp_trash}/files (trash-empty --trash-dir unavailable)."
                findings.append({
                    "cat": "Trash", "badge": "TRASH", "kind": "trash_empty",
                    "name": f"Home Trash ({t_files} file(s))",
                    "size_bytes": t_bytes, "size_partial": t_part,
                    "detail": trash_detail,
                    "target": trash_root_real,
                    "cmd": ["trash-empty", "--trash-dir", trash_root_real] if can_empty else None,
                    "danger": True,
                    "confirm_title": "Empty Home Trash",
                    "confirm_lines": [
                        f"Permanently empty ONLY {disp_trash} ({pref}{fmt_bytes(t_bytes, True)}, {t_files} file(s))?",
                        "WARNING: Files in this Trash directory cannot be recovered once emptied.",
                        f"Command: trash-empty --trash-dir {trash_root_real}",
                        "(External or mounted volume Trash directories will NOT be touched.)",
                    ],
                })

    if home_real and os.path.isdir(home_real):
        known, fp_ids, fp_installed, fp_ok, fp_has_footprint, pac_ok, am_installed, am_ok, am_has_footprint = build_known_app_tokens(home_real)
        failed_sources = audit_inventory_failures(
            fp_installed, fp_ok, fp_has_footprint, pac_ok, am_installed, am_ok, am_has_footprint
        )

        if failed_sources:
            src_list = ", ".join(failed_sources)
            findings.append({
                "cat": "System", "badge": "WARN",
                "name": f"Inventory query failed ({src_list}) — skipped unmatched folder scan",
                "size_bytes": 0,
                "detail": f"Refusing to classify ~/.config/~/.cache folders as leftovers while {src_list} cannot be queried.",
                "target": src_list,
                "cmd": None,
                "confirm_title": "Audit Warning",
                "confirm_lines": ["Informational warning."],
            })
        else:
            xdg_bases = [
                ("config", os.environ.get("XDG_CONFIG_HOME", os.path.join(home_real, ".config"))),
                ("cache",  os.environ.get("XDG_CACHE_HOME", os.path.join(home_real, ".cache"))),
                ("data",   os.environ.get("XDG_DATA_HOME", os.path.join(home_real, ".local", "share"))),
                ("state",  os.environ.get("XDG_STATE_HOME", os.path.join(home_real, ".local", "state"))),
            ]
            seen_scan_dirs = set()
            for kind, base in xdg_bases:
                if not base or not os.path.isdir(base) or os.path.islink(base):
                    continue
                rbase = os.path.realpath(base)
                if rbase in seen_scan_dirs or is_protected_home_path(rbase, home_real) or not is_same_mount(rbase, home_real):
                    continue
                seen_scan_dirs.add(rbase)
                try:
                    for entry in os.scandir(rbase):
                        if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                            continue
                        rp = os.path.realpath(entry.path)
                        if (
                            (trash_root_real and rp == trash_root_real)
                            or is_protected_home_path(rp, home_real, check_top_level=True)
                            or not is_safe_unmounted_path(rp, home_real)
                        ):
                            continue
                        if is_known_folder_name(entry.name, known):
                            continue
                        scan_snapshot = dir_tree_snapshot(rp)
                        scan_mtime_ns = scan_snapshot[0][5] if scan_snapshot is not None else None
                        sz, _, sz_part = fast_dir_size(rp, max_secs=0.06)
                        sz_lbl = (">" if sz_part else "") + fmt_bytes(sz, True)
                        if scan_snapshot is None:
                            trash_cmd = None
                            unmatched_detail = "Unmatched folder — could not snapshot completely (exceeds entry limit or unreadable); inspect manually."
                        else:
                            trash_cmd = ["trash-put", "--", rp] if shutil.which("trash-put") else (["gio", "trash", "--", rp] if shutil.which("gio") else None)
                            unmatched_detail = "Unmatched folder — verify before trashing (may be a renamed/manual app)."
                        findings.append({
                            "cat": "Leftovers", "badge": f"~/{kind[:3]}", "kind": "unmatched_dir",
                            "name": rp.replace(home_real, "~", 1),
                            "scan_mtime_ns": scan_mtime_ns,
                            "scan_snapshot": scan_snapshot,
                            "size_bytes": sz, "size_partial": sz_part,
                            "detail": unmatched_detail,
                            "target": rp,
                            "cmd": trash_cmd,
                            "confirm_title": "Move Unmatched Folder to Trash",
                            "confirm_lines": [
                                f"Move unmatched folder to Trash ({sz_lbl})?",
                                f"Path: {rp}",
                                "",
                                "Verify you do not need personal files inside before confirming.",
                            ],
                        })
                except OSError:
                    pass

        var_app = os.path.join(home_real, ".var", "app")
        if os.path.islink(var_app) or os.path.islink(os.path.join(home_real, ".var")):
            findings.append({
                "cat": "System", "badge": "WARN",
                "name": "~/.var/app is symlinked — Flatpak data cleanup disabled",
                "size_bytes": 0,
                "detail": "Refusing to inspect or trash inside symlinked ~/.var or ~/.var/app.",
                "target": var_app,
                "cmd": None,
                "confirm_title": "Flatpak Verification Skipped",
                "confirm_lines": ["Informational warning."],
            })
        elif os.path.isdir(var_app):
            if fp_installed and fp_ok:
                try:
                    for entry in os.scandir(var_app):
                        if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                            continue
                        if entry.name in fp_ids:
                            continue
                        rp = os.path.realpath(entry.path)
                        if is_protected_home_path(rp, home_real) or not is_safe_unmounted_path(rp, home_real):
                            continue
                        sz, _, sz_part = fast_dir_size(rp, max_secs=0.08)
                        sz_lbl = (">" if sz_part else "") + fmt_bytes(sz, True)
                        trash_cmd = ["trash-put", "--", rp] if shutil.which("trash-put") else (["gio", "trash", "--", rp] if shutil.which("gio") else None)
                        findings.append({
                            "cat": "Leftovers", "badge": "FP-DAT", "kind": "flatpak_data", "app_id": entry.name,
                            "name": f"~/.var/app/{entry.name}",
                            "size_bytes": sz, "size_partial": sz_part,
                            "detail": "Flatpak app data directory whose App ID is not currently installed.",
                            "target": rp,
                            "cmd": trash_cmd,
                            "confirm_title": "Trash Unused Flatpak Data",
                            "confirm_lines": [
                                f"Move unused Flatpak data folder to Trash ({sz_lbl})?",
                                f"Path: {rp}",
                            ],
                        })
                except OSError:
                    pass
            else:
                try:
                    has_var_entries = any(True for _ in os.scandir(var_app))
                except OSError:
                    has_var_entries = True
                if has_var_entries:
                    reason = "flatpak command not installed" if not fp_installed else "flatpak inventory query failed"
                    findings.append({
                        "cat": "System", "badge": "WARN",
                        "name": "~/.var/app status unknown — Flatpak data cleanup disabled",
                        "size_bytes": 0,
                        "detail": f"Cannot verify installed Flatpak apps ({reason}); preserving ~/.var/app.",
                        "target": var_app,
                        "cmd": None,
                        "confirm_title": "Flatpak Verification Unavailable",
                        "confirm_lines": ["Informational warning."],
                    })

        xdg_data_link = os.environ.get("XDG_DATA_HOME", os.path.join(home_real, ".local", "share"))
        xdg_cfg_link = os.environ.get("XDG_CONFIG_HOME", os.path.join(home_real, ".config"))
        link_dirs = [
            os.path.join(xdg_data_link, "applications"),
            os.path.join(home_real, ".local", "share", "applications"),
            os.path.join(xdg_cfg_link, "autostart"),
            os.path.join(home_real, ".config", "autostart"),
            os.path.join(home_real, ".local", "bin"),
        ]
        seen_link_dirs = set()
        for ldir in link_dirs:
            if not ldir or not os.path.isdir(ldir) or os.path.islink(ldir):
                continue
            rldir = os.path.realpath(ldir)
            if rldir in seen_link_dirs:
                continue
            if not rldir.startswith(home_real + os.sep) or is_protected_home_path(rldir, home_real) or not is_same_mount(rldir, home_real):
                continue
            seen_link_dirs.add(rldir)
            try:
                for entry in os.scandir(rldir):
                    if entry.is_symlink() and not os.path.exists(entry.path):
                        try:
                            dest = os.readlink(entry.path)
                        except OSError:
                            dest = "?"
                        link_trash_cmd = (
                            ["trash-put", "--", entry.path] if shutil.which("trash-put")
                            else (["gio", "trash", "--", entry.path] if shutil.which("gio") else None)
                        )
                        findings.append({
                            "cat": "Links", "badge": "LINK", "kind": "broken_link",
                            "name": entry.path.replace(home_real, "~", 1),
                            "size_bytes": 0,
                            "detail": (
                                f"Broken symlink -> {sanitize_text(dest)}"
                                if link_trash_cmd
                                else f"Broken symlink -> {sanitize_text(dest)} (install trash-cli or gio to trash)"
                            ),
                            "target": entry.path,
                            "cmd": link_trash_cmd,
                            "confirm_title": "Move Broken Symlink to Trash",
                            "confirm_lines": [
                                "Move dead symlink to Trash (target does not exist)?",
                                f"Link:   {entry.path}",
                                f"Target: {dest}",
                            ],
                        })
            except OSError:
                pass

    if shutil.which("journalctl"):
        rc, out, _ = run_capture(["journalctl", "--disk-usage"], env=env)
        if rc == 0:
            sz = parse_size_to_bytes(out)
            if sz >= 100 * 1024**2:
                findings.append({
                    "cat": "System", "badge": "LOGS",
                    "name": f"Systemd journal logs ({fmt_bytes(sz, True)})",
                    "size_bytes": sz,
                    "detail": "System log archive. Vacuuming keeps the last 7 days of logs.",
                    "target": "sudo journalctl --vacuum-time=7d",
                    "cmd": ["sudo", "journalctl", "--vacuum-time=7d"],
                    "confirm_title": "Vacuum Systemd Journal",
                    "confirm_lines": [
                        f"Trim systemd journal logs ({fmt_bytes(sz, True)}) to the last 7 days?",
                        "Command: sudo journalctl --vacuum-time=7d",
                    ],
                })

    coredump_dir = "/var/lib/systemd/coredump"
    if os.path.isdir(coredump_dir):
        cd_bytes, cd_files, _ = fast_dir_size(coredump_dir, max_secs=0.10)
        if cd_files > 0 and cd_bytes > 0:
            findings.append({
                "cat": "System", "badge": "DUMP",
                "name": f"Crash coredumps ({cd_files} file(s))",
                "size_bytes": cd_bytes,
                "detail": "Old crash dumps in /var/lib/systemd/coredump (safe to inspect/clear).",
                "target": coredump_dir,
                "cmd": None,
                "confirm_title": "Coredump Info",
                "confirm_lines": ["Informational entry."],
            })

    cat_order = {c: i for i, c in enumerate(AUDIT_TABS)}
    findings.sort(key=lambda x: (cat_order.get(x["cat"], 99), -x.get("size_bytes", 0), x["name"].lower()))
    return findings


# ---------------------------------------------------------- embedded PTY runner
class MiniTermBuffer:
    def __init__(self, pal, max_history=2000):
        self.pal = pal
        self.max_history = max_history
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self.history = []
        self.cur_cells = []
        self.col = 0
        self.cur_attr = pal["text"]
        self.esc_buf = ""
        self.state = "TEXT"

    def _apply_sgr(self, params):
        if not params or params == "0":
            self.cur_attr = self.pal["text"]
            return
        attr = self.cur_attr
        for part in params.split(";"):
            try:
                code = int(part) if part else 0
            except ValueError:
                continue
            if code == 0:
                attr = self.pal["text"]
            elif code == 1:
                attr |= curses.A_BOLD
            elif code == 2:
                attr = self.pal["dim"]
            elif code in (31, 91):
                attr = self.pal["err"]
            elif code in (32, 92):
                attr = self.pal["ok"]
            elif code in (33, 93):
                attr = self.pal["warn"]
            elif code in (34, 94):
                attr = self.pal["badge_fp"]
            elif code in (35, 95):
                attr = self.pal["badge_fgn"]
            elif code in (36, 96):
                attr = self.pal["badge_pac"]
            elif code in (37, 97, 39):
                attr = self.pal["text"]
        self.cur_attr = attr

    def add_line(self, text, attr=None):
        if self.cur_cells:
            self._commit_line()
        a = self.pal["text"] if attr is None else attr
        cells = [(ch, a) for ch in sanitize_text(text)]
        self.history.append(cells)
        if len(self.history) > self.max_history:
            self.history = self.history[-self.max_history:]

    def _commit_line(self):
        self.history.append(self.cur_cells)
        if len(self.history) > self.max_history:
            self.history = self.history[-self.max_history:]
        self.cur_cells = []
        self.col = 0

    def feed_bytes(self, raw_bytes):
        text = self.decoder.decode(raw_bytes, final=False)
        for ch in text:
            if self.state == "TEXT":
                if ch == "\x1b":
                    self.state = "ESC"
                    self.esc_buf = ""
                elif ch == "\r":
                    self.col = 0
                elif ch == "\n":
                    self._commit_line()
                elif ch == "\b":
                    if self.col > 0:
                        self.col -= 1
                elif ch == "\t":
                    spaces = 4 - (self.col % 4)
                    for _ in range(spaces):
                        self._put_char(" ")
                elif ord(ch) >= 32 and ord(ch) != 127:
                    self._put_char(ch)
            elif self.state == "ESC":
                if ch == "[":
                    self.state = "CSI"
                    self.esc_buf = ""
                elif ch == "]":
                    self.state = "OSC"
                    self.esc_buf = ""
                elif ch in ("(", ")"):
                    self.state = "CHARSET"
                else:
                    self.state = "TEXT"
            elif self.state == "CHARSET":
                self.state = "TEXT"
            elif self.state == "OSC":
                if ch == "\x07":
                    self.state = "TEXT"
                elif ch == "\x1b":
                    self.state = "OSC_ESC"
            elif self.state == "OSC_ESC":
                self.state = "TEXT"
            elif self.state == "CSI":
                if 64 <= ord(ch) <= 126:
                    if ch == "m":
                        self._apply_sgr(self.esc_buf)
                    elif ch == "K":
                        if self.esc_buf in ("", "0"):
                            self.cur_cells = self.cur_cells[:self.col]
                        elif self.esc_buf == "2":
                            self.cur_cells = []
                            self.col = 0
                    elif ch == "G":
                        try:
                            self.col = max(0, int(self.esc_buf or "1") - 1)
                        except ValueError:
                            pass
                    self.state = "TEXT"
                    self.esc_buf = ""
                else:
                    self.esc_buf += ch
                    if len(self.esc_buf) > 48:
                        self.state = "TEXT"
                        self.esc_buf = ""

    def _put_char(self, ch):
        while len(self.cur_cells) < self.col:
            self.cur_cells.append((" ", self.pal["text"]))
        if self.col < len(self.cur_cells):
            self.cur_cells[self.col] = (ch, self.cur_attr)
        else:
            self.cur_cells.append((ch, self.cur_attr))
        self.col += 1

    def wrapped_lines(self, width):
        width = max(10, width)
        all_rows = list(self.history) + ([self.cur_cells] if self.cur_cells else [])
        out = []
        for cells in all_rows:
            if not cells:
                out.append([])
                continue
            for i in range(0, len(cells), width):
                out.append(cells[i:i + width])
        return out


def set_pty_size(fd, rows, cols):
    try:
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", max(4, rows), max(20, cols), 0, 0))
    except OSError:
        pass


def pty_echo_enabled(fd):
    try:
        attrs = termios.tcgetattr(fd)
        return bool(attrs[3] & termios.ECHO)
    except (OSError, termios.error):
        return True


def _child_set_ctty():
    try:
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)
    except OSError:
        pass


def run_embedded_cmds(stdscr, cmd_specs, pal, style, notices=None, bg_drawer=None, mouse_enabled=True):
    buf = MiniTermBuffer(pal)
    if notices:
        for msg in notices:
            buf.add_line(f"Note: {msg}", pal["warn"])
        buf.add_line("")

    results = []
    overall_rc = 0
    failed = 0
    spinner = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
    spin_i = 0
    scroll_offset = 0
    stdin_fd = sys.stdin.fileno()

    def render_overlay(active_label, running, hidden_in):
        if bg_drawer:
            bg_drawer()
        h, w = stdscr.getmaxyx()
        box_w = max(46, min(w - 2, int(w * 0.94)))
        box_h = max(10, min(h - 2, int(h * 0.88)))
        top = max(0, (h - box_h) // 2)
        left = max(0, (w - box_w) // 2)
        inner_w = max(20, box_w - 4)
        inner_h = max(4, box_h - 2)
        overlay_hits = []

        b_attr = pal["term_border"] if running else (pal["ok"] if failed == 0 else pal["err"])
        draw_box_frame(stdscr, top, left, box_h, box_w, border_attr=b_attr, style=style, fill=True, bg_attr=pal["bg"])

        sp = spinner[spin_i % len(spinner)] if running else ("✓" if failed == 0 else "✗")
        top_left = [(f"{sp} {active_label}", None, pal["term_title"])]
        if hidden_in and running:
            top_left.append(("🔒 hidden input", None, pal["warn"]))
        draw_notches(stdscr, top, left + 2, left + box_w - 2, top_left, False, b_attr, pal, style)

        wlines = buf.wrapped_lines(inner_w)
        total_lines = len(wlines)
        max_off = max(0, total_lines - inner_h)
        off = max(0, min(scroll_offset, max_off))
        start = max(0, total_lines - inner_h - off)
        visible = wlines[start:start + inner_h]

        for r_idx, cells in enumerate(visible):
            y = top + 1 + r_idx
            x = left + 2
            ci = 0
            while ci < len(cells):
                a = cells[ci][1]
                chunk_chars = [cells[ci][0]]
                ci += 1
                while ci < len(cells) and cells[ci][1] == a:
                    chunk_chars.append(cells[ci][0])
                    ci += 1
                safe_addstr(stdscr, y, x, "".join(chunk_chars), a)
                x += len(chunk_chars)

        if total_lines > inner_h:
            sb_char = style["scrollbar"]
            thumb_h = max(1, int(inner_h * inner_h / total_lines))
            pos_ratio = (start / max(1, total_lines - inner_h))
            thumb_y = int((inner_h - thumb_h) * pos_ratio)
            for r_off in range(inner_h):
                ch_b = sb_char if thumb_y <= r_off < thumb_y + thumb_h else style["box"][5]
                safe_addstr(stdscr, top + 1 + r_off, left + box_w - 1, ch_b, pal["hotkey"] if ch_b == sb_char else b_attr)

        if running:
            bot_segs = [
                ("Ctrl+C abort", {0, 1, 2, 3, 4, 5}, pal["warn"]),
                ("PgUp/PgDn scroll", {0, 1, 2, 3}, pal["dim"]),
                ("type directly for prompts", None, pal["dim"]),
            ]
        else:
            st_lbl = f"exit {overall_rc}"
            bot_segs = [
                ("Enter / Esc close", {0, 1, 2, 3, 4}, pal["ok"] if failed == 0 else pal["warn"], "close"),
                ("↑↓/Wheel scroll", {0, 1}, pal["text"]),
                (st_lbl, None, pal["ok"] if overall_rc == 0 else pal["err"]),
            ]
        draw_notches(stdscr, top + box_h - 1, left + 2, left + box_w - 2, bot_segs, True, b_attr, pal, style, hitboxes=overlay_hits)
        stdscr.refresh()
        return inner_h, inner_w, max_off, (top, left, box_h, box_w), overlay_hits

    special_key_map = {
        curses.KEY_UP: b"\x1b[A",
        curses.KEY_DOWN: b"\x1b[B",
        curses.KEY_RIGHT: b"\x1b[C",
        curses.KEY_LEFT: b"\x1b[D",
        curses.KEY_HOME: b"\x1b[H",
        curses.KEY_END: b"\x1b[F",
        curses.KEY_DC: b"\x1b[3~",
        curses.KEY_BTAB: b"\x1b[Z",
    }
    user_interrupted = False
    set_mouse_enabled(False)
    curses.raw()
    try:
        for idx, (label, cmd) in enumerate(cmd_specs):
            safe_label = sanitize_text(label)
            if idx > 0:
                buf.add_line("")
            buf.add_line(f"══ {safe_label} ══", pal["badge_pac"])
            buf.add_line(f"$ {shlex.join(cmd)}", pal["dim"])
            buf.add_line("")

            inner_h, inner_w, max_off, _, _ = render_overlay(safe_label, True, False)
            try:
                master_fd, slave_fd = pty.openpty()
            except OSError as exc:
                buf.add_line(f"[failed to open PTY: {exc}]", pal["err"])
                results.append((safe_label, 127))
                failed += 1
                if overall_rc == 0:
                    overall_rc = 127
                continue

            set_pty_size(slave_fd, inner_h, inner_w)
            child_env = dict(os.environ)
            child_env["TERM"] = "xterm-256color"
            child_env["COLUMNS"] = str(inner_w)
            child_env["LINES"] = str(inner_h)

            proc = None
            try:
                proc = subprocess.Popen(
                    cmd, stdin=slave_fd, stdout=slave_fd, stderr=slave_fd,
                    start_new_session=True, preexec_fn=_child_set_ctty,
                    close_fds=True, env=child_env,
                )
            except OSError as exc:
                os.close(slave_fd)
                os.close(master_fd)
                buf.add_line(f"[failed to launch command: {exc}]", pal["err"])
                results.append((safe_label, 127))
                failed += 1
                if overall_rc == 0:
                    overall_rc = 127
                continue

            os.close(slave_fd)
            eof = False
            last_tick = time.monotonic()

            try:
                while True:
                    now = time.monotonic()
                    if now - last_tick >= 0.12:
                        spin_i += 1
                        last_tick = now
                        inner_h, inner_w, max_off, _, _ = render_overlay(safe_label, True, not pty_echo_enabled(master_fd))

                    watch_fds = [stdin_fd] if eof else [master_fd, stdin_fd]
                    try:
                        rlist, _, _ = select.select(watch_fds, [], [], 0.05)
                    except (InterruptedError, KeyboardInterrupt):
                        user_interrupted = True
                        try:
                            os.write(master_fd, b"\x03")
                        except OSError:
                            pass
                        continue

                    if master_fd in rlist:
                        try:
                            chunk = os.read(master_fd, 4096)
                            if not chunk:
                                eof = True
                            else:
                                buf.feed_bytes(chunk)
                                scroll_offset = 0
                                inner_h, inner_w, max_off, _, _ = render_overlay(safe_label, True, not pty_echo_enabled(master_fd))
                        except OSError:
                            eof = True

                    if stdin_fd in rlist:
                        stdscr.nodelay(True)
                        try:
                            while True:
                                try:
                                    wch = stdscr.get_wch()
                                except KeyboardInterrupt:
                                    wch = "\x03"
                                except curses.error:
                                    break
                                if isinstance(wch, int):
                                    if wch == curses.KEY_RESIZE:
                                        inner_h, inner_w, max_off, _, _ = render_overlay(safe_label, True, not pty_echo_enabled(master_fd))
                                        set_pty_size(master_fd, inner_h, inner_w)
                                    elif wch == curses.KEY_PPAGE:
                                        scroll_offset = min(max_off, scroll_offset + max(1, inner_h - 2))
                                        render_overlay(safe_label, True, not pty_echo_enabled(master_fd))
                                    elif wch == curses.KEY_NPAGE:
                                        scroll_offset = max(0, scroll_offset - max(1, inner_h - 2))
                                        render_overlay(safe_label, True, not pty_echo_enabled(master_fd))
                                    elif wch == curses.KEY_ENTER:
                                        scroll_offset = 0
                                        os.write(master_fd, b"\r")
                                    elif wch == curses.KEY_BACKSPACE:
                                        os.write(master_fd, b"\x7f")
                                    elif wch in special_key_map:
                                        os.write(master_fd, special_key_map[wch])
                                elif isinstance(wch, str):
                                    if wch in ("\r", "\n"):
                                        scroll_offset = 0
                                        os.write(master_fd, b"\r")
                                    elif wch in ("\x7f", "\b"):
                                        os.write(master_fd, b"\x7f")
                                    elif wch == "\x03":
                                        user_interrupted = True
                                        os.write(master_fd, b"\x03")
                                    elif wch == "\x04":
                                        os.write(master_fd, b"\x04")
                                    elif wch == "\x1b":
                                        os.write(master_fd, b"\x1b")
                                    elif wch == "\t":
                                        os.write(master_fd, b"\t")
                                    elif ord(wch) >= 32:
                                        os.write(master_fd, wch.encode("utf-8", errors="ignore"))
                        except OSError:
                            pass
                        finally:
                            stdscr.nodelay(False)

                    if eof and proc.poll() is not None:
                        break
            finally:
                try:
                    os.close(master_fd)
                except OSError:
                    pass
                rc = proc.wait() if proc else 127

            results.append((safe_label, rc))
            if rc != 0:
                failed += 1
                if overall_rc == 0:
                    overall_rc = rc
            buf.add_line(f"[exit status: {rc}]", pal["ok"] if rc == 0 else pal["err"])
            if user_interrupted or rc == 130:
                if idx + 1 < len(cmd_specs):
                    buf.add_line("[batch aborted by user — remaining items skipped]", pal["warn"])
                break
    finally:
        curses.noraw()
        curses.cbreak()
        set_mouse_enabled(mouse_enabled)

    if len(results) > 1:
        buf.add_line("")
        buf.add_line("══ Batch Summary ══", pal["badge_pac"])
        for s_lbl, rc in results:
            tag = "OK" if rc == 0 else f"FAILED (exit {rc})"
            buf.add_line(f"  • {s_lbl}: {tag}", pal["ok"] if rc == 0 else pal["err"])
        buf.add_line(
            f"Overall: {len(results) - failed}/{len(results)} succeeded, {failed} failed (exit {overall_rc})",
            pal["ok"] if failed == 0 else pal["err"],
        )

    done_title = results[-1][0] if len(results) == 1 else f"Batch Complete ({len(results) - failed}/{len(results)} OK)"
    scroll_offset = 0
    while True:
        inner_h, inner_w, max_off, box_rect, overlay_hits = render_overlay(done_title, False, False)
        kind, ch = read_key(stdscr, poll_ms=-1)
        if kind == "RESIZE":
            continue
        if kind == "MOUSE":
            mx, my, bstate = ch
            top_b, left_b, box_hb, box_wb = box_rect
            if bstate & MOUSE_WHEEL_UP:
                scroll_offset = min(max_off, scroll_offset + 3)
            elif bstate & MOUSE_WHEEL_DOWN:
                scroll_offset = max(0, scroll_offset - 3)
            elif bstate & MOUSE_LEFT_MASK:
                if find_hit(overlay_hits, mx, my) == "close" or not (top_b <= my < top_b + box_hb and left_b <= mx < left_b + box_wb):
                    break
            continue
        if kind == "ESC" or ch in (10, 13, curses.KEY_ENTER, ord("q"), ord("Q")):
            break
        if ch in (curses.KEY_UP, ord("k")):
            scroll_offset = min(max_off, scroll_offset + 1)
        elif ch in (curses.KEY_DOWN, ord("j")):
            scroll_offset = max(0, scroll_offset - 1)
        elif ch == curses.KEY_PPAGE:
            scroll_offset = min(max_off, scroll_offset + max(1, inner_h - 2))
        elif ch == curses.KEY_NPAGE:
            scroll_offset = max(0, scroll_offset - max(1, inner_h - 2))
        elif ch == curses.KEY_HOME:
            scroll_offset = max_off
        elif ch == curses.KEY_END:
            scroll_offset = 0

    return overall_rc, failed, len(results)


def run_external_cmds_classic(stdscr, cmd_specs, notices=None, mouse_enabled=True):
    set_mouse_enabled(False)
    curses.def_prog_mode()
    curses.endwin()
    results = []
    overall_rc = 0
    failed = 0
    try:
        if notices:
            print()
            for msg in notices:
                print(f"\033[33mNote:\033[0m {sanitize_text(msg)}")
        for label, cmd in cmd_specs:
            safe_label = sanitize_text(label)
            print(f"\n\033[36;1m══ {safe_label} ══\033[0m")
            print(f"\033[2m$ {sanitize_text(shlex.join(cmd))}\033[0m\n")
            try:
                res = subprocess.run(cmd, check=False)
                rc = res.returncode
            except KeyboardInterrupt:
                print("\n\033[33m[interrupted by user]\033[0m")
                rc = 130
                results.append((safe_label, rc))
                failed += 1
                if overall_rc == 0:
                    overall_rc = rc
                break
            except OSError as exc:
                print(f"\n\033[31m[failed to launch: {exc}]\033[0m")
                rc = 127
            results.append((safe_label, rc))
            if rc != 0:
                failed += 1
                if overall_rc == 0:
                    overall_rc = rc
            rc_color = "\033[32m" if rc == 0 else "\033[31m"
            print(f"\n{rc_color}[exit status: {rc}]\033[0m")

        if len(results) > 1:
            print("\n\033[36;1m══ Batch Summary ══\033[0m")
            for safe_label, rc in results:
                tag = "\033[32mOK\033[0m" if rc == 0 else f"\033[31mFAILED (exit {rc})\033[0m"
                print(f"  • {safe_label}: {tag}")
            print(f"Overall: {len(results) - failed}/{len(results)} succeeded, {failed} failed (exit {overall_rc})")
        try:
            input("\n\033[2mPress Enter to return to pkgclean TUI...\033[0m")
        except (EOFError, KeyboardInterrupt):
            pass
    finally:
        curses.reset_prog_mode()
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        stdscr.keypad(True)
        set_mouse_enabled(mouse_enabled)
        stdscr.clear()
        stdscr.refresh()
    return overall_rc, failed, len(results)


# ----------------------------------------------------------- drawing primitives
MOUSE_WHEEL_UP = getattr(curses, "BUTTON4_PRESSED", 0x10000)
MOUSE_WHEEL_DOWN = getattr(curses, "BUTTON5_PRESSED", 0x200000)
MOUSE_LEFT_MASK = getattr(curses, "BUTTON1_PRESSED", 0) | getattr(curses, "BUTTON1_CLICKED", 0)
MOUSE_RIGHT_MASK = getattr(curses, "BUTTON3_PRESSED", 0) | getattr(curses, "BUTTON3_CLICKED", 0)


def set_mouse_enabled(enabled):
    try:
        if enabled:
            curses.mouseinterval(0)
            mask = (
                getattr(curses, "BUTTON1_PRESSED", 0)
                | getattr(curses, "BUTTON3_PRESSED", 0)
                | MOUSE_WHEEL_UP
                | MOUSE_WHEEL_DOWN
            )
            curses.mousemask(mask)
        else:
            curses.mousemask(0)
    except curses.error:
        pass


def find_hit(hitboxes, mx, my):
    for y1, y2, x1, x2, tag in reversed(hitboxes):
        if y1 <= my <= y2 and x1 <= mx <= x2:
            return tag
    return None


def read_key(stdscr, poll_ms=-1):
    try:
        stdscr.timeout(poll_ms)
        ch = stdscr.getch()
    except KeyboardInterrupt:
        return ("CHAR", 3)
    finally:
        stdscr.timeout(-1)

    if ch == -1:
        return ("TICK", -1)
    if ch == curses.KEY_RESIZE:
        return ("RESIZE", ch)
    if ch == curses.KEY_MOUSE:
        try:
            _, mx, my, _, bstate = curses.getmouse()
            return ("MOUSE", (mx, my, bstate))
        except curses.error:
            return ("NONE", -1)
    if ch == 27:
        seq = []
        try:
            stdscr.timeout(35)
            nxt = stdscr.getch()
            if nxt != -1:
                seq.append(nxt)
                stdscr.timeout(15)
                for _ in range(15):
                    if 64 <= nxt <= 126 and len(seq) >= 2:
                        break
                    nxt = stdscr.getch()
                    if nxt == -1:
                        break
                    seq.append(nxt)
        finally:
            stdscr.timeout(-1)
        if not seq:
            return ("ESC", 27)
        s = "".join(chr(c) for c in seq if 0 <= c < 128)
        if CTRL_UP_RE.match(s):
            return ("CTRL_UP", ch)
        if CTRL_DN_RE.match(s):
            return ("CTRL_DOWN", ch)
        return ("ESC_SEQ", ch)
    kname = curses.keyname(ch).decode("ascii", "ignore") if ch >= 0 else ""
    if kname == "kUP5":
        return ("CTRL_UP", ch)
    if kname == "kDN5":
        return ("CTRL_DOWN", ch)
    return ("CHAR", ch)


def safe_addstr(win, y, x, text, attr=0):
    h, w = win.getmaxyx()
    if y < 0 or y >= h or x >= w:
        return
    avail = w - x - (1 if y == h - 1 else 0)
    if avail <= 0:
        return
    clean = sanitize_text(text)
    try:
        win.addstr(y, x, clean[:avail], attr)
    except curses.error:
        pass


def draw_box_frame(win, top, left, height, width, border_attr=0, style=None, fill=False, bg_attr=0):
    h, w = win.getmaxyx()
    height = min(height, h - top)
    width = min(width, w - left)
    if height < 3 or width < 6:
        return
    tl, tr, bl, br, hz, vt, _, _, _, _ = style["box"] if style else BOX_SETS["rounded"]
    safe_addstr(win, top, left, tl + hz * (width - 2) + tr, border_attr)
    for row in range(top + 1, top + height - 1):
        if fill:
            safe_addstr(win, row, left, vt, border_attr)
            safe_addstr(win, row, left + 1, " " * (width - 2), bg_attr)
            safe_addstr(win, row, left + width - 1, vt, border_attr)
        else:
            safe_addstr(win, row, left, vt, border_attr)
            safe_addstr(win, row, left + width - 1, vt, border_attr)
    safe_addstr(win, top + height - 1, left, bl + hz * (width - 2) + br, border_attr)


def draw_notches(win, y, left_x, right_limit, segments, is_bottom, border_attr, pal, style, align="left", hitboxes=None):
    _, _, _, _, _, _, to, tc, bo, bc = style["box"]
    use_notch = style["notch"]
    open_c, close_c = ((bo, bc) if is_bottom else (to, tc)) if use_notch else (" ", " ")
    cleaned = []
    for seg in segments:
        if len(seg) == 4:
            t, hi, attr, tag = seg
        else:
            t, hi, attr = seg
            tag = None
        cleaned.append((sanitize_text(t), hi, attr, tag))

    if align == "right":
        chosen = []
        used = 0
        avail = max(0, right_limit - left_x)
        for seg in reversed(cleaned):
            w_seg = len(seg[0]) + 2
            sep = 1 if chosen else 0
            if used + w_seg + sep <= avail:
                chosen.append(seg)
                used += w_seg + sep
        chosen.reverse()
        cx = right_limit - used
        for idx, (txt, hi_set, attr, tag) in enumerate(chosen):
            if idx > 0:
                cx += 1
            start_x = cx
            safe_addstr(win, y, cx, open_c, border_attr)
            cx += 1
            for ci, ch in enumerate(txt):
                c_attr = pal["hotkey"] if (hi_set is not None and ci in hi_set) else attr
                safe_addstr(win, y, cx + ci, ch, c_attr)
            cx += len(txt)
            safe_addstr(win, y, cx, close_c, border_attr)
            cx += 1
            if hitboxes is not None and tag is not None:
                hitboxes.append((y, y, start_x, cx - 1, tag))
        return cx

    cx = left_x
    for idx, (txt, hi_set, attr, tag) in enumerate(cleaned):
        w_seg = len(txt) + 2
        sep = 1 if idx > 0 else 0
        if cx + sep + w_seg > right_limit:
            break
        if sep:
            cx += 1
        start_x = cx
        safe_addstr(win, y, cx, open_c, border_attr)
        cx += 1
        for ci, ch in enumerate(txt):
            c_attr = pal["hotkey"] if (hi_set is not None and ci in hi_set) else attr
            safe_addstr(win, y, cx + ci, ch, c_attr)
        cx += len(txt)
        safe_addstr(win, y, cx, close_c, border_attr)
        cx += 1
        if hitboxes is not None and tag is not None:
            hitboxes.append((y, y, start_x, cx - 1, tag))
    return cx


def draw_meter(win, y, x, width, ratio, pal, style, bg_override=None):
    if width <= 0:
        return
    ratio = max(0.0, min(1.0, ratio))
    filled = ratio * width
    steps = style["meter"]
    for i in range(width):
        pos = i / max(1, width - 1) if width > 1 else 0.0
        if bg_override is not None:
            col_attr = empty_attr = bg_override
        else:
            col_attr = pal["meter_low"] if pos < 0.50 else (pal["meter_mid"] if pos < 0.80 else pal["meter_high"])
            empty_attr = pal["meter_empty"]

        if filled >= i + 1:
            safe_addstr(win, y, x + i, steps[3], col_attr)
        elif filled > i:
            frac = filled - i
            ch = steps[min(3, int(frac * 4))]
            safe_addstr(win, y, x + i, ch, col_attr if ch != steps[0] else empty_attr)
        else:
            safe_addstr(win, y, x + i, steps[0], empty_attr)


def badge_attr(badge, pal):
    if badge in ("PAC", "PAC?", "CACHE"):
        return pal["badge_pac"]
    if badge in ("FGN", "HOOKS"):
        return pal["badge_fgn"]
    if badge in ("FP-U", "FP-S", "FP-DAT"):
        return pal["badge_fp"]
    if badge in ("APPM", "ORPHAN", "ORPHAN (opt)", "LOGS"):
        return pal["badge_appm"]
    if badge in ("AIMG", "LINK"):
        return pal["badge_aimg"]
    if badge in ("TRASH", "DUMP", "WARN"):
        return pal["err"]
    if badge == "LOCK":
        return pal["warn"]
    return pal["badge_dep"]


def wrap_lines(lines, width):
    width = max(12, width)
    out = []
    for raw in lines:
        clean = sanitize_text(raw)
        if not clean:
            out.append("")
            continue
        lead = len(clean) - len(clean.lstrip(" "))
        indent = " " * min(lead, max(0, width // 3))
        sub_indent = " " * min(lead + 2, max(0, width // 2))
        wrapped = textwrap.wrap(
            clean.lstrip(" "),
            width=width,
            initial_indent=indent,
            subsequent_indent=sub_indent,
            break_long_words=True,
            break_on_hyphens=False,
        )
        out.extend(wrapped if wrapped else [""])
    return out


# ----------------------------------------------------------- modals (confirm, actions, themes, audit)
def confirm_modal(stdscr, title, body_lines, pal, style, danger=False):
    scroll = 0
    while True:
        h, w = stdscr.getmaxyx()
        if h < 8 or w < 38:
            return False
        sanitized = [sanitize_text(l) for l in body_lines]
        box_w = min(max(60, max((len(l) for l in sanitized), default=42) + 6), w - 4)
        wrapped = wrap_lines(sanitized, box_w - 6)
        box_h = min(len(wrapped) + 6, h - 2)
        top = max(1, (h - box_h) // 2)
        left = max(1, (w - box_w) // 2)
        vis_rows = max(1, box_h - 5)
        max_scroll = max(0, len(wrapped) - vis_rows)
        scroll = max(0, min(scroll, max_scroll))

        b_attr = pal["err"] if danger else pal["border_act"]
        draw_box_frame(stdscr, top, left, box_h, box_w, border_attr=b_attr, style=style, fill=True, bg_attr=pal["bg"])
        draw_notches(
            stdscr, top, left + 2, left + box_w - 2,
            [(title, None, pal["err"] if danger else pal["title"])],
            False, b_attr, pal, style,
        )

        for idx in range(vis_rows):
            li = scroll + idx
            if li >= len(wrapped):
                break
            line_attr = pal["err"] if (danger and idx == 1) else pal["text"]
            safe_addstr(stdscr, top + 2 + idx, left + 3, wrapped[li], line_attr)

        if max_scroll > 0:
            hint = f"{scroll + 1}-{min(len(wrapped), scroll + vis_rows)}/{len(wrapped)}"
            draw_notches(stdscr, top, left + 2, left + box_w - 2, [(hint, None, pal["dim"])], False, b_attr, pal, style, align="right")

        hitboxes = []
        draw_notches(
            stdscr, top + box_h - 1, left + 2, left + box_w - 2,
            [("y confirm", {0}, pal["ok"] if not danger else pal["err"]), ("N / Enter / Esc cancel", {0}, pal["dim"], "cancel")],
            True, b_attr, pal, style, hitboxes=hitboxes,
        )
        stdscr.refresh()

        kind, ch = read_key(stdscr, poll_ms=-1)
        if kind == "RESIZE":
            continue
        if kind == "MOUSE":
            mx, my, bstate = ch
            if bstate & MOUSE_WHEEL_UP:
                scroll = max(0, scroll - 2)
            elif bstate & MOUSE_WHEEL_DOWN:
                scroll = min(max_scroll, scroll + 2)
            elif bstate & MOUSE_LEFT_MASK:
                if find_hit(hitboxes, mx, my) == "cancel":
                    return False
            continue
        if kind == "ESC":
            return False
        if ch in (curses.KEY_UP, ord("k")):
            scroll = max(0, scroll - 1)
        elif ch in (curses.KEY_DOWN, ord("j")):
            scroll = min(max_scroll, scroll + 1)
        elif ch == curses.KEY_PPAGE:
            scroll = max(0, scroll - vis_rows)
        elif ch == curses.KEY_NPAGE:
            scroll = min(max_scroll, scroll + vis_rows)
        elif ch in (ord("y"), ord("Y")):
            return True
        elif ch in (ord("n"), ord("N"), 10, 13, curses.KEY_ENTER, ord("q"), ord("Q")):
            return False


def prompt_input_modal(stdscr, title, hint_text, initial, pal, style):
    val = initial
    while True:
        h, w = stdscr.getmaxyx()
        box_w = min(62, max(40, w - 6))
        box_h = 7
        top = max(1, (h - box_h) // 2)
        left = max(1, (w - box_w) // 2)

        draw_box_frame(stdscr, top, left, box_h, box_w, border_attr=pal["border_act"], style=style, fill=True, bg_attr=pal["bg"])
        draw_notches(stdscr, top, left + 2, left + box_w - 2, [(title, None, pal["title"])], False, pal["border_act"], pal, style)
        safe_addstr(stdscr, top + 2, left + 3, hint_text[:box_w - 6], pal["dim"])
        safe_addstr(stdscr, top + 4, left + 3, f" {val}_ ".ljust(box_w - 6)[:box_w - 6], pal["search_act"])
        hitboxes = []
        draw_notches(
            stdscr, top + box_h - 1, left + 2, left + box_w - 2,
            [("Enter save", {0, 1, 2, 3, 4}, pal["ok"], "save"), ("Esc cancel", {0, 1, 2}, pal["dim"], "cancel")],
            True, pal["border_act"], pal, style, hitboxes=hitboxes,
        )
        stdscr.refresh()

        kind, ch = read_key(stdscr, poll_ms=-1)
        if kind == "RESIZE":
            continue
        if kind == "MOUSE":
            mx, my, bstate = ch
            if bstate & MOUSE_LEFT_MASK:
                tag = find_hit(hitboxes, mx, my)
                if tag == "save":
                    return val.strip()
                if tag == "cancel" or not (top <= my < top + box_h and left <= mx < left + box_w):
                    return None
            continue
        if kind == "ESC":
            return None
        if ch in (10, 13, curses.KEY_ENTER):
            return val.strip()
        if ch in (curses.KEY_BACKSPACE, 127, 8):
            val = val[:-1]
        elif 32 <= ch <= 126 and len(val) < 36:
            val += chr(ch)


def theme_manager_modal(stdscr, themes, current_name, user_cfg, bg_drawer):
    names = sorted(themes.keys(), key=lambda n: (0 if themes[n]["source"] == "built-in" else 1, n.lower()))
    sel = names.index(current_name) if current_name in names else 0
    scroll = 0
    note_msg = ""
    last_click = (0.0, None)

    while True:
        preview_name = names[sel]
        preview_spec = themes[preview_name]
        pal, style = apply_theme(preview_spec, user_cfg)
        bg_drawer(pal, style, preview_name)

        h, w = stdscr.getmaxyx()
        box_w = min(76, max(50, w - 6))
        box_h = min(max(13, len(names) + 6), h - 4)
        top = max(1, (h - box_h) // 2)
        left = max(1, (w - box_w) // 2)
        vis_rows = max(4, box_h - 4)
        hitboxes = []

        if sel < scroll:
            scroll = sel
        elif sel >= scroll + vis_rows:
            scroll = sel - vis_rows + 1

        draw_box_frame(stdscr, top, left, box_h, box_w, border_attr=pal["border_act"], style=style, fill=True, bg_attr=pal["bg"])
        draw_notches(
            stdscr, top, left + 2, left + box_w - 2,
            [("Theme Manager", None, pal["title"]), (f"preview: {preview_name}", None, pal["ok"])],
            False, pal["border_act"], pal, style,
        )

        split_x = left + min(28, box_w // 2 - 2)
        for ry in range(top + 1, top + box_h - 1):
            safe_addstr(stdscr, ry, split_x, style["box"][5], pal["border"])

        list_w = split_x - left - 2
        for idx in range(vis_rows):
            ti = scroll + idx
            if ti >= len(names):
                break
            tn = names[ti]
            is_cur = (ti == sel)
            is_act = (tn == current_name)
            tag = style["mark_char"] if is_act else " "
            ptr = style["pointer"] if is_cur else " "
            src_dot = "★" if themes[tn]["source"] != "built-in" else " "
            row_txt = f"{ptr}{tag} {tn}{src_dot}".ljust(list_w)[:list_w]
            attr = pal["row_cur"] if is_cur else (pal["ok"] if is_act else pal["text"])
            ry_row = top + 2 + idx
            safe_addstr(stdscr, ry_row, left + 1, row_txt, attr)
            hitboxes.append((ry_row, ry_row, left + 1, split_x - 1, ("theme", ti)))

        rx = split_x + 2
        rw = max(16, (left + box_w - 2) - rx)
        safe_addstr(stdscr, top + 2, rx, preview_name[:rw], pal["title"])
        desc_w = wrap_lines([preview_spec["description"]], rw)
        ry = top + 3
        for dl in desc_w[:2]:
            safe_addstr(stdscr, ry, rx, dl, pal["dim"])
            ry += 1

        if ry < top + box_h - 3:
            safe_addstr(stdscr, ry, rx, f"Box: {style['box_name']}  Meter: {style['meter_name']}  Notch: {style['notch']}"[:rw], pal["text"])
            ry += 1
        if ry < top + box_h - 3:
            safe_addstr(stdscr, ry, rx, "Meter: ", pal["dim"])
            draw_meter(stdscr, ry, rx + 7, min(18, max(6, rw - 8)), 0.85, pal, style)
            ry += 1
        if ry < top + box_h - 3:
            bx = rx
            for b_lbl, b_k in (("PAC", "badge_pac"), ("FGN", "badge_fgn"), ("FP", "badge_fp"), ("AM", "badge_appm"), ("AI", "badge_aimg")):
                if bx + len(b_lbl) + 2 < rx + rw:
                    safe_addstr(stdscr, ry, bx, f"[{b_lbl}]", pal[b_k])
                    bx += len(b_lbl) + 3
            ry += 1
        if ry < top + box_h - 3:
            src_line = "Built-in" if preview_spec["source"] == "built-in" else preview_spec["source"]
            safe_addstr(stdscr, ry, rx, f"Source: {src_line}"[:rw], pal["dim"])
            ry += 1
        if ry < top + box_h - 2 and note_msg:
            safe_addstr(stdscr, ry, rx, note_msg[:rw], pal["warn"])

        draw_notches(
            stdscr, top + box_h - 1, left + 2, left + box_w - 2,
            [
                ("Enter apply", {0, 1, 2, 3, 4}, pal["ok"], "apply"),
                ("n new theme", {0}, pal["text"], "new"),
                ("R reload", {0}, pal["text"], "reload"),
                ("Esc cancel", {0, 1, 2}, pal["dim"], "cancel"),
            ],
            True, pal["border_act"], pal, style, hitboxes=hitboxes,
        )
        stdscr.refresh()

        kind, ch = read_key(stdscr, poll_ms=-1)
        note_msg = ""
        if kind == "RESIZE":
            continue
        if kind == "MOUSE":
            mx, my, bstate = ch
            if bstate & MOUSE_WHEEL_UP:
                sel = max(0, sel - 1)
                continue
            if bstate & MOUSE_WHEEL_DOWN:
                sel = min(len(names) - 1, sel + 1)
                continue
            if bstate & MOUSE_RIGHT_MASK:
                return current_name, themes, "Theme unchanged."
            if bstate & MOUSE_LEFT_MASK:
                tag = find_hit(hitboxes, mx, my)
                if tag == "cancel" or not (top <= my < top + box_h and left <= mx < left + box_w):
                    return current_name, themes, "Theme unchanged."
                if tag == "apply":
                    ch = 10
                elif tag == "new":
                    ch = ord("n")
                elif tag == "reload":
                    ch = ord("R")
                elif isinstance(tag, tuple) and tag[0] == "theme":
                    ti = tag[1]
                    now = time.monotonic()
                    if ti == sel and last_click[1] == ti and (now - last_click[0]) < 0.40:
                        ch = 10
                    else:
                        sel = ti
                        last_click = (now, ti)
                        continue
                else:
                    continue
            else:
                continue
        if kind == "ESC" or ch in (ord("q"), ord("Q")):
            return current_name, themes, "Theme unchanged."
        if ch in (curses.KEY_UP, ord("k")):
            sel = (sel - 1) % len(names)
        elif ch in (curses.KEY_DOWN, ord("j")):
            sel = (sel + 1) % len(names)
        elif ch in (10, 13, curses.KEY_ENTER):
            ok, msg = save_config_theme(preview_name)
            return preview_name, themes, (f"Theme '{preview_name}' saved to config.toml." if ok else f"Applied '{preview_name}' (save failed: {msg})")
        elif ch == ord("n"):
            new_n = prompt_input_modal(
                stdscr, "Export New Custom Theme",
                f"Creates ~/.config/pkgclean/themes/<name>.toml from '{preview_name}':",
                f"my-{preview_name}", pal, style,
            )
            if new_n:
                ok, res = export_theme_file(new_n, preview_spec)
                if ok:
                    themes = load_all_themes()
                    names = sorted(themes.keys(), key=lambda n: (0 if themes[n]["source"] == "built-in" else 1, n.lower()))
                    if new_n in names:
                        sel = names.index(new_n)
                    note_msg = f"Exported: {res}"
                else:
                    note_msg = f"Export failed: {res}"
        elif ch in (ord("R"), ord("r")):
            themes = load_all_themes()
            names = sorted(themes.keys(), key=lambda n: (0 if themes[n]["source"] == "built-in" else 1, n.lower()))
            sel = names.index(preview_name) if preview_name in names else 0
            note_msg = f"Reloaded {len(themes)} themes."


def validate_audit_action(cur_f):
    """Re-validate audit target safety immediately before executing any cleanup."""
    kind = cur_f.get("kind", "")
    home_real = os.path.realpath(os.environ.get("HOME", ""))
    if kind == "pacman_op":
        if os.path.exists("/var/lib/pacman/db.lck"):
            return "Pacman transaction in progress (/var/lib/pacman/db.lck exists); aborted safely."
        return None
    if kind in ("unmatched_dir", "flatpak_data"):
        p = cur_f.get("target", "")
        if not p or os.path.islink(p) or not os.path.isdir(p):
            return "Path changed or is no longer a regular directory; aborted."
        rp = os.path.realpath(p)
        if os.path.abspath(p) != rp:
            return "Path changed or resolves through a symlink; aborted. Press R to rescan."
        trash_root = get_xdg_trash_dir(home_real)
        trash_root_real = os.path.realpath(trash_root) if trash_root else ""
        if (
            (trash_root_real and (rp == trash_root_real or rp.startswith(trash_root_real + os.sep)))
            or is_protected_home_path(rp, home_real, check_top_level=True)
            or not is_safe_unmounted_path(rp, home_real)
        ):
            return "Refused: path is protected, inside Trash, or on/contains a mounted filesystem."
        if not (shutil.which("trash-put") or shutil.which("gio")):
            return "Refused: neither trash-put nor gio found to trash directory."
        if kind == "unmatched_dir":
            if os.path.exists("/var/lib/pacman/db.lck"):
                return "Pacman transaction in progress (/var/lib/pacman/db.lck exists); aborted safely."
            known, _, fp_installed, fp_ok, fp_has_footprint, pac_ok, am_installed, am_ok, am_has_footprint = build_known_app_tokens(home_real)
            failed_sources = audit_inventory_failures(
                fp_installed, fp_ok, fp_has_footprint, pac_ok, am_installed, am_ok, am_has_footprint
            )
            if failed_sources:
                return f"Refused: live inventory check failed ({', '.join(failed_sources)}); preserving folder."
            if is_known_folder_name(os.path.basename(rp), known):
                return "Aborted: folder now matches an installed application; press R to rescan."
            scan_mtime_ns = cur_f.get("scan_mtime_ns")
            if scan_mtime_ns is None:
                return "Refused: original directory timestamp was unavailable at scan time; press R to rescan."
            try:
                if os.lstat(rp).st_mtime_ns != scan_mtime_ns:
                    return "Aborted: folder was modified since the audit scan; press R to rescan."
            except OSError:
                return "Path could not be verified before trashing; aborted."
            scan_snap = cur_f.get("scan_snapshot")
            if scan_snap is None:
                return "Refused: complete folder snapshot was unavailable at scan time; inspect manually or press R to rescan."
            cur_snap = dir_tree_snapshot(rp)
            if cur_snap is None:
                return "Refused: folder could not be completely verified (exceeds entry limit or unreadable); aborted."
            if cur_snap != scan_snap:
                return "Aborted: folder contents or metadata changed since the audit scan; press R to rescan."
        elif kind == "flatpak_data":
            app_id = cur_f.get("app_id", "")
            if not shutil.which("flatpak"):
                return "Refused: flatpak command is unavailable; preserving data directory."
            for scope in ("--user", "--system"):
                rc, out, _ = run_capture(["flatpak", "list", "--app", scope, "--columns=application"])
                if rc != 0:
                    return f"Could not verify Flatpak ({scope}) status; preserving data directory."
                if app_id in {ln.strip() for ln in out.splitlines()}:
                    return f"Flatpak '{app_id}' is installed in {scope} scope; preserving data directory."
        return None
    if kind == "trash_empty":
        expected = get_xdg_trash_dir(home_real)
        p = cur_f.get("target", "")
        if not expected or not p or os.path.islink(p) or not os.path.isdir(p):
            return "Trash directory changed or is unsafe; aborted."
        rp = os.path.realpath(p)
        if os.path.abspath(p) != rp:
            return "Trash path changed or resolves through a symlink; aborted. Press R to rescan."
        exp_real = os.path.realpath(expected)
        if os.path.abspath(expected) != exp_real or rp != exp_real or not home_real or not rp.startswith(home_real + os.sep):
            return "Refused: target does not match the canonical XDG home Trash directory."
        parts = rp[len(home_real) + 1:].lower().split(os.sep)
        if any(part in PROTECTED_COMPONENTS for part in parts):
            return "Refused: Trash directory resolves inside a protected folder."
        if not is_safe_unmounted_path(rp, home_real):
            return "Refused: Trash directory is on or contains a mounted filesystem."
        for sub in ("files", "info"):
            sub_dir = os.path.join(rp, sub)
            if os.path.lexists(sub_dir):
                sub_real = os.path.realpath(sub_dir)
                if (
                    os.path.islink(sub_dir)
                    or not os.path.isdir(sub_dir)
                    or os.path.abspath(sub_dir) != sub_real
                    or not is_safe_unmounted_path(sub_real, home_real)
                ):
                    return f"Refused: Trash/{sub} is a symlink, non-directory, or on/contains a mount."
        if not trash_empty_supports_dir():
            return "Refused: trash-empty does not support --trash-dir."
        return None
    if kind == "broken_link":
        p = cur_f.get("target", "")
        if not p or not os.path.islink(p) or os.path.exists(p):
            return "Target is no longer a broken symlink; aborted."
        parent_dir = os.path.dirname(p)
        if not parent_dir or os.path.islink(parent_dir) or not os.path.isdir(parent_dir):
            return "Refused: symlink parent directory is missing or a symlink."
        parent_real = os.path.realpath(parent_dir)
        if os.path.abspath(parent_dir) != parent_real:
            return "Refused: symlink parent resolves through a symlink; press R to rescan."
        if (
            not home_real
            or not parent_real.startswith(home_real + os.sep)
            or is_protected_home_path(parent_real, home_real)
            or not is_same_mount(parent_real, home_real)
        ):
            return "Refused: symlink parent is outside safe HOME or on a mounted filesystem."
        if not (shutil.which("trash-put") or shutil.which("gio")):
            return "Refused: neither trash-put nor gio found to trash broken symlink."
        return None
    return None


def audit_modal(stdscr, pal, style, run_cmd_fn, bg_drawer):
    def draw_scanning():
        bg_drawer()
        h, w = stdscr.getmaxyx()
        bw, bh = min(50, w - 4), 5
        t, l = max(1, (h - bh) // 2), max(1, (w - bw) // 2)
        draw_box_frame(stdscr, t, l, bh, bw, border_attr=pal["border_act"], style=style, fill=True, bg_attr=pal["bg"])
        safe_addstr(stdscr, t + 2, l + 3, "Scanning orphans, cache, leftovers & links…", pal["title"])
        stdscr.refresh()

    draw_scanning()
    findings = run_system_audit()
    tab_idx = 0
    cursor = 0
    scroll = 0
    status = f"Found {len(findings)} item(s) across system & home."
    status_level = ""
    last_click = (0.0, None)

    while True:
        active_cat = AUDIT_TABS[tab_idx]
        vis = [f for f in findings if active_cat == "All" or f["cat"] == active_cat]
        if vis:
            cursor = max(0, min(cursor, len(vis) - 1))
        else:
            cursor = 0
            scroll = 0

        total_bytes = sum(f.get("size_bytes", 0) for f in vis)
        max_sz = max((f.get("size_bytes", 0) for f in vis), default=1) or 1

        bg_drawer()
        h, w = stdscr.getmaxyx()
        box_w = max(52, min(w - 2, int(w * 0.94)))
        box_h = max(12, min(h - 2, int(h * 0.88)))
        top = max(0, (h - box_h) // 2)
        left = max(0, (w - box_w) // 2)
        inner_w = max(20, box_w - 4)
        hitboxes = []

        draw_box_frame(stdscr, top, left, box_h, box_w, border_attr=pal["border_act"], style=style, fill=True, bg_attr=pal["bg"])

        tab_segs = [("Audit", None, pal["title"])]
        for i, cat in enumerate(AUDIT_TABS):
            cnt = len(findings) if cat == "All" else sum(1 for f in findings if f["cat"] == cat)
            lbl = f"{cat}:{cnt}" if (cat != "All" and cnt > 0) else cat
            tab_segs.append((lbl, None, pal["tab_act"] if i == tab_idx else pal["dim"], ("cat", i)))
        cx = draw_notches(stdscr, top, left + 2, left + box_w - 2, tab_segs, False, pal["border_act"], pal, style, hitboxes=hitboxes)
        draw_notches(
            stdscr, top, cx + 1, left + box_w - 2,
            [(f"Reclaimable: {fmt_bytes(total_bytes, True)}", None, pal["warn"] if total_bytes else pal["ok"])],
            False, pal["border_act"], pal, style, align="right",
        )

        safe_addstr(stdscr, top + 1, left + 2, "Type".ljust(10) + "Item / Path".ljust(max(12, inner_w - 26)) + "Size".rjust(7) + "  Share", pal["dim"])

        detail_h = 3
        list_h = max(2, box_h - 4 - detail_h)
        if cursor < scroll:
            scroll = cursor
        elif cursor >= scroll + list_h:
            scroll = cursor - list_h + 1

        if not vis:
            safe_addstr(stdscr, top + 3, left + 3, "Clean! Nothing flagged in this category.", pal["ok"])
        else:
            name_w = max(12, inner_w - 26)
            for idx in range(scroll, min(len(vis), scroll + list_h)):
                y = top + 2 + (idx - scroll)
                f = vis[idx]
                is_cur = (idx == cursor)
                b_txt = f"{f['badge']:<9}"
                nm = sanitize_text(f["name"])
                if len(nm) > name_w:
                    nm = nm[:max(1, name_w - 1)] + "…"
                sz_b = f.get("size_bytes", 0)
                sz_s = ((">" if f.get("size_partial") else "") + fmt_bytes(sz_b, True)).rjust(7)
                ratio = (sz_b / max_sz) if sz_b else 0.0

                if is_cur:
                    safe_addstr(stdscr, y, left + 1, " " * (box_w - 2), pal["row_cur"])
                    safe_addstr(stdscr, y, left + 2, f"{b_txt} {nm.ljust(name_w)} {sz_s} ", pal["row_cur"])
                    draw_meter(stdscr, y, left + 2 + 10 + name_w + 9, 7, ratio, pal, style, bg_override=pal["row_cur"])
                else:
                    safe_addstr(stdscr, y, left + 2, b_txt, badge_attr(f["badge"], pal))
                    safe_addstr(stdscr, y, left + 12, nm.ljust(name_w), pal["text"])
                    safe_addstr(stdscr, y, left + 13 + name_w, sz_s, pal["warn"] if ratio > 0.5 else pal["dim"])
                    draw_meter(stdscr, y, left + 21 + name_w, 7, ratio, pal, style)
                hitboxes.append((y, y, left + 1, left + box_w - 2, ("row", idx)))

        div_y = top + box_h - 1 - detail_h
        safe_addstr(stdscr, div_y, left + 2, style["box"][4] * inner_w, pal["border"])
        if vis:
            cur_f = vis[cursor]
            safe_addstr(stdscr, div_y + 1, left + 2, f"Detail: {cur_f['detail']}"[:inner_w], pal["text"])
            if status_level and status:
                if status_level == "err":
                    safe_addstr(stdscr, div_y + 2, left + 2, f"✗ {status}"[:inner_w], pal["err"])
                elif status_level == "warn":
                    safe_addstr(stdscr, div_y + 2, left + 2, f"▲ {status}"[:inner_w], pal["warn"])
                else:
                    safe_addstr(stdscr, div_y + 2, left + 2, f"✓ {status}"[:inner_w], pal["ok"])
            else:
                act_hint = f"Action: {cur_f['target']}" if cur_f.get("cmd") else "Info only (no auto-action)"
                safe_addstr(stdscr, div_y + 2, left + 2, act_hint[:inner_w], pal["dim"])
        elif status:
            s_attr = pal["err"] if status_level == "err" else (pal["warn"] if status_level == "warn" else pal["ok"])
            safe_addstr(stdscr, div_y + 1, left + 2, status[:inner_w], s_attr)

        draw_notches(
            stdscr, top + box_h - 1, left + 2, left + box_w - 2,
            [
                ("Tab category", {0, 1, 2}, pal["text"], "next_cat"),
                ("Enter clean item", {0, 1, 2, 3, 4}, pal["ok"], "clean"),
                ("R rescan", {0}, pal["text"], "rescan"),
                ("Esc close", {0, 1, 2}, pal["dim"], "close"),
            ],
            True, pal["border_act"], pal, style, hitboxes=hitboxes,
        )
        stdscr.refresh()

        kind, ch = read_key(stdscr, poll_ms=-1)
        status_level = ""
        if kind == "RESIZE":
            continue
        if kind == "MOUSE":
            mx, my, bstate = ch
            if bstate & MOUSE_WHEEL_UP:
                if vis and cursor > 0:
                    cursor -= 1
                continue
            if bstate & MOUSE_WHEEL_DOWN:
                if vis and cursor < len(vis) - 1:
                    cursor += 1
                continue
            if bstate & MOUSE_RIGHT_MASK:
                tag = find_hit(hitboxes, mx, my)
                if isinstance(tag, tuple) and tag[0] == "row":
                    cursor = tag[1]
                    ch = 10
                else:
                    return
            elif bstate & MOUSE_LEFT_MASK:
                tag = find_hit(hitboxes, mx, my)
                if tag == "close" or not (top <= my < top + box_h and left <= mx < left + box_w):
                    return
                if tag == "next_cat":
                    ch = 9
                elif tag == "rescan":
                    ch = ord("R")
                elif tag == "clean":
                    ch = 10
                elif isinstance(tag, tuple) and tag[0] == "cat":
                    tab_idx = tag[1]
                    cursor = 0
                    scroll = 0
                    continue
                elif isinstance(tag, tuple) and tag[0] == "row":
                    idx_r = tag[1]
                    now = time.monotonic()
                    if idx_r == cursor and last_click[1] == idx_r and (now - last_click[0]) < 0.40:
                        ch = 10
                    else:
                        cursor = idx_r
                        last_click = (now, idx_r)
                        continue
                else:
                    continue
            else:
                continue
        if kind == "ESC" or ch in (ord("q"), ord("Q")):
            return
        if ch in (curses.KEY_UP, ord("k")):
            if vis and cursor > 0:
                cursor -= 1
        elif ch in (curses.KEY_DOWN, ord("j")):
            if vis and cursor < len(vis) - 1:
                cursor += 1
        elif ch == curses.KEY_PPAGE:
            cursor = max(0, cursor - list_h)
        elif ch == curses.KEY_NPAGE:
            cursor = min(max(0, len(vis) - 1), cursor + list_h)
        elif ch in (9, curses.KEY_BTAB):
            tab_idx = (tab_idx + (1 if ch == 9 else -1)) % len(AUDIT_TABS)
            cursor = 0
            scroll = 0
        elif ch in (ord("R"), ord("r")):
            draw_scanning()
            findings = run_system_audit()
            status = f"Rescanned: {len(findings)} item(s) found."
        elif ch in (10, 13, curses.KEY_ENTER):
            if not vis:
                continue
            cur_f = vis[cursor]
            if not cur_f.get("cmd"):
                status = "Informational item — inspect manually."
                status_level = "warn"
                continue
            if confirm_modal(stdscr, cur_f["confirm_title"], cur_f["confirm_lines"], pal, style, danger=cur_f.get("danger", False)):
                err_msg = validate_audit_action(cur_f)
                if err_msg:
                    status = err_msg
                    status_level = "warn"
                else:
                    rc, failed, _ = run_cmd_fn([(cur_f["confirm_title"], cur_f["cmd"])], None)
                    draw_scanning()
                    findings = run_system_audit()
                    if failed > 0 or rc != 0:
                        status = f"Cleanup failed (exit {rc}); {len(findings)} item(s) remaining."
                        status_level = "err"
                    else:
                        status = f"Cleanup succeeded; {len(findings)} item(s) remaining."
                        status_level = "ok"


def build_action_choices(targets, pending_count, pending_msg):
    if not targets:
        choices = []
        if pending_count > 0 or pending_msg:
            choices.append(("review", "1. Review Pending Hook Cleanups (pkgclean review)"))
        choices.append(("audit", "2. System Bloat & Junk Audit (d)"))
        choices.append(("themes", "3. Theme Manager (t)"))
        return choices

    pac_count = sum(1 for t in targets if t["is_pacman"])
    if pac_count == 0:
        deps_label = "5. Inspect Dependencies [Pacman/Foreign only - unavailable]"
    elif pac_count < len(targets):
        deps_label = f"5. Inspect Dependencies ({pac_count}/{len(targets)}: Pacman/Foreign only)"
    else:
        deps_label = "5. Inspect Dependencies (Required By / Optional For)"

    return [
        ("dry_run", "1. Dry-Run Preview (pkgclean --dry-run rm ...)"),
        ("rm_trash", "2. Uninstall + Trash Leftovers (pkgclean rm ...)"),
        ("rm_hard", "3. Uninstall + Permanently Delete Leftovers (--rm)"),
        ("scan", "4. Scan Leftovers Only (pkgclean scan ...)"),
        ("deps", deps_label),
        ("review", "6. Review Pending Hook Cleanups (pkgclean review)"),
        ("audit", "7. System Bloat & Junk Audit (orphans, cache, leftovers)"),
        ("themes", "8. Theme Manager (live switch / export custom themes)"),
    ]


def action_menu_modal(stdscr, actions, title, pal, style):
    sel = 0
    scroll = 0
    while True:
        h, w = stdscr.getmaxyx()
        if h < 8 or w < 38 or not actions:
            return None
        box_w = min(68, w - 4)
        box_h = min(len(actions) + 4, h - 2)
        top = max(1, (h - box_h) // 2)
        left = max(1, (w - box_w) // 2)
        vis_rows = max(1, box_h - 3)

        if sel < scroll:
            scroll = sel
        elif sel >= scroll + vis_rows:
            scroll = sel - vis_rows + 1

        draw_box_frame(stdscr, top, left, box_h, box_w, border_attr=pal["border_act"], style=style, fill=True, bg_attr=pal["bg"])
        draw_notches(stdscr, top, left + 2, left + box_w - 2, [(title, None, pal["title"])], False, pal["border_act"], pal, style)
        if len(actions) > vis_rows:
            draw_notches(stdscr, top, left + 2, left + box_w - 2, [(f"{sel + 1}/{len(actions)}", None, pal["dim"])], False, pal["border_act"], pal, style, align="right")

        hitboxes = []
        ptr = style["pointer"]
        for idx in range(vis_rows):
            ai = scroll + idx
            if ai >= len(actions):
                break
            act_id, label = actions[ai]
            prefix = f"{ptr} " if ai == sel else "  "
            text = f"{prefix}{sanitize_text(label)}".ljust(box_w - 4)[:box_w - 4]
            attr = pal["row_cur"] if ai == sel else (pal["err"] if act_id == "rm_hard" else pal["text"])
            ry_a = top + 2 + idx
            safe_addstr(stdscr, ry_a, left + 2, text, attr)
            hitboxes.append((ry_a, ry_a, left + 1, left + box_w - 2, ("act", ai)))

        draw_notches(
            stdscr, top + box_h - 1, left + 2, left + box_w - 2,
            [("↑↓ move", {0, 1}, pal["text"]), ("Enter run", {0, 1, 2, 3, 4}, pal["text"]), ("Esc close", {0, 1, 2}, pal["dim"], "close")],
            True, pal["border_act"], pal, style, hitboxes=hitboxes,
        )
        stdscr.refresh()

        kind, ch = read_key(stdscr, poll_ms=-1)
        if kind == "RESIZE":
            continue
        if kind == "MOUSE":
            mx, my, bstate = ch
            if bstate & MOUSE_WHEEL_UP:
                sel = max(0, sel - 1)
            elif bstate & MOUSE_WHEEL_DOWN:
                sel = min(len(actions) - 1, sel + 1)
            elif bstate & MOUSE_RIGHT_MASK:
                return None
            elif bstate & MOUSE_LEFT_MASK:
                tag = find_hit(hitboxes, mx, my)
                if isinstance(tag, tuple) and tag[0] == "act":
                    return actions[tag[1]][0]
                if tag == "close" or not (top <= my < top + box_h and left <= mx < left + box_w):
                    return None
            continue
        if kind == "ESC" or ch in (ord("q"), ord("Q"), ord(" ")):
            return None
        if ch in (curses.KEY_UP, ord("k")):
            sel = (sel - 1) % len(actions)
        elif ch in (curses.KEY_DOWN, ord("j")):
            sel = (sel + 1) % len(actions)
        elif ch in (10, 13, curses.KEY_ENTER):
            return actions[sel][0]


def build_commands(action, targets):
    specs = []
    notices = []
    if action == "review":
        return [("Review Pending Pacman Hook Cleanups", [PKGCLEAN_BIN, "review"])], notices
    if action == "dry_run":
        for t in targets:
            specs.append((f"Dry-Run Preview: {t['name']}", [PKGCLEAN_BIN, "--dry-run", "rm", t["cli_target"]]))
        return specs, notices
    if action == "rm_trash":
        for t in targets:
            specs.append((f"Uninstall (Trash Leftovers): {t['name']}", [PKGCLEAN_BIN, "rm", t["cli_target"]]))
        return specs, notices
    if action == "rm_hard":
        for t in targets:
            specs.append((f"Uninstall (PERMANENT Delete): {t['name']}", [PKGCLEAN_BIN, "--rm", "rm", t["cli_target"]]))
        return specs, notices
    if action == "scan":
        terms = []
        for t in targets:
            for term in t["scan_terms"]:
                if term and term not in terms:
                    terms.append(term)
        if terms:
            specs.append((f"Scan Leftovers: {', '.join(terms[:4])}", [PKGCLEAN_BIN, "scan", *terms]))
        return specs, notices
    if action == "deps":
        skipped = [t["name"] for t in targets if not t["is_pacman"]]
        if skipped:
            notices.append(f"Skipping non-Pacman selections for dependency inspection: {', '.join(skipped)}")
        for t in targets:
            if t["is_pacman"]:
                specs.append((f"Inspect Dependencies: {t['name']}", [PKGCLEAN_BIN, "inspect-deps", t["id"]]))
        return specs, notices
    return specs, notices


def active_selection(filtered, cursor, manual_selected, range_anchor):
    visible_keys = {it["cli_target"] for it in filtered}
    sel = {k for k in manual_selected if k in visible_keys}
    if range_anchor is not None and filtered:
        lo = max(0, min(range_anchor, cursor))
        hi = min(len(filtered) - 1, max(range_anchor, cursor))
        for i in range(lo, hi + 1):
            sel.add(filtered[i]["cli_target"])
    return sel


def format_confirm_targets(targets, lead_lines):
    lines = [sanitize_text(l) for l in lead_lines]
    lines.append("")
    for t in targets:
        sz = fmt_bytes(t.get("size_bytes", 0), compact=True)
        lines.append(f"  • {sanitize_text(t['name'])}  [{sanitize_text(t['source_label'])} · {sz}]")
        if t["tab"] == "AppImage":
            lines.append(f"      path: {sanitize_text(t['id'])}")
        else:
            lines.append(f"      target: {sanitize_text(t['cli_target'])}")
    return lines


def draw_dashboard(stdscr, w, view_mode, telemetry, pending_count, pending_msg, pending_is_err, inv_warnings, cur_selected, items, pal, style, hitboxes=None):
    """Top dashboard: clean view notches only on top-left (audit & theme moved to dedicated tools panel)."""
    dash_h = 6
    b_attr = pal["border"]
    draw_box_frame(stdscr, 0, 0, dash_h, w, border_attr=b_attr, style=style)

    # Top border left: ONLY view switcher notches (¹apps, ²explicit, ³all)
    left_segs = []
    for idx, (label, hi) in enumerate(VIEW_NOTCHES):
        left_segs.append((label, {hi}, pal["tab_act"] if idx == view_mode else pal["dim"], ("view", idx)))
    cx_left = draw_notches(stdscr, 0, 2, w - 2, left_segs, False, b_attr, pal, style, hitboxes=hitboxes)

    # Top border center: live clock
    now_str = datetime.datetime.now().strftime("%H:%M:%S")
    clk_x = max(cx_left + 2, (w - len(now_str) - 2) // 2)
    if clk_x + len(now_str) + 4 < w - 24:
        draw_notches(stdscr, 0, clk_x, w - 2, [(now_str, None, pal["title"])], False, b_attr, pal, style)

    # Top border right: package count & version
    right_segs = [
        (f"{telemetry['total_pac_pkgs']} pkgs", None, pal["text"]),
        (f"pkgclean {VERSION}", None, pal["dim"]),
    ]
    draw_notches(stdscr, 0, cx_left + 2, w - 2, right_segs, False, b_attr, pal, style, align="right")

    inner_w = w - 4
    show_3 = inner_w >= 86
    vt = style["box"][5]
    if show_3:
        c1_x, c1_w = 2, int(inner_w * 0.37)
        c2_x, c2_w = c1_x + c1_w + 1, int(inner_w * 0.33)
        c3_x, c3_w = c2_x + c2_w + 1, max(16, (w - 2) - (c2_x + c2_w + 1))
        for ry in range(1, dash_h - 1):
            safe_addstr(stdscr, ry, c2_x - 1, vt, pal["border"])
            safe_addstr(stdscr, ry, c3_x - 1, vt, pal["border"])
    else:
        c1_x, c1_w = 2, int(inner_w * 0.52)
        c2_x, c2_w = c1_x + c1_w + 1, max(16, (w - 2) - (c1_x + c1_w + 1))
        c3_x = c3_w = 0
        for ry in range(1, dash_h - 1):
            safe_addstr(stdscr, ry, c2_x - 1, vt, pal["border"])

    disk_pct = telemetry["disk_pct"]
    bar_w1 = max(6, min(14, c1_w - 24))
    safe_addstr(stdscr, 1, c1_x, "Disk /", pal["title"])
    disk_val = f"{fmt_bytes(telemetry['disk_used'], True)}/{fmt_bytes(telemetry['disk_total'], True)}"
    safe_addstr(stdscr, 1, c1_x + c1_w - len(disk_val) - 1, disk_val, pal["text"])

    safe_addstr(stdscr, 2, c1_x, "Used  ", pal["dim"])
    draw_meter(stdscr, 2, c1_x + 7, bar_w1, disk_pct, pal, style)
    safe_addstr(stdscr, 2, c1_x + 8 + bar_w1, f"{int(disk_pct * 100):>3}%", pal["text"])

    trash_prefix = ">" if telemetry["trash_partial"] else ""
    trash_str = f"{trash_prefix}{fmt_bytes(telemetry['trash_bytes'], True)}"
    trash_ratio = min(1.0, telemetry["trash_bytes"] / (2 * 1024**3)) if telemetry["trash_bytes"] else 0.0
    safe_addstr(stdscr, 3, c1_x, "Trash ", pal["dim"])
    draw_meter(stdscr, 3, c1_x + 7, bar_w1, trash_ratio, pal, style)
    safe_addstr(stdscr, 3, c1_x + 8 + bar_w1, trash_str[:max(1, c1_w - 9 - bar_w1)], pal["warn"] if telemetry["trash_bytes"] else pal["dim"])

    cache_str = f"{fmt_bytes(telemetry['cache_bytes'], True)} ({telemetry['cache_pkgs']})"
    cache_ratio = min(1.0, telemetry["cache_bytes"] / (4 * 1024**3)) if telemetry["cache_bytes"] else 0.0
    safe_addstr(stdscr, 4, c1_x, "Cache ", pal["dim"])
    draw_meter(stdscr, 4, c1_x + 7, bar_w1, cache_ratio, pal, style)
    safe_addstr(stdscr, 4, c1_x + 8 + bar_w1, cache_str[:max(1, c1_w - 9 - bar_w1)], pal["text"])

    tc = telemetry["tab_counts"]
    max_tc = max(1, max(tc.values()))
    src_rows = [
        ("Pacman ", tc["Pacman"], pal["badge_pac"]),
        ("Foreign", tc["Foreign"], pal["badge_fgn"]),
        ("Flatpak", tc["Flatpak"], pal["badge_fp"]),
        ("AppM/AI", tc["AppMan"] + tc["AppImage"], pal["badge_aimg"]),
    ]
    bar_w2 = max(5, min(14, c2_w - 16))
    for i, (lbl, cnt, b_col) in enumerate(src_rows):
        ry = 1 + i
        safe_addstr(stdscr, ry, c2_x + 1, lbl, b_col if cnt > 0 else pal["dim"])
        safe_addstr(stdscr, ry, c2_x + 9, f"{cnt:>4}", pal["text"] if cnt > 0 else pal["dim"])
        draw_meter(stdscr, ry, c2_x + 14, bar_w2, (cnt / max_tc) if cnt else 0.0, pal, style)

    if show_3:
        sel_bytes = sum(it.get("size_bytes", 0) for it in items if it["cli_target"] in cur_selected)
        safe_addstr(stdscr, 1, c3_x + 1, "Hooks   ", pal["dim"])
        if pending_msg:
            safe_addstr(stdscr, 1, c3_x + 9, pending_msg[:c3_w - 10], pal["err"] if pending_is_err else pal["warn"])
        elif pending_count > 0:
            safe_addstr(stdscr, 1, c3_x + 9, f"{pending_count} pending [r]"[:c3_w - 10], pal["warn"])
        else:
            safe_addstr(stdscr, 1, c3_x + 9, "clean (0 pending)"[:c3_w - 10], pal["ok"])

        safe_addstr(stdscr, 2, c3_x + 1, "Listed  ", pal["dim"])
        safe_addstr(stdscr, 2, c3_x + 9, f"{len(items)} · {fmt_bytes(telemetry['items_total_bytes'], True)}"[:c3_w - 10], pal["text"])

        safe_addstr(stdscr, 3, c3_x + 1, "Marked  ", pal["dim"])
        if cur_selected:
            safe_addstr(stdscr, 3, c3_x + 9, f"{len(cur_selected)} ({fmt_bytes(sel_bytes, True)})"[:c3_w - 10], pal["row_marked"])
        else:
            safe_addstr(stdscr, 3, c3_x + 9, "none (Ctrl+↑↓ / v)"[:c3_w - 10], pal["dim"])

        safe_addstr(stdscr, 4, c3_x + 1, "Status  ", pal["dim"])
        if inv_warnings:
            safe_addstr(stdscr, 4, c3_x + 9, f"! {inv_warnings[0]}"[:c3_w - 10], pal["err"])
        else:
            safe_addstr(stdscr, 4, c3_x + 9, "Trash-first ready"[:c3_w - 10], pal["dim"])

    return dash_h


def draw_search_and_tools_row(stdscr, top, w, left_w, show_info, search_mode, search_query, theme_name, pal, style, compact=False, hitboxes=None):
    """Dedicated Search panel above Application box + Tools (Audit & Theme) panel above Info box."""
    if compact:
        s_txt = f" ⌕ Search: {search_query}_ " if search_mode else (f" ⌕ Search: {search_query} " if search_query else " ⌕ Search [s]: type to search… ")
        s_attr = pal["search_act"] if search_mode else (pal["ok"] if search_query else pal["dim"])
        safe_addstr(stdscr, top, 1, s_txt[:max(10, w - 28)], s_attr)
        tools_x = max(2, w - 26)
        safe_addstr(stdscr, top, tools_x, "d", pal["hotkey"])
        safe_addstr(stdscr, top, tools_x + 1, " audit  ", pal["text"])
        safe_addstr(stdscr, top, tools_x + 9, "t", pal["hotkey"])
        safe_addstr(stdscr, top, tools_x + 10, f" {theme_name}"[:max(1, w - tools_x - 11)], pal["dim"])
        if hitboxes is not None:
            hitboxes.append((top, top, 1, max(1, tools_x - 2), ("search_focus", None)))
            hitboxes.append((top, top, tools_x, tools_x + 7, ("open_audit", None)))
            hitboxes.append((top, top, tools_x + 9, max(tools_x + 9, w - 2), ("open_themes", None)))
        return 1

    bar_h = 3
    s_border = pal["ok"] if search_mode else (pal["border_act"] if search_query else pal["border"])
    draw_box_frame(stdscr, top, 0, bar_h, left_w, border_attr=s_border, style=style)
    draw_notches(
        stdscr, top, 2, left_w - 2,
        [("s search", {0}, pal["ok"] if search_mode else pal["title"], ("search_focus", None))],
        False, s_border, pal, style, hitboxes=hitboxes,
    )
    if search_mode or search_query:
        draw_notches(
            stdscr, top, 14, left_w - 2,
            [("Esc clear", {0, 1, 2}, pal["dim"], ("search_clear", None))],
            False, s_border, pal, style, align="right", hitboxes=hitboxes,
        )

    s_inner = max(8, left_w - 4)
    if search_mode:
        safe_addstr(stdscr, top + 1, 2, f" ⌕ {search_query}_ ".ljust(s_inner)[:s_inner], pal["search_act"])
    elif search_query:
        safe_addstr(stdscr, top + 1, 2, f" ⌕ {search_query}"[:s_inner], pal["ok"])
    else:
        safe_addstr(stdscr, top + 1, 2, " ⌕ press 's' to search applications…"[:s_inner], pal["dim"])
    if hitboxes is not None:
        hitboxes.append((top + 1, top + 1, 1, max(1, left_w - 2), ("search_focus", None)))

    if not show_info:
        draw_notches(
            stdscr, top + bar_h - 1, 2, left_w - 2,
            [("d audit", {0}, pal["text"], ("open_audit", None)), (f"t {theme_name}", {0}, pal["dim"], ("open_themes", None))],
            True, s_border, pal, style, align="right", hitboxes=hitboxes,
        )
        return bar_h

    right_x = left_w
    right_w = w - right_x
    t_border = pal["border"]
    draw_box_frame(stdscr, top, right_x, bar_h, right_w, border_attr=t_border, style=style)
    draw_notches(
        stdscr, top, right_x + 2, right_x + right_w - 2,
        [("tools", None, pal["dim"])],
        False, t_border, pal, style,
    )

    rx = right_x + 2
    safe_addstr(stdscr, top + 1, rx, "d", pal["hotkey"])
    safe_addstr(stdscr, top + 1, rx + 1, " Audit", pal["text"])
    sep_x = rx + 8
    if hitboxes is not None:
        hitboxes.append((top + 1, top + 1, rx, min(right_x + right_w - 2, sep_x - 1), ("open_audit", None)))
    if sep_x + 5 < right_x + right_w - 1:
        safe_addstr(stdscr, top + 1, sep_x, f" {style['box'][5]} ", pal["border"])
        tx = sep_x + 3
        safe_addstr(stdscr, top + 1, tx, "t", pal["hotkey"])
        rem = max(1, (right_x + right_w - 2) - (tx + 1))
        safe_addstr(stdscr, top + 1, tx + 1, f" {theme_name}"[:rem], pal["title"])
        if hitboxes is not None:
            hitboxes.append((top + 1, top + 1, tx, right_x + right_w - 2, ("open_themes", None)))

    return bar_h


def main_tui(stdscr):
    try:
        curses.curs_set(0)
    except curses.error:
        pass
    stdscr.keypad(True)

    user_cfg = load_user_config()
    themes = load_all_themes()
    theme_name = user_cfg["theme"] if user_cfg["theme"] in themes else "btop-crimson"
    pal, style = apply_theme(themes[theme_name], user_cfg)
    embed_runner = user_cfg.get("embed_runner", True)
    mouse_enabled = user_cfg.get("mouse", True)
    set_mouse_enabled(mouse_enabled)

    view_map = {"apps": 0, "explicit": 1, "all": 2}
    view_mode = view_map.get(user_cfg.get("default_view", "apps"), 0)
    sort_idx = SORT_MODES.index(user_cfg["default_sort"]) if user_cfg.get("default_sort") in SORT_MODES else 0

    raw_items, inv_warnings = load_inventory(view_mode=view_mode)
    telemetry = collect_telemetry(raw_items)
    pending_count, pending_msg, pending_is_err = get_pending_count()
    info_cache = {}

    tab_idx = 0
    search_query = ""
    search_mode = False
    manual_selected = set()
    range_anchor = None
    cursor = 0
    scroll = 0
    status_msg = ""

    def clear_selection():
        nonlocal range_anchor
        manual_selected.clear()
        range_anchor = None

    def refresh_all():
        nonlocal raw_items, inv_warnings, telemetry, pending_count, pending_msg, pending_is_err
        raw_items, inv_warnings = load_inventory(view_mode=view_mode)
        telemetry = collect_telemetry(raw_items)
        pending_count, pending_msg, pending_is_err = get_pending_count()
        info_cache.clear()

    def render_main(cur_pal=None, cur_style=None, cur_tname=None):
        nonlocal cursor, scroll, range_anchor
        p = cur_pal or pal
        st = cur_style or style
        tn = cur_tname or theme_name

        items = sort_items(raw_items, SORT_MODES[sort_idx])
        active_tab = TABS[tab_idx]
        q = search_query.lower().strip()
        filtered = [
            it for it in items
            if (active_tab == "All" or it["tab"] == active_tab)
            and (not q or q in it["name"].lower() or q in it["id"].lower() or q in it["source_label"].lower())
        ]

        if filtered:
            cursor = max(0, min(cursor, len(filtered) - 1))
        else:
            cursor = 0
            scroll = 0
            range_anchor = None

        cur_selected = active_selection(filtered, cursor, manual_selected, range_anchor)

        stdscr.bkgd(" ", p["bg"])
        stdscr.erase()
        h, w = stdscr.getmaxyx()

        hitboxes = []
        if h < 13 or w < 50:
            safe_addstr(stdscr, 0, 0, "Terminal too small (need >= 50x13).", p["title"])
            safe_addstr(stdscr, 1, 0, "Resize window or press 'q' to quit.", p["dim"])
            return filtered, cur_selected, 1, True, hitboxes

        show_info = w >= 84
        left_w = int(w * 0.59) if show_info else w
        right_x = left_w
        right_w = w - right_x

        show_dash = st["show_dashboard"] and (h >= 24 and w >= 66)
        if show_dash:
            mid_top = draw_dashboard(
                stdscr, w, view_mode, telemetry, pending_count, pending_msg, pending_is_err,
                inv_warnings, cur_selected, items, p, st, hitboxes=hitboxes,
            )
        else:
            now_str = datetime.datetime.now().strftime("%H:%M:%S")
            hdr = f" pkgclean {VERSION} │ {VIEW_MODES[view_mode]} │ {len(filtered)}/{len(items)} │ {now_str}"
            safe_addstr(stdscr, 0, 0, hdr.ljust(w), p["tab_act"])
            hitboxes.append((0, 0, 0, max(0, w - 1), ("cycle_view", None)))
            mid_top = 1
            if pending_msg or pending_count > 0:
                p_txt = f" ▲ {pending_msg}" if pending_msg else f" ▲ {pending_count} pending hook review(s) [r]"
                safe_addstr(stdscr, mid_top, 0, p_txt[:w - 1], p["err"] if pending_is_err else p["warn"])
                hitboxes.append((mid_top, mid_top, 0, max(0, w - 1), ("open_review", None)))
                mid_top += 1
            if inv_warnings:
                safe_addstr(stdscr, mid_top, 0, f" ▲ {inv_warnings[0]}"[:w - 1], p["err"])
                mid_top += 1

        compact_search = (h < 18)
        mid_h = draw_search_and_tools_row(
            stdscr, mid_top, w, left_w, show_info, search_mode, search_query, tn, p, st, compact=compact_search, hitboxes=hitboxes,
        )
        panel_top = mid_top + mid_h

        status_reserve = 1 if status_msg else 0
        panel_h = max(6, h - panel_top - status_reserve)

        list_border = p["border_sel"] if range_anchor is not None else p["border_act"]
        draw_box_frame(stdscr, panel_top, 0, panel_h, left_w, border_attr=list_border, style=st)

        tab_labels = TABS if left_w >= 62 else TABS_COMPACT
        tab_segs = [(tlbl, None, p["tab_act"] if i == tab_idx else p["dim"], ("tab", i)) for i, tlbl in enumerate(tab_labels)]
        cx_tabs = draw_notches(stdscr, panel_top, 2, left_w - 2, tab_segs, False, list_border, p, st, hitboxes=hitboxes)
        draw_notches(
            stdscr, panel_top, cx_tabs + 1, left_w - 2,
            [(SORT_LABELS[SORT_MODES[sort_idx]], None, p["text"], ("cycle_sort", None))],
            False, list_border, p, st, align="right", hitboxes=hitboxes,
        )

        col_y = panel_top + 1
        inner_w = max(12, left_w - 3)
        show_meter = inner_w >= 50
        show_ver = inner_w >= 40
        meter_w = 7 if show_meter else 0
        size_w = 6
        ver_w = 12 if show_ver else 0
        fixed_cols = 7 + (ver_w + 1 if show_ver else 0) + size_w + 1 + (meter_w + 1 if show_meter else 0)
        name_w = max(10, inner_w - fixed_cols)

        hx = 2
        safe_addstr(stdscr, col_y, hx, "  Src  ", p["dim"])
        hitboxes.append((col_y, col_y, hx, hx + 6, ("set_sort", 2)))
        hx += 7
        safe_addstr(stdscr, col_y, hx, "Application:".ljust(name_w)[:name_w], p["title"])
        hitboxes.append((col_y, col_y, hx, hx + name_w - 1, ("set_sort", 0)))
        hx += name_w + 1
        if show_ver:
            safe_addstr(stdscr, col_y, hx, "Version:".rjust(ver_w), p["dim"])
            hx += ver_w + 1
        safe_addstr(stdscr, col_y, hx, "Size:".rjust(size_w), p["title"] if SORT_MODES[sort_idx] == "size" else p["dim"])
        hitboxes.append((col_y, col_y, hx, hx + size_w - 1, ("set_sort", 1)))
        hx += size_w + 1
        if show_meter:
            safe_addstr(stdscr, col_y, hx, "Share".rjust(meter_w), p["dim"])

        rows_top = panel_top + 2
        rows_h = max(1, panel_h - 3)
        if cursor < scroll:
            scroll = cursor
        elif cursor >= scroll + rows_h:
            scroll = cursor - rows_h + 1

        max_size = max((it.get("size_bytes", 0) for it in filtered), default=1) or 1

        if len(filtered) > rows_h:
            sb_c = st["scrollbar"]
            thumb_h = max(1, int(rows_h * rows_h / len(filtered)))
            max_sc = max(1, len(filtered) - rows_h)
            thumb_y = int((rows_h - thumb_h) * scroll / max_sc)
            for r_off in range(rows_h):
                ch_bar = sb_c if thumb_y <= r_off < thumb_y + thumb_h else st["box"][5]
                safe_addstr(stdscr, rows_top + r_off, left_w - 1, ch_bar, p["hotkey"] if ch_bar == sb_c else list_border)
            hitboxes.append((rows_top, rows_top + rows_h - 1, left_w - 1, left_w - 1, ("scrollbar", (rows_top, rows_h))))

        if not filtered:
            msg = "No matching applications." if items else "No apps found — press '2' (Explicit) or '3' (All)."
            safe_addstr(stdscr, rows_top + 1, 3, msg[:inner_w], p["dim"])
        else:
            mk_c = st["mark_char"]
            for idx in range(scroll, min(len(filtered), scroll + rows_h)):
                y = rows_top + (idx - scroll)
                it = filtered[idx]
                is_cur = (idx == cursor)
                is_sel = (it["cli_target"] in cur_selected)
                mark = mk_c if is_sel else " "
                b_txt = f"{it['badge']:<4}"
                nm = sanitize_text(it["name"])
                if len(nm) > name_w:
                    nm = nm[:max(1, name_w - 1)] + "…"
                ver = sanitize_text(it["version"])
                if len(ver) > ver_w and ver_w > 1:
                    ver = ver[:ver_w - 1] + "…"
                sz_bytes = it.get("size_bytes", 0)
                sz_txt = fmt_bytes(sz_bytes, compact=True)
                ratio = (sz_bytes / max_size) if sz_bytes > 0 else 0.0

                if is_cur:
                    r_attr = p["row_cur_sel"] if range_anchor is not None else p["row_cur"]
                    safe_addstr(stdscr, y, 1, " " * (left_w - 2), r_attr)
                    rx = 2
                    safe_addstr(stdscr, y, rx, f"{mark} {b_txt} ", r_attr)
                    rx += 7
                    safe_addstr(stdscr, y, rx, nm.ljust(name_w)[:name_w], r_attr)
                    rx += name_w + 1
                    if show_ver:
                        safe_addstr(stdscr, y, rx, ver.rjust(ver_w), r_attr)
                        rx += ver_w + 1
                    safe_addstr(stdscr, y, rx, sz_txt.rjust(size_w), r_attr)
                    rx += size_w + 1
                    if show_meter:
                        draw_meter(stdscr, y, rx, meter_w, ratio, p, st, bg_override=r_attr)
                else:
                    rx = 2
                    safe_addstr(stdscr, y, rx, mark, p["row_marked"] if is_sel else p["dim"])
                    rx += 2
                    safe_addstr(stdscr, y, rx, b_txt, badge_attr(it["badge"], p))
                    rx += 5
                    safe_addstr(stdscr, y, rx, nm.ljust(name_w)[:name_w], p["row_marked"] if is_sel else p["text"])
                    rx += name_w + 1
                    if show_ver:
                        safe_addstr(stdscr, y, rx, ver.rjust(ver_w), p["dim"])
                        rx += ver_w + 1
                    sz_attr = p["meter_high"] if ratio >= 0.75 else (p["meter_mid"] if ratio >= 0.35 else p["text"])
                    safe_addstr(stdscr, y, rx, sz_txt.rjust(size_w), sz_attr if sz_bytes else p["dim"])
                    rx += size_w + 1
                    if show_meter:
                        draw_meter(stdscr, y, rx, meter_w, ratio, p, st)
                hitboxes.append((y, y, 1, max(1, left_w - 2), ("row", idx)))
                hitboxes.append((y, y, 1, 3, ("mark_row", idx)))

        left_bot_segs = [
            ("↑↓ select", {0, 1}, p["text"]),
            ("Ctrl+↑↓/v range", {8}, p["text"], ("toggle_range", None)),
            ("x mark", {0}, p["text"], ("toggle_mark", None)),
            ("o sort", {0}, p["text"], ("cycle_sort", None)),
            ("Tab src", {0, 1, 2}, p["text"], ("next_tab", None)),
        ]
        if not show_info:
            left_bot_segs.extend([
                ("Enter rm", {0, 1, 2, 3, 4}, p["text"], ("trigger_enter", None)),
                ("Space act", {0, 1, 2, 3, 4}, p["text"], ("open_actions", None)),
                ("r rev", {0}, p["text"], ("open_review", None)),
                ("q quit", {0}, p["text"], ("quit", None)),
            ])
        pos_seg = [(f"{cursor + 1}/{len(filtered)}" if filtered else "0/0", None, p["title"])]
        draw_notches(stdscr, panel_top + panel_h - 1, 2, left_w - 14, left_bot_segs, True, list_border, p, st, hitboxes=hitboxes)
        draw_notches(stdscr, panel_top + panel_h - 1, 2, left_w - 2, pos_seg, True, list_border, p, st, align="right")

        if show_info:
            draw_box_frame(stdscr, panel_top, right_x, panel_h, right_w, border_attr=p["border"], style=st)
            draw_notches(stdscr, panel_top, right_x + 2, right_x + right_w - 2, [("info", {0}, p["title"])], False, p["border"], p, st)
            info_w = max(14, right_w - 4)
            hz = st["box"][4]
            if filtered:
                cur_item = filtered[cursor]
                draw_notches(
                    stdscr, panel_top, right_x + 10, right_x + right_w - 2,
                    [(cur_item["cli_target"], None, badge_attr(cur_item["badge"], p))],
                    False, p["border"], p, st, align="right",
                )
                meta, deps_info = fetch_info(cur_item, info_cache)
                iy = panel_top + 1
                max_y = panel_top + panel_h - 1

                safe_addstr(stdscr, iy, right_x + 2, sanitize_text(cur_item["name"])[:info_w], p["title"])
                iy += 1
                if iy < max_y:
                    sz_b = cur_item.get("size_bytes", 0)
                    tot_b = max(1, telemetry["items_total_bytes"])
                    share = (sz_b / tot_b) if sz_b else 0.0
                    safe_addstr(stdscr, iy, right_x + 2, f"Footprint {fmt_bytes(sz_b, True)} ({share * 100:.1f}%)"[:info_w], p["dim"])
                    iy += 1
                if iy < max_y:
                    draw_meter(stdscr, iy, right_x + 2, info_w, (cur_item.get("size_bytes", 0) / max_size), p, st)
                    iy += 1
                if iy < max_y:
                    div_lbl = "Details"
                    safe_addstr(stdscr, iy, right_x + 2, hz * 2 + div_lbl + hz * max(0, info_w - len(div_lbl) - 2), p["border"])
                    safe_addstr(stdscr, iy, right_x + 4, div_lbl, p["dim"])
                    iy += 1

                for k, v in meta:
                    if iy >= max_y:
                        break
                    kp = f"{k}: "
                    vw = max(8, info_w - len(kp))
                    wrapped_v = wrap_lines([v], vw)
                    safe_addstr(stdscr, iy, right_x + 2, kp, p["dim"])
                    if wrapped_v:
                        safe_addstr(stdscr, iy, right_x + 2 + len(kp), wrapped_v[0][:vw], p["text"])
                    iy += 1
                    for cont in wrapped_v[1:3]:
                        if iy >= max_y:
                            break
                        safe_addstr(stdscr, iy, right_x + 4, cont[:info_w - 2], p["dim"])
                        iy += 1

                if cur_item["is_pacman"] and iy + 2 < max_y:
                    iy += 1
                    dep_lbl = "Dependencies"
                    safe_addstr(stdscr, iy, right_x + 2, hz * 2 + dep_lbl + hz * max(0, info_w - len(dep_lbl) - 2), p["border"])
                    safe_addstr(stdscr, iy, right_x + 4, dep_lbl, p["dim"])
                    iy += 1
                    if iy < max_y and deps_info["reason"]:
                        rs = deps_info["reason"].replace("Explicitly installed", "Explicit").replace("Installed as a dependency for another package", "Dependency")
                        safe_addstr(stdscr, iy, right_x + 2, "Reason: ", p["dim"])
                        safe_addstr(stdscr, iy, right_x + 10, rs[:info_w - 8], p["text"])
                        iy += 1
                    if iy < max_y:
                        req = deps_info["req"] or "None"
                        req_safe = (req == "None")
                        safe_addstr(stdscr, iy, right_x + 2, "Req By: ", p["dim"])
                        safe_addstr(stdscr, iy, right_x + 10, ("None (no blockers)" if req_safe else req)[:info_w - 8], p["ok"] if req_safe else p["warn"])
                        iy += 1
                    if iy < max_y:
                        opt = deps_info["opt"] or "None"
                        safe_addstr(stdscr, iy, right_x + 2, "Opt For: ", p["dim"])
                        safe_addstr(stdscr, iy, right_x + 11, opt[:info_w - 9], p["dim"] if opt == "None" else p["text"])
                        iy += 1
                    if iy < max_y:
                        direct = deps_info["direct"]
                        d_preview = ", ".join(direct[:6]) + (f" (+{len(direct) - 6})" if len(direct) > 6 else "") if direct else "None"
                        d_prefix = f"Direct ({len(direct)}): "
                        safe_addstr(stdscr, iy, right_x + 2, d_prefix, p["dim"])
                        rem_w = max(6, info_w - len(d_prefix))
                        wrapped_d = wrap_lines([d_preview], rem_w)
                        if wrapped_d:
                            safe_addstr(stdscr, iy, right_x + 2 + len(d_prefix), wrapped_d[0][:rem_w], p["text"])
                        iy += 1
                        for cont in wrapped_d[1:2]:
                            if iy >= max_y:
                                break
                            safe_addstr(stdscr, iy, right_x + 4, cont[:info_w - 2], p["dim"])
                            iy += 1
            else:
                safe_addstr(stdscr, panel_top + 2, right_x + 2, "Select an app to inspect.", p["dim"])

            if right_w >= 54:
                right_bot_segs = [
                    ("Enter remove", {0, 1, 2, 3, 4}, p["text"], ("trigger_enter", None)),
                    ("Space actions", {0, 1, 2, 3, 4}, p["text"], ("open_actions", None)),
                    ("r review", {0}, p["warn"] if pending_count > 0 else p["text"], ("open_review", None)),
                    ("q quit", {0}, p["text"], ("quit", None)),
                ]
            else:
                right_bot_segs = [
                    ("Enter rm", {0, 1, 2, 3, 4}, p["text"], ("trigger_enter", None)),
                    ("Space act", {0, 1, 2, 3, 4}, p["text"], ("open_actions", None)),
                    ("r rev", {0}, p["warn"] if pending_count > 0 else p["text"], ("open_review", None)),
                    ("q quit", {0}, p["text"], ("quit", None)),
                ]
            draw_notches(stdscr, panel_top + panel_h - 1, right_x + 2, right_x + right_w - 2, right_bot_segs, True, p["border"], p, st, align="right", hitboxes=hitboxes)

        if status_msg:
            safe_addstr(stdscr, h - 1, 1, f"● {status_msg}"[:w - 2], p["warn"])
        return filtered, cur_selected, rows_h, False, hitboxes

    def execute_cmds(specs, notices=None):
        if embed_runner:
            return run_embedded_cmds(stdscr, specs, pal, style, notices=notices, bg_drawer=lambda: render_main(), mouse_enabled=mouse_enabled)
        return run_external_cmds_classic(stdscr, specs, notices=notices, mouse_enabled=mouse_enabled)

    last_row_click = (0.0, None)
    try:
      while True:
        filtered, cur_selected, rows_h, too_small, hitboxes = render_main()
        stdscr.refresh()
        if too_small:
            _, ch = read_key(stdscr, poll_ms=-1)
            if ch in (ord("q"), ord("Q")):
                return
            continue

        kind, ch = read_key(stdscr, poll_ms=1000)
        if kind == "TICK":
            continue
        status_msg = ""

        if kind in ("NONE", "RESIZE"):
            continue

        if kind == "MOUSE":
            mx, my, bstate = ch
            if bstate & MOUSE_WHEEL_UP:
                if filtered:
                    cursor = max(0, cursor - 3)
                continue
            if bstate & MOUSE_WHEEL_DOWN:
                if filtered:
                    cursor = min(len(filtered) - 1, cursor + 3)
                continue
            hit = find_hit(hitboxes, mx, my)
            if search_mode:
                if hit and hit[0] == "search_focus":
                    continue
                search_mode = False
            if bstate & MOUSE_RIGHT_MASK:
                if hit and hit[0] in ("row", "mark_row") and filtered:
                    idx_r = hit[1]
                    if filtered[idx_r]["cli_target"] not in cur_selected:
                        clear_selection()
                        cur_selected = set()
                        cursor = idx_r
                    ch = ord(" ")
                    kind = "CHAR"
                else:
                    continue
            elif bstate & MOUSE_LEFT_MASK:
                if not hit:
                    continue
                h_kind, h_val = hit
                if h_kind == "view":
                    ch = ord("1") + h_val
                    kind = "CHAR"
                elif h_kind == "cycle_view":
                    ch = ord("a")
                    kind = "CHAR"
                elif h_kind == "tab":
                    clear_selection()
                    tab_idx = h_val
                    cursor = 0
                    scroll = 0
                    continue
                elif h_kind == "next_tab":
                    ch = 9
                    kind = "CHAR"
                elif h_kind == "cycle_sort":
                    ch = ord("o")
                    kind = "CHAR"
                elif h_kind == "set_sort":
                    sort_idx = h_val
                    cursor = 0
                    scroll = 0
                    status_msg = f"Sorted by: {SORT_MODES[sort_idx]}"
                    continue
                elif h_kind == "search_focus":
                    clear_selection()
                    search_mode = True
                    continue
                elif h_kind == "search_clear":
                    search_mode = False
                    search_query = ""
                    clear_selection()
                    cursor = 0
                    scroll = 0
                    status_msg = "Search cleared."
                    continue
                elif h_kind == "open_audit":
                    ch = ord("d")
                    kind = "CHAR"
                elif h_kind == "open_themes":
                    ch = ord("t")
                    kind = "CHAR"
                elif h_kind == "open_review":
                    ch = ord("r")
                    kind = "CHAR"
                elif h_kind == "open_actions":
                    ch = ord(" ")
                    kind = "CHAR"
                elif h_kind == "trigger_enter":
                    ch = 10
                    kind = "CHAR"
                elif h_kind == "toggle_range":
                    ch = ord("v")
                    kind = "CHAR"
                elif h_kind == "toggle_mark":
                    ch = ord("x")
                    kind = "CHAR"
                elif h_kind == "quit":
                    return
                elif h_kind == "scrollbar":
                    r_top, r_h = h_val
                    if filtered and r_h > 1:
                        frac = max(0.0, min(1.0, (my - r_top) / max(1, r_h - 1)))
                        cursor = int(round(frac * (len(filtered) - 1)))
                    continue
                elif h_kind == "mark_row":
                    if filtered and 0 <= h_val < len(filtered):
                        cursor = h_val
                        if range_anchor is not None:
                            manual_selected = cur_selected
                            range_anchor = None
                        key = filtered[cursor]["cli_target"]
                        if key in manual_selected:
                            manual_selected.remove(key)
                        else:
                            manual_selected.add(key)
                    continue
                elif h_kind == "row":
                    if filtered and 0 <= h_val < len(filtered):
                        now = time.monotonic()
                        if h_val == cursor and last_row_click[1] == h_val and (now - last_row_click[0]) < 0.40:
                            last_row_click = (0.0, None)
                            if filtered[h_val]["cli_target"] not in cur_selected:
                                clear_selection()
                                cur_selected = set()
                            ch = ord(" ")
                            kind = "CHAR"
                        else:
                            cursor = h_val
                            last_row_click = (now, h_val)
                            continue
                    else:
                        continue
                else:
                    continue
            else:
                continue

        if search_mode:
            if ch in (10, 13, curses.KEY_ENTER):
                search_mode = False
                cursor = 0
                scroll = 0
            elif kind == "ESC":
                search_mode = False
                search_query = ""
                clear_selection()
                cursor = 0
                scroll = 0
            elif ch in (curses.KEY_BACKSPACE, 127, 8):
                search_query = search_query[:-1]
                clear_selection()
                cursor = 0
                scroll = 0
            elif 32 <= ch <= 126:
                search_query += chr(ch)
                clear_selection()
                cursor = 0
                scroll = 0
            continue

        if kind == "CTRL_UP":
            if filtered:
                if range_anchor is None:
                    range_anchor = cursor
                if cursor > 0:
                    cursor -= 1
                cnt = len(active_selection(filtered, cursor, manual_selected, range_anchor))
                status_msg = f"Selection Mode ON ({cnt} marked) — Esc to exit"
            continue

        if kind == "CTRL_DOWN":
            if filtered:
                if range_anchor is None:
                    range_anchor = cursor
                if cursor < len(filtered) - 1:
                    cursor += 1
                cnt = len(active_selection(filtered, cursor, manual_selected, range_anchor))
                status_msg = f"Selection Mode ON ({cnt} marked) — Esc to exit"
            continue

        if kind == "ESC":
            if range_anchor is not None:
                manual_selected = cur_selected
                range_anchor = None
                status_msg = f"Selection Mode OFF ({len(manual_selected)} kept; Esc again to clear)"
            elif manual_selected:
                clear_selection()
                status_msg = "Cleared selections."
            elif search_query:
                search_query = ""
                clear_selection()
                status_msg = "Search cleared."
            continue

        if ch in (curses.KEY_UP, ord("k")):
            if filtered and cursor > 0:
                cursor -= 1
        elif ch in (curses.KEY_DOWN, ord("j")):
            if filtered and cursor < len(filtered) - 1:
                cursor += 1
        elif ch == curses.KEY_PPAGE:
            cursor = max(0, cursor - rows_h)
        elif ch == curses.KEY_NPAGE:
            cursor = min(max(0, len(filtered) - 1), cursor + rows_h)
        elif ch == ord("v"):
            if filtered:
                if range_anchor is None:
                    range_anchor = cursor
                    status_msg = "Selection Mode ON (↑↓ extend range, Esc exit)"
                else:
                    manual_selected = cur_selected
                    range_anchor = None
                    status_msg = f"Selection Mode OFF ({len(manual_selected)} kept)"
        elif ch == ord("x"):
            if filtered:
                if range_anchor is not None:
                    manual_selected = cur_selected
                    range_anchor = None
                key = filtered[cursor]["cli_target"]
                if key in manual_selected:
                    manual_selected.remove(key)
                else:
                    manual_selected.add(key)
        elif ch == ord("o"):
            sort_idx = (sort_idx + 1) % len(SORT_MODES)
            cursor = 0
            scroll = 0
            status_msg = f"Sorted by: {SORT_MODES[sort_idx]}"
        elif ch in (9, curses.KEY_BTAB):
            clear_selection()
            tab_idx = (tab_idx + (1 if ch == 9 else -1)) % len(TABS)
            cursor = 0
            scroll = 0
        elif ch in (ord("s"), ord("S"), ord("/"), ord("f")):
            clear_selection()
            search_mode = True
        elif ch in (ord("a"), ord("1"), ord("2"), ord("3")):
            new_mode = (view_mode + 1) % len(VIEW_MODES) if ch == ord("a") else (ch - ord("1"))
            if new_mode != view_mode:
                clear_selection()
                view_mode = new_mode
                raw_items, inv_warnings = load_inventory(view_mode=view_mode)
                telemetry = collect_telemetry(raw_items)
                info_cache.clear()
                cursor = 0
                scroll = 0
                status_msg = f"View: {VIEW_MODES[view_mode]}"
        elif ch == ord("t"):
            theme_name, themes, status_msg = theme_manager_modal(
                stdscr, themes, theme_name, user_cfg,
                bg_drawer=lambda p, st, tn: render_main(p, st, tn),
            )
            user_cfg = load_user_config()
            embed_runner = user_cfg.get("embed_runner", True)
            mouse_enabled = user_cfg.get("mouse", True)
            set_mouse_enabled(mouse_enabled)
            pal, style = apply_theme(themes[theme_name], user_cfg)
        elif ch == ord("d"):
            audit_modal(stdscr, pal, style, execute_cmds, bg_drawer=lambda: render_main())
            refresh_all()
            status_msg = "Returned from System Bloat Audit."
        elif ch == ord("r"):
            specs, notices = build_commands("review", [])
            rc, failed, total = execute_cmds(specs, notices)
            refresh_all()
            status_msg = f"Review finished (exit {rc})."
        elif ch in (ord("q"), ord("Q")):
            return
        elif ch in (10, 13, curses.KEY_ENTER):
            if not filtered:
                continue
            targets = [it for it in filtered if it["cli_target"] in cur_selected] if cur_selected else [filtered[cursor]]
            lead = [f"Uninstall {len(targets)} application(s) sequentially and move approved leftovers to Trash:"]
            body = format_confirm_targets(targets, lead)
            if confirm_modal(stdscr, "Confirm Uninstall", body, pal, style, danger=False):
                specs, notices = build_commands("rm_trash", targets)
                rc, failed, total = execute_cmds(specs, notices)
                clear_selection()
                refresh_all()
                status_msg = (
                    f"Uninstall completed ({total}/{total} OK)."
                    if failed == 0
                    else f"Uninstall finished with {failed}/{total} failure(s) (exit {rc})."
                )
            else:
                status_msg = "Uninstall cancelled."
        elif ch == ord(" "):
            targets = (
                [it for it in filtered if it["cli_target"] in cur_selected]
                if cur_selected
                else ([filtered[cursor]] if filtered else [])
            )
            actions = build_action_choices(targets, pending_count, pending_msg)
            if not actions:
                status_msg = "No applications selected."
                continue
            if not targets:
                title = "Global Actions"
            elif len(targets) == 1:
                title = f"Actions: {targets[0]['name']}"
            else:
                title = f"Actions ({len(targets)} selected)"

            action = action_menu_modal(stdscr, actions, title, pal, style)
            if not action:
                continue
            if action == "audit":
                audit_modal(stdscr, pal, style, execute_cmds, bg_drawer=lambda: render_main())
                refresh_all()
                status_msg = "Returned from System Bloat Audit."
                continue
            if action == "themes":
                theme_name, themes, status_msg = theme_manager_modal(
                    stdscr, themes, theme_name, user_cfg,
                    bg_drawer=lambda p, st, tn: render_main(p, st, tn),
                )
                user_cfg = load_user_config()
                embed_runner = user_cfg.get("embed_runner", True)
                mouse_enabled = user_cfg.get("mouse", True)
                set_mouse_enabled(mouse_enabled)
                pal, style = apply_theme(themes[theme_name], user_cfg)
                continue
            if action == "deps" and not any(t["is_pacman"] for t in targets):
                status_msg = "Inspect Dependencies applies to Pacman/Foreign packages only."
                continue
            if action == "rm_trash":
                body = format_confirm_targets(
                    targets,
                    [f"Uninstall {len(targets)} application(s) and move approved leftovers to Trash:"],
                )
                if not confirm_modal(stdscr, "Confirm Uninstall", body, pal, style, danger=False):
                    status_msg = "Cancelled."
                    continue
            elif action == "rm_hard":
                body = format_confirm_targets(
                    targets,
                    [
                        f"Uninstall {len(targets)} application(s) with --rm (PERMANENT DELETE):",
                        "WARNING: Approved leftovers will bypass Trash and be permanently deleted.",
                    ],
                )
                if not confirm_modal(stdscr, "DANGER: Permanent Deletion", body, pal, style, danger=True):
                    status_msg = "Permanent deletion cancelled."
                    continue

            specs, notices = build_commands(action, targets)
            if not specs:
                status_msg = "Nothing to run for selected target(s)."
                continue
            rc, failed, total = execute_cmds(specs, notices)
            if action in ("rm_trash", "rm_hard"):
                clear_selection()
            refresh_all()
            status_msg = (
                f"Action completed ({total}/{total} OK)."
                if failed == 0
                else f"Action finished with {failed}/{total} failure(s) (exit {rc})."
            )
    finally:
        set_mouse_enabled(False)


def main():
    os.environ.setdefault("ESCDELAY", "25")
    try:
        curses.wrapper(main_tui)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
