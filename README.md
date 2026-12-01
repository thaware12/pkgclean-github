# pkgclean (0.6.2)

Trash-first clean-uninstall CLI, Pacman hooks, and btop-style TUI for Arch / CachyOS.

## Prerequisites
- An Arch-based Linux distribution (`pacman`)
- `git` (to clone this repository)
- Working `sudo` access (run `install.sh` as your normal user, not as `root`)

`install.sh` automatically checks for and installs `python`, `pacman-contrib`, `trash-cli`, and `hicolor-icon-theme` if missing.

## Install
~~~bash
git clone https://github.com/thaware12/pkgclean-github.git
cd pkgclean-github
bash install.sh
~~~

## Custom App Logo
Drop a `pkgclean.png` (256x256 or 512x512) or replace `pkgclean.svg` inside `assets/`, then run `bash install.sh`.
