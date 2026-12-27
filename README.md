# HawkTui

**Cross-distro GNOME Shell extension manager** with both a crisp interactive terminal UI (TUI) and a fully scriptable **headless CLI**.

Built on pure Python 3 standard library (**zero external dependencies**), so it runs cleanly on Fedora, Ubuntu, Debian, Arch, openSUSE, NixOS, Alpine, Void, and immutable distros (Silverblue, Bazzite, Bluefin, SteamOS) — even without `pip` or root access.

## Features

- **Any-Distro Backend Cascade** (auto-selected, or forced with `--backend`):
  1. `cli` — official `gnome-extensions` CLI + `metadata.json` enrichment
  2. `gdbus` — direct `org.gnome.Shell.Extensions` D-Bus interface
  3. `gsettings` — works over SSH / TTY / headless sessions before GNOME starts
  4. `fs` — pure filesystem scanner & safe user-extension remover
- **Interactive TUI** (`hawktui` in a terminal, or `hawktui tui`):
  - **Installed**: filterable split-pane list, detail inspector, status indicators, toggle, update, uninstall modal, prefs launcher, master toggle, profile export
  - **Discover**: async search on `extensions.gnome.org`, sorting, install & force-install
  - **Updates**: batch update check & one-key upgrade
  - **Doctor**: distro, session, D-Bus, backend, directory, and tool diagnostics
- **Headless CLI** (for scripts, CI, SSH, Ansible, cron, dotfiles):
  - `--headless`, `--json`, `--plain` (TSV), `--no-color` (respects `NO_COLOR`), `-q/--quiet`, `-y/--yes`
  - Auto-falls back to headless `list` when stdin/stdout is not a TTY
  - Predictable exit codes (`0` OK, `1` error, `2` usage, `3` not found, `4` incompatible, `5` network, `6` permission, `7` unsupported)
- **extensions.gnome.org Integration**:
  - Search, inspect, batch update checking (`POST /update-info/`), and atomic ZIP installation with zip-slip protection and schema compilation (`glib-compile-schemas`)
  - Also supports numeric PK IDs, store URLs, and local `.zip` archives
- **Declarative Profiles**:
  - `hawktui export` / `hawktui import` with `--dry-run`, `--install-missing`, `--prune`, and optional `--include-settings` (`dconf`)
- **Shell Completions**: `bash`, `zsh`, and `fish`

## Quick Install

### Portable Single-File Executable (recommended, any distro)

```sh
./install.sh
```

Builds a self-contained zipapp at `dist/hawktui` and installs it to `~/.local/bin/hawktui` (override with `HAWKTUI_PREFIX`).

### Build Only

```sh
make build
./dist/hawktui --version
```

### Run Directly From Source

```sh
PYTHONPATH=src python3 -m hawktui doctor
```

## Usage

### Interactive TUI

```sh
hawktui            # opens TUI in an interactive terminal
hawktui tui        # explicit TUI launch
```

Keybindings: `1-4`/`Tab` switch tabs, `j/k` move, `Space`/`Enter` toggle/install/update, `/` filter or search, `f` cycle filter mode, `s` sort, `c` check updates, `u`/`U` update one/all, `d` uninstall, `p` preferences, `m` master switch, `e` export profile, `?` help, `q` quit.

### Headless CLI Examples

```sh
# List installed extensions (human table, plain TSV, or JSON)
hawktui list
hawktui list --enabled --plain
hawktui --headless list --json

# Enable / disable / toggle / master kill-switch
hawktui enable dash-to-dock@micxgx.gmail.com
hawktui disable --all
hawktui toggle blur-my-shell@aunetx
hawktui master off
hawktui master status --json

# Search & install from extensions.gnome.org (or local zip)
hawktui search "dash to dock" --limit 5 --json
hawktui install dash-to-dock@micxgx.gmail.com --enable
hawktui install 307 --shell-version 47
hawktui install ./my-extension.shell-extension.zip --force

# Check & apply updates headlessly
hawktui update --check --json
hawktui update --yes

# Inspect errors & environment diagnostics
hawktui errors --json
hawktui doctor --json

# Backup / sync across distros
hawktui export ~/.config/hawktui/profile.json --include-settings
hawktui import ~/.config/hawktui/profile.json --dry-run
hawktui import ~/.config/hawktui/profile.json --install-missing --prune --yes

# Shell completions
hawktui completion bash >> ~/.bashrc
hawktui completion zsh > "${fpath[1]}/_hawktui"
hawktui completion fish > ~/.config/fish/completions/hawktui.fish
```

## Environment Variables

| Variable | Purpose |
| --- | --- |
| `HAWKTUI_BACKEND` | Default backend (`auto`, `cli`, `gdbus`, `gsettings`, `fs`) |
| `HAWKTUI_SHELL_VERSION` | Override detected GNOME Shell version (useful in headless/CI) |
| `HAWKTUI_EGO_URL` | Custom `extensions.gnome.org` mirror or mock server |
| `XDG_DATA_HOME` / `XDG_DATA_DIRS` | Standard XDG extension directories (NixOS/custom prefixes) |
| `NO_COLOR` | Disable ANSI colors |
