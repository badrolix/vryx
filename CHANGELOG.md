# Changelog

## 0.3 (2027-01-02)

- About dialog: `Coding: Bender Pickle, Engineer` (credits stay column-aligned).
- Midnight Commander integration: `vryx --setupmc-on` / `vryx --setupmc-off`
  (idempotent). Sets `use_internal_edit=0` in `~/.config/mc/ini` (or `~/.mc/ini`)
  and exports `EDITOR="vryx"` in `~/.bashrc`/`~/.profile`, saving a previous
  EDITOR for clean rollback; `--setupmc-off` restores MC's built-in editor and
  the previous EDITOR. No-op messages and exit 0 when MC is not installed or
  vryx is not configured.

## 0.2.5 (2027-01-01)

- New cursor rendering to improve visibility: instead of a thin blinking
  terminal caret, the text cursor is now a steady inverse-video block drawn
  directly in the screen buffer (in the spirit of DOS EDIT.COM, independent of
  terminal settings), with DECSCUSR steady block / blinking off
  (`\x1b[?12l\x1b[2 q`) and the previous cursor cell restored on every move.
  The base SGR is set explicitly before reverse video so the block stays
  high-contrast over normal text, dimmed comments and selections.
  Dialog input fields keep their normal caret.

## 0.2.4 (2027-01-01)

- Updated the About dialog credits: `Badrudin Magomedov` in the copyright and
  `Chief Tester: Terminus Dipp, PhD`, with all credit columns aligned.

## 0.2.3 (2027-01-01)

- Fixed terminal alignment artifacts (broken verticals, duplicated buttons,
  horizontal character shifts across the whole window) when opening binaries
  such as Go executables: file loading on launch is now deferred until after
  the large-file / binary confirmation, so rejected binaries never reach the
  screen buffer.
- `Screen.put` now guarantees every rendered character occupies exactly one
  terminal cell: C1 controls, combining/zero-width format characters and
  East Asian wide/fullwidth characters are replaced with the dim `·`
  placeholder, preventing horizontal drift even when a binary is opened anyway.

## 0.2.2 (2027-01-01)

- Content-based detection of archives and binary formats via magic signatures
  (gzip, zip, ar/deb, rpm, xz, bzip2, zstd, 7z, PNG, JPEG, GIF, PDF, ELF, ...)
  in addition to NUL / control-byte heuristics — no extension blacklist, no
  false positives on Cyrillic text.
- `LARGE_FILE_THRESHOLD` raised to 10 MiB; large files still ask before loading.

## 0.2.1 (2026-12-30)

- Bounded-prefix encoding detection so large and compressed files load quickly.
- Confirmation before loading files larger than 8 MiB (launch, `Open`, `F5`).
- Clean `Ctrl+C` / `SIGINT` exit without a Python traceback; comment scanning
  is limited to the visible window.

## 0.2 (2026-12-30)

- Dim `#` comments in dark gray (render-only, quote-aware; `#` inside quoted
  strings stays normal).
- `F5` / `File → Reload` re-reads the file from disk without leaving the editor,
  with confirmation when unsaved changes exist.
- Safe fallback for undefined `CP1251` bytes (`0x98`, etc.) via full 8-bit
  codecs, so files from Midnight Commander no longer crash on load.
- Binary-file detection on open/reload/save with confirmation prompts; control
  characters from file contents are sanitized before reaching the terminal, and
  tabs are expanded to spaces for display.

## 0.1 (2026-12-29)

First public release.

- Full-screen DOS EDIT.COM-style editor on the Python standard library, no curses.
- 16-color VGA palette, gray menus and dialogs with double borders and shadows,
  blue editing area, right-hand scrollbar.
- Classic shortcuts: `Ctrl+Ins` / `Shift+Ins` / `Shift+Del`, `Shift+Arrows`,
  `Ctrl+A`, `Ctrl+Z`, `Ctrl+←/→` by word, `F1`/`F2`/`F3`/`F10`.
- `File / Edit / Search / Options / Help` menus with underlined, layout-independent
  mnemonics; find, step-by-step replace, replace all, go to line, colors, tab width.
- UTF-8 with `CP866` / `CP1251` fallback, preserving encoding and line endings.
- CLI options `--version`, `--help`, `--keys`, `--selftest`, `--smoke`.
