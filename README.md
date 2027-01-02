# vryx

A minimalist full-screen text editor for Linux, inspired by **MS-DOS EDIT.COM**.
Pure Python standard library only — no curses, no external dependencies.

[Русская версия / Russian version](README.ru.md)

## Installation

From [PyPI](https://pypi.org/project/vryx/):

```sh
pipx install vryx
# or
python3 -m pip install --user vryx
```

From this checkout:

```sh
./vryx [file]
```

`./vryx` finds a system `python3`, falling back to the local Debian Python 3.13
in `~/.local/opt/vryx-py`. You can also run the module directly:

```sh
python3 vryx.py file.txt
./vryx --version
./vryx --help
```

## Keyboard

| Shortcut                       | Action                                       |
|--------------------------------|----------------------------------------------|
| `Shift + Arrows`               | Extend selection                             |
| `Ctrl + A`                     | Select all text                              |
| `Ctrl + Insert`                | Copy selection to the clipboard              |
| `Shift + Insert`               | Paste from the clipboard                     |
| `Shift + Delete`               | Cut selection to the clipboard               |
| `Delete` / `Backspace`         | Delete character or selection                |
| `Ctrl + Z`                     | Undo                                         |
| `Ctrl + Home` / `Ctrl + End`   | Beginning / end of file                      |
| `Ctrl + ←` / `Ctrl + →`        | Move by word (`Ctrl+Shift+Arrows` selects)   |
| `Alt + F/E/S/O/H`, `F10`       | `File / Edit / Search / Options / Help`      |
| `F1`                           | Help, `F2` — save, `F3` — find next          |
| `Esc`                          | Close menu, dialog or help                   |
| `F5`                           | Reload file from disk (`File → Reload`)      |
| `Ctrl + Q`                     | Exit (asks to save changes)                  |

If your terminal drops modifiers for `Ins`/`Del`, fallback shortcuts work:
`Alt+C` (copy), `Alt+V` (paste), `Alt+X` (cut), as well as
`Ctrl+C` / `Ctrl+V` / `Ctrl+X`.

Hotkeys and menu mnemonics are keyboard-layout independent: with the Russian
layout active, `Alt+А/У/Ы/Щ/Р` open the same menus as `Alt+F/E/S/O/H` with the
English layout, while typed text stays in Cyrillic.

Inside dialogs: `Tab` / `Shift+Tab` and arrows move focus across fields, the
`Match case` checkbox and buttons; `Space` or `Alt+C` toggles `Match case`;
`←` / `→` / `Home` / `End` move the caret inside a field (with `Shift` — select,
with `Ctrl` — by word); `Ctrl+Ins` copies the selection, `Shift+Ins` pastes,
`Shift+Del` / `Ctrl+X` cut, `Ctrl+A` selects all, `Enter` confirms, `Esc` cancels.

In the `Replace` dialog: `Enter` in `Find:` or `Replace with:` replaces **one**
occurrence and highlights the next one without closing the window — press `Enter`
again for the next match. The `All` button (or its `A` mnemonic when a button is
focused) replaces all remaining occurrences and closes the window; `Esc` finishes
step-by-step replacement.

### Windows Terminal / WSL

By default Windows Terminal intercepts `Ctrl+Insert` as terminal copy and
`Shift+Insert` as terminal paste, so they never reach `vryx`. Unbind them in
`settings.json`:

```json
{ "command": "unbound", "keys": "ctrl+insert" },
{ "command": "unbound", "keys": "shift+insert" }
```

After that `Ctrl+Ins` / `Shift+Ins` use vryx's internal clipboard, while
`Ctrl+Shift+C` / `Ctrl+Shift+V` still exchange text with the Windows clipboard.
Use `./vryx --keys` to inspect the raw key sequences your terminal sends.

The editor enables `modifyOtherKeys` and bracketed paste, so classic shortcuts
arrive correctly in xterm, Windows Terminal, Konsole, kitty and VS Code Terminal.

## Features

- Steady inverse-video block cursor (visible without blinking, independent of
  terminal cursor settings) and highlighted selection.
- 16-color VGA palette, gray menus and dialogs with double borders and shadows,
  blue editing area.
- A vertical scrollbar on the right appears only when the text does not fit on
  screen; the thumb shows your position in the file.
- `File / Edit / Search / Options / Help` menus with underlined mnemonics
  (`Alt+F`, `Alt+E`, `Alt+S`, `Alt+O`, `Alt+H`); underlined letters also work
  directly in an open menu. Find, replace, go to line, colors and tab width.
- Comments (`# ...`) are dimmed in dark gray; `#` inside quoted strings is
  treated as ordinary text. Rendering only — the text and cursor are untouched.
- `F5` / `File → Reload` re-reads the file from disk without leaving the editor
  (handy when Docker Compose or another tool changes it externally); unsaved
  changes are protected by a confirmation prompt.
- Internal clipboard and a custom undo stack.
- Reads UTF-8, falling back to `CP866` (DOS Cyrillic) / `CP1251` and lossless
  single-byte encodings for undefined bytes, preserving the original encoding
  and line endings.
- Binary files and archives are detected by content (NUL bytes, control-byte
  density, magic signatures such as gzip/zip/deb/rpm/PDF/ELF) on open/reload/save
  with a confirmation prompt; declining returns cleanly to the shell/MC. Control
  characters (including `ESC` and `NUL`) never reach the terminal, wide and
  zero-width Unicode characters are replaced with `·` to keep every cell aligned,
  and tabs are expanded to spaces for display.
- Files larger than 10 MiB ask before loading; encoding detection inspects only
  a bounded prefix (fast even on compressed logs), and `Ctrl+C` during loading
  exits cleanly without a traceback.

## Midnight Commander integration

Midnight Commander can open external files with `F4`. vryx can register itself
as MC's editor with two idempotent commands:

```sh
vryx --setupmc-on    # set vryx as the external editor for MC
vryx --setupmc-off   # restore MC's built-in editor (mcedit)
```

**What `--setupmc-on` changes:**
- In the MC config (`~/.config/mc/ini`, or `~/.mc/ini` on older setups) it sets
  `use_internal_edit=0` in `[Midnight-Commander]`, leaving every other setting
  and section untouched.
- In your shell profile (`~/.bashrc`, or `~/.profile` if there is no `.bashrc`)
  it appends `export EDITOR="vryx"`. If an `EDITOR` was already set, the
  previous value is saved in a `# vryx: previous EDITOR=...` comment so it can
  be restored.

**After that:** restart the shell or run `source ~/.bashrc`, start `mc`, press
`F4` on a file — it opens in vryx.

**Roll back:** `vryx --setupmc-off` restores `use_internal_edit=1` and removes
the vryx `EDITOR` line (restoring the previous `EDITOR` when one was saved).

If Midnight Commander is not installed, the command prints a message and exits
cleanly (code 0). If vryx is not on `PATH`, it warns but continues.

## Testing

```sh
./vryx --selftest  # key parser, document, menus, dialogs, encodings
./vryx --smoke     # real PTY runs: keys, clipboard, resize, selection, Replace
./vryx --keys      # inspect raw key sequences from your terminal
```

## License

MIT — see [LICENSE](LICENSE).
