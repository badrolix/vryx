# Changelog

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
