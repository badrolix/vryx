#!/usr/bin/env python3
"""vryx — a faithful, minimal full-screen text editor in the spirit of MS-DOS EDIT.COM.

Pure standard library, no curses: the terminal is driven directly so that classic
key combinations (Ctrl+Ins, Shift+Ins, Shift+Del, Shift+arrows, Ctrl+A) are
parsed reliably via xterm's modifyOtherKeys / standard CSI sequences.
"""

from __future__ import annotations

import codecs
import os
import re
import select
import shutil
import signal
import stat
import sys
import tempfile
import termios
import tty
import unicodedata
from typing import NamedTuple

__version__ = "0.3"

USAGE = f"""vryx {__version__} — minimalist DOS EDIT.COM-style editor for Linux

Usage: vryx [options] [file]

Options:
  --version, -V   Print version and exit
  --help, -h      Show this help and exit
  --keys          Show raw terminal key sequences (diagnostics)
  --setupmc-on    Set vryx as the editor for Midnight Commander
  --setupmc-off   Restore the default Midnight Commander editor
"""

# --------------------------------------------------------------------------- #
# VGA / DOS 16-color palette
# --------------------------------------------------------------------------- #

BLACK, BLUE, GREEN, CYAN, RED, MAGENTA, BROWN, LGRAY = range(8)
DGRAY, LBLUE, LGREEN, LCYAN, LRED, LMAGENTA, YELLOW, WHITE = range(8, 16)

COLORS = (
    "Black", "Blue", "Green", "Cyan", "Red", "Magenta", "Brown", "Light Gray",
    "Dark Gray", "Light Blue", "Light Green", "Light Cyan",
    "Light Red", "Light Magenta", "Yellow", "White",
)


# VGA palette index -> ANSI SGR index (they order red and blue differently)
VGA_TO_ANSI = (0, 4, 2, 6, 1, 5, 3, 7, 8, 12, 10, 14, 9, 13, 11, 15)


def sgr(fg: int, bg: int) -> str:
    f = VGA_TO_ANSI[fg]
    b = VGA_TO_ANSI[bg]
    cf = 30 + f if f < 8 else 90 + f - 8
    cb = 40 + b if b < 8 else 100 + b - 8
    return f"\x1b[{cf};{cb}m"


class Theme:
    def __init__(self) -> None:
        self.text_fg = LGRAY
        self.text_bg = BLUE
        self.sel_fg = WHITE
        self.sel_bg = LBLUE
        self.menu_fg = BLACK
        self.menu_bg = LGRAY
        self.hot_fg = WHITE
        self.hot_bg = BLUE
        self.dim_fg = DGRAY
        self.bar_fg = BLACK
        self.bar_bg = LGRAY
        self.border_fg = BLACK
        self.dialog_fg = BLACK
        self.dialog_bg = LGRAY
        self.shadow_bg = BLACK


THEME = Theme()

# Control characters from file contents must never reach the terminal stream.
CTRL_PLACEHOLDER = "·"


def _cell_char(ch: str) -> str:
    """Return a character that occupies exactly one terminal cell.

    Screen.present() emits runs of characters assuming 1 cell per character,
    so wide (CJK/emoji), zero-width (combining/format) and C1 control bytes
    would shift subsequent output horizontally and corrupt the whole window
    (classic symptom when a binary file slips into the buffer).
    """
    code = ord(ch)
    if code < 32 or code == 127 or 0x80 <= code <= 0x9F:
        return CTRL_PLACEHOLDER
    if unicodedata.category(ch) in ("Cc", "Cf", "Cs", "Co", "Cn", "Mn", "Me", "Mc"):
        return CTRL_PLACEHOLDER
    if unicodedata.east_asian_width(ch) in ("W", "F"):
        return CTRL_PLACEHOLDER
    return ch

# --------------------------------------------------------------------------- #
# Keyboard input
# --------------------------------------------------------------------------- #

SHIFT, ALT, CTRL = 1, 2, 4


class Key(NamedTuple):
    name: str
    mods: int = 0
    ch: str = ""


TILDE_KEYS = {
    "1": "home", "2": "ins", "3": "del", "4": "end", "5": "pgup", "6": "pgdn",
    "7": "home", "8": "end",
    "11": "f1", "12": "f2", "13": "f3", "14": "f4", "15": "f5",
    "17": "f6", "18": "f7", "19": "f8", "20": "f9", "21": "f10",
    "23": "f11", "24": "f12",
}

LETTER_KEYS = {
    "A": "up", "B": "down", "C": "right", "D": "left",
    "H": "home", "F": "end", "P": "f1", "Q": "f2", "R": "f3", "S": "f4",
}

ASCII_KEYS = {9: "tab", 10: "enter", 13: "enter", 27: "esc", 8: "backspace", 127: "backspace"}

# Kitty keyboard protocol special-key base (used only if a terminal sends CSI ... u)
KITTY_SPECIAL = {
    57352: "up", 57353: "down", 57354: "right", 57355: "left",
    57356: "home", 57357: "end", 57358: "pgup", 57359: "pgdn",
    57360: "ins", 57361: "del",
    57376: "f1", 57377: "f2", 57378: "f3", 57379: "f4", 57380: "f5",
    57381: "f6", 57382: "f7", 57383: "f8", 57384: "f9", 57385: "f10",
    57386: "f11", 57387: "f12",
}


class Input:
    """Low-level escape-sequence parser for a raw terminal."""

    def __init__(self, fd: int) -> None:
        self.fd = fd
        self.buf = b""
        self.raw = bytearray()  # bytes consumed by the last read_key()
        self.dec = codecs.getincrementaldecoder("utf-8")()
        self.on_tick: callable | None = None

    def _byte(self, timeout: float | None) -> int | None:
        if not self.buf:
            while True:
                wait = 0.15 if timeout is None else timeout
                r, _, _ = select.select([self.fd], [], [], wait)
                if r:
                    data = os.read(self.fd, 4096)
                    if not data:
                        return None
                    self.buf = data
                    break
                if timeout is not None:
                    return None
                if self.on_tick:
                    self.on_tick()
        b = self.buf[0]
        self.buf = self.buf[1:]
        self.raw.append(b)
        return b

    def _utf8_char(self, first: int) -> str:
        if first < 0x80:
            return chr(first)
        if 0xC2 <= first <= 0xDF:
            need = 1
        elif 0xE0 <= first <= 0xEF:
            need = 2
        elif 0xF0 <= first <= 0xF4:
            need = 3
        else:
            return "?"
        raw = bytearray([first])
        for _ in range(need):
            b = self._byte(0.05)
            if b is None:
                break
            raw.append(b)
        return self.dec.decode(bytes(raw), final=False) or "?"

    def read_key(self) -> Key:
        self.raw.clear()
        while True:
            b = self._byte(None)
            if b is None:
                return Key("none")
            if b == 27:
                k = self._esc()
            elif b == 9:
                k = Key("tab")
            elif b in (10, 13):
                k = Key("enter")
            elif b in (8, 127):
                k = Key("backspace")
            elif 1 <= b <= 26:
                k = Key(chr(ord("a") + b - 1), CTRL)
            elif b < 32:
                continue
            else:
                k = Key("char", 0, self._utf8_char(b))
            if k.name in ("paste_start", "paste_end", "none") or k.name.startswith("resize"):
                return k
            return k

    def _esc(self) -> Key:
        b = self._byte(0.06)
        if b is None:
            return Key("esc")
        if b in (ord("["), ord("O")):
            return self._sequence(b)
        if b == 27:
            return Key("esc", ALT)
        if 1 <= b <= 26:
            return Key(chr(ord("a") + b - 1), CTRL | ALT)
        return Key("char", ALT, self._utf8_char(b))

    def _sequence(self, intro: int) -> Key:
        param = ""
        while True:
            b = self._byte(0.06)
            if b is None:
                return Key("esc")
            c = chr(b)
            if "0" <= c <= "?" or " " <= c <= "/":
                param += c
            elif "@" <= c <= "~":
                final = c
                break
            else:
                return Key("esc")
        parts = param.split(";") if param else [""]

        # Bracketed paste
        if final == "~" and parts[0] in ("200", "201"):
            return Key("paste_start" if parts[0] == "200" else "paste_end")

        # modifyOtherKeys: CSI 27;mod;code~ or CSI 27;mod;code u
        if parts[0] == "27" and len(parts) >= 3:
            mods = max(0, int(parts[1] or "1") - 1)
            code = parts[2]
            if final == "~":
                if code in TILDE_KEYS:
                    return Key(TILDE_KEYS[code], mods)
                if code in ASCII_KEYS:
                    return Key(ASCII_KEYS[code], mods)
                if code.isdigit() and 32 <= int(code) <= 0x10FFFF:
                    return Key("char", mods, chr(int(code)))
            elif final == "u" and code.isdigit():
                return self._codepoint_key(int(code), mods)
            return Key("none")

        # Kitty keyboard protocol: CSI code;mod u
        if final == "u" and parts[0].isdigit():
            mods = max(0, int(parts[1] or "1") - 1) if len(parts) > 1 else 0
            return self._codepoint_key(int(parts[0]), mods)

        # CSI n~ and CSI n;mod~
        if final == "~":
            code = parts[0]
            mods = max(0, int(parts[1] or "1") - 1) if len(parts) > 1 else 0
            if code in TILDE_KEYS:
                return Key(TILDE_KEYS[code], mods)
            return Key("none")

        # Arrows / Home / End / F1-F4 with optional modifier: CSI 1;mod A
        if final in LETTER_KEYS:
            mods = max(0, int(parts[1] or "1") - 1) if len(parts) > 1 and parts[1].isdigit() else 0
            return Key(LETTER_KEYS[final], mods)

        if final == "Z":
            return Key("tab", SHIFT)
        if intro == ord("O") and final in "ABCD":
            return Key(LETTER_KEYS[final])
        return Key("none")

    @staticmethod
    def _codepoint_key(code: int, mods: int) -> Key:
        if code in KITTY_SPECIAL:
            return Key(KITTY_SPECIAL[code], mods)
        if 32 <= code <= 0x10FFFF:
            return Key("char", mods, chr(code))
        return Key("none")


def key_is(k: Key, name: str, mods: int = 0) -> bool:
    return k.name == name and k.mods == mods


# Russian ЙЦУКЕН -> QWERTY mapping, so hotkeys work in either keyboard layout.
RU_TO_LATIN = str.maketrans({
    "й": "q", "ц": "w", "у": "e", "к": "r", "е": "t", "н": "y",
    "г": "u", "ш": "i", "щ": "o", "з": "p", "ф": "a", "ы": "s",
    "в": "d", "а": "f", "п": "g", "р": "h", "о": "j", "л": "k",
    "д": "l", "я": "z", "ч": "x", "с": "c", "м": "v", "и": "b",
    "т": "n", "ь": "m", "ё": "`",
})


def _hot_letter(ch: str) -> str:
    """Latin letter produced by the physical key, regardless of keyboard layout."""
    return ch.lower().translate(RU_TO_LATIN)


def alt_char(k: Key) -> str | None:
    """Latin letter for Alt+<char> sequences (ESC c), or None."""
    if k.name == "char" and (k.mods & ALT) and not (k.mods & CTRL):
        return _hot_letter(k.ch)
    if (k.mods & ALT) and not (k.mods & CTRL) and len(k.name) == 1:
        return _hot_letter(k.name)
    return None


def hot_char(k: Key) -> str | None:
    """Latin letter for an unmodified hotkey press, or None."""
    if k.name != "char" or (k.mods & (CTRL | ALT | SHIFT)):
        return None
    ch = _hot_letter(k.ch)
    return ch if "a" <= ch <= "z" else None


# --------------------------------------------------------------------------- #
# Screen / terminal driver
# --------------------------------------------------------------------------- #

class Screen:
    def __init__(self) -> None:
        self.w, self.h = shutil.get_terminal_size((80, 25))
        self.chars = [[" "] * self.w for _ in range(self.h)]
        self.attrs = [[(LGRAY, BLUE)] * self.w for _ in range(self.h)]
        self.under = [[False] * self.w for _ in range(self.h)]
        self.prev_chars: list[list[str]] = []
        self.prev_attrs: list[list[tuple[int, int]]] = []
        self.prev_under: list[list[bool]] = []
        self._block_cursor: tuple[int, int] | None = None

    def resize(self) -> None:
        self.w, self.h = shutil.get_terminal_size((80, 25))
        self.chars = [[" "] * self.w for _ in range(self.h)]
        self.attrs = [[(LGRAY, BLUE)] * self.w for _ in range(self.h)]
        self.under = [[False] * self.w for _ in range(self.h)]
        self.prev_chars = []
        self.prev_attrs = []
        self.prev_under = []
        self._block_cursor = None

    def clear(self, fg: int, bg: int) -> None:
        for y in range(self.h):
            for x in range(self.w):
                self.chars[y][x] = " "
                self.attrs[y][x] = (fg, bg)
                self.under[y][x] = False

    def put(self, x: int, y: int, text: str, fg: int, bg: int,
            underline: bool = False, hot: str | None = None) -> None:
        if y < 0 or y >= self.h:
            return
        row = self.chars[y]
        ar = self.attrs[y]
        un = self.under[y]
        hot_pos = -1
        if hot:
            hot = hot.upper()
            hot_pos = text.find(hot)
            if hot_pos < 0:
                hot_pos = text.lower().find(hot.lower())
        for i, ch in enumerate(text):
            if 0 <= x < self.w:
                safe = _cell_char(ch)
                row[x] = safe
                ar[x] = (THEME.dim_fg if safe == CTRL_PLACEHOLDER and fg == THEME.text_fg else fg, bg)
                un[x] = underline or i == hot_pos
            x += 1

    def fill(self, x: int, y: int, w: int, h: int, ch: str, fg: int, bg: int,
             underline: bool = False) -> None:
        for yy in range(y, y + h):
            self.put(x, yy, ch * max(0, w), fg, bg, underline=underline)

    def box(self, x: int, y: int, w: int, h: int, fg: int, bg: int,
            double: bool = False, shadow: bool = False) -> None:
        if shadow and x + 1 < self.w and y + 1 < self.h:
            self.fill(x + 2, y + 1, w, h, " ", BLACK, BLACK)
        if w < 2 or h < 2:
            return
        self.fill(x, y, w, h, " ", fg, bg)
        tl, tr, bl, br, hl, vl = ("╔", "╗", "╚", "╝", "═", "║") if double else ("┌", "┐", "└", "┘", "─", "│")
        self.put(x, y, tl + hl * (w - 2) + tr, fg, bg)
        self.put(x, y + h - 1, bl + hl * (w - 2) + br, fg, bg)
        for yy in range(y + 1, y + h - 1):
            self.put(x, yy, vl, fg, bg)
            self.put(x + w - 1, yy, vl, fg, bg)

    def present(self, cursor: tuple[int, int] | None = None,
                block_cursor: bool = False) -> None:
        out: list[str] = []
        cur_attr: tuple[int, int] | None = None
        cur_under = False
        cur_x, cur_y = -1, -1
        bc = cursor if block_cursor and cursor is not None else None
        old_bc = self._block_cursor
        self._block_cursor = bc
        # Restore the previous cursor cell to normal attributes: the diff loop
        # won't touch it because the buffer contents themselves did not change.
        if old_bc is not None and old_bc != bc:
            ox, oy = old_bc
            if 0 <= ox < self.w and 0 <= oy < self.h:
                attr = self.attrs[oy][ox]
                und = self.under[oy][ox]
                out.append(f"\x1b[{oy + 1};{ox + 1}H{sgr(*attr)}")
                out.append("\x1b[4m" if und else "\x1b[24m")
                out.append(self.chars[oy][ox])
                cur_attr, cur_under = attr, und
                cur_x, cur_y = ox + 1, oy
        for y in range(self.h):
            row = self.chars[y]
            ar = self.attrs[y]
            un = self.under[y]
            prev_row = self.prev_chars[y] if y < len(self.prev_chars) else None
            prev_ar = self.prev_attrs[y] if y < len(self.prev_attrs) else None
            prev_un = self.prev_under[y] if y < len(self.prev_under) else None
            x = 0
            while x < self.w:
                if (prev_row and prev_ar and prev_un
                        and row[x] == prev_row[x] and ar[x] == prev_ar[x]
                        and un[x] == prev_un[x]):
                    x += 1
                    continue
                attr = ar[x]
                underline = un[x]
                start = x
                chunks = [row[x]]
                x += 1
                while x < self.w:
                    if (not (prev_row and prev_ar and prev_un
                             and row[x] == prev_row[x] and ar[x] == prev_ar[x]
                             and un[x] == prev_un[x])
                            and ar[x] == attr and un[x] == underline):
                        chunks.append(row[x])
                        x += 1
                    else:
                        break
                if start != cur_x or y != cur_y:
                    out.append(f"\x1b[{y + 1};{start + 1}H")
                if attr != cur_attr:
                    out.append(sgr(*attr))
                    cur_attr = attr
                if underline != cur_under:
                    out.append("\x1b[4m" if underline else "\x1b[24m")
                    cur_under = underline
                out.append("".join(chunks))
                cur_x, cur_y = x, y
        if bc is not None:
            bx, by = max(0, bc[0]), max(0, bc[1])
            if bx < self.w and by < self.h:
                # Force a known base attribute before reverse video: otherwise
                # \x1b[7m inverts whatever SGR was left over (e.g. the status
                # bar's 34;47 -> 37;44, invisible on normal text).
                out.append(f"\x1b[{by + 1};{bx + 1}H{sgr(LGRAY, BLUE)}")
                out.append(f"\x1b[24m\x1b[7m{self.chars[by][bx]}\x1b[27m")
                cur_attr = (LGRAY, BLUE)
                cur_under = False
            out.append("\x1b[?25l")
        elif cursor is not None:
            cx, cy = max(0, cursor[0]), max(0, cursor[1])
            out.append(f"\x1b[{cy + 1};{cx + 1}H\x1b[?25h")
            cur_x, cur_y = cx, cy
        else:
            out.append("\x1b[?25l")
        if out:
            data = "".join(out).encode("utf-8", errors="replace")
            while data:
                data = data[os.write(1, data):]
        self.prev_chars = [r[:] for r in self.chars]
        self.prev_attrs = [r[:] for r in self.attrs]
        self.prev_under = [r[:] for r in self.under]


def enter_terminal():
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    tty.setraw(fd)
    # DECSCUSR: steady block shape, blinking off for terminals that show a caret
    os.write(1, b"\x1b[?1049h\x1b[?25l\x1b[?12l\x1b[2 q\x1b[>4;2m\x1b[?2004h\x1b[0m")
    return old


def leave_terminal(old) -> None:
    try:
        os.write(1, b"\x1b[?2004l\x1b[>4;0m\x1b[?12h\x1b[0 q\x1b[0m\x1b[?25h\x1b[?1049l")
    except OSError:
        pass
    termios.tcsetattr(sys.stdin.fileno(), termios.TCSADRAIN, old)


# --------------------------------------------------------------------------- #
# Document model
# --------------------------------------------------------------------------- #

def _is_word(ch: str) -> bool:
    return ch.isalnum() or ch == "_"


def _expand_tabs(text: str, start_col: int, tab_size: int) -> str:
    """Expand tabs to spaces using document-column tab stops (for display only)."""
    if "\t" not in text:
        return text
    out = []
    col = start_col
    for ch in text:
        if ch == "\t":
            n = tab_size - (col % tab_size)
            out.append(" " * n)
            col += n
        else:
            out.append(ch)
            col += 1
    return "".join(out)


def _visual_col(full: str, col: int, tab_size: int) -> int:
    """Screen column corresponding to document column ``col`` on ``full``."""
    return len(_expand_tabs(full[:col], 0, tab_size))


RU_TOP = set("оеаинсрвлкмдпу")
RU_LETTERS = set(" абвгдеёжзийклмнопрстуфхцчшщъыьэюя"
                 "АБВГДЕЁЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯ")


def _cyr_score(text: str) -> float:
    letters = [c for c in text if ord(c) >= 128]
    if not letters:
        return 0.0
    score = sum(3 if c.lower() in RU_TOP else 1 if c in RU_LETTERS else -4
                for c in letters)
    return score / len(letters)


ENCODING_SAMPLE = 65536  # bounded prefix for encoding heuristics (fast on huge files)
LARGE_FILE_THRESHOLD = 10 * 1024 * 1024  # larger files ask for confirmation before reading

# Magic signatures of common archives / compressed and non-text formats.
# Content-based detection avoids both extension false positives (a gzip named
# "*.log") and false negatives (a text file with an unusual extension).
BINARY_MAGIC = (
    b"\x1f\x8b",           # gzip
    b"PK\x03\x04",         # zip, jar, docx, odt, ...
    b"PK\x05\x06",         # empty zip
    b"BZh",                # bzip2
    b"\xfd7zXZ\x00",       # xz
    b"7z\xbc\xaf\x27\x1c", # 7z
    b"\x28\xb5\x2f\xfd",   # zstd
    b"\x1f\x9d",           # compress
    b"!<arch>\n",          # ar / .deb
    b"\xed\xab\xee\xdb",   # rpm
    b"\x89PNG\r\n\x1a\n",  # png
    b"\xff\xd8\xff",       # jpeg
    b"GIF8",               # gif
    b"%PDF-",              # pdf
    b"\x7fELF",            # ELF executable / shared library
    b"\xca\xfe\xba\xbe",   # Java class / Mach-O fat binary
)


def _detect_dos_encoding(raw: bytes) -> tuple[str, str]:
    """Pick an 8-bit encoding from a bounded prefix, then decode all of raw.

    Distinguishes CP866 (DOS Cyrillic / box drawing) from CP1251 (Windows),
    but CP1251 leaves a few bytes undefined (e.g. 0x98): files that mix
    CP1251 text with such bytes fall back to a lossless single-byte codec
    (CP866, CP1252 or Latin-1) instead of raising UnicodeDecodeError.
    """
    sample = raw[:ENCODING_SAMPLE]
    hi = [b for b in sample if b >= 128]
    box_ratio = sum(0xB0 <= b <= 0xDF for b in hi) / len(hi) if hi else 0.0
    try:
        t866 = sample.decode("cp866")
    except UnicodeDecodeError:
        t866 = None
    try:
        t1251 = sample.decode("cp1251")
    except UnicodeDecodeError:
        t1251 = None
    if t866 is not None and t1251 is not None:
        if box_ratio > 0.35:
            enc = "cp866"
        else:
            enc = "cp1251" if _cyr_score(t1251) > _cyr_score(t866) else "cp866"
    elif t866 is not None and box_ratio > 0.35:
        enc = "cp866"
    elif t1251 is not None:
        enc = "cp1251"
    else:
        enc = "latin-1"
        for cand in ("cp1252", "latin-1"):
            try:
                sample.decode(cand)
                enc = cand
                break
            except UnicodeDecodeError:
                continue
    for cand in (enc, "cp866", "cp1252", "latin-1"):
        try:
            return raw.decode(cand), cand
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1"), "latin-1"


def _looks_binary(raw: bytes) -> bool:
    """Heuristic on the first 8 KiB: magic, NUL bytes or many control bytes."""
    sample = raw[:8192]
    if b"\x00" in sample or any(sample.startswith(m) for m in BINARY_MAGIC):
        return True
    if not sample:
        return False
    ctrl = sum(1 for b in sample
               if (b < 32 and b not in (9, 10, 13)) or b == 127)
    return ctrl / len(sample) > 0.10


def _file_looks_binary(path: str) -> bool:
    try:
        with open(path, "rb") as f:
            return _looks_binary(f.read(8192))
    except OSError:
        return False


class Document:
    def __init__(self, path: str | None = None, text: str = "",
                 encoding: str = "utf-8", newline: str = "\n") -> None:
        self.path = path
        self.encoding = encoding
        self.newline = newline
        self.lines = self._split(text)
        self.row = 0
        self.col = 0
        self.anchor: tuple[int, int] | None = None
        self.dirty = False
        self.undo_stack: list[tuple[list[str], int, int, tuple[int, int] | None]] = []
        self.find_text = ""
        self.find_case = False
        self.tab_size = 8
        self.binary = False

    @staticmethod
    def _split(text: str) -> list[str]:
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        lines = text.split("\n")
        if lines and lines[-1] == "" and len(lines) > 1:
            lines.pop()
        return lines or [""]

    @property
    def title(self) -> str:
        return os.path.basename(self.path) if self.path else "Untitled"

    def new(self, path: str | None = None) -> None:
        self.path = path
        self.encoding = "utf-8"
        self.newline = "\n"
        self.lines = [""]
        self.row = self.col = 0
        self.anchor = None
        self.dirty = False
        self.binary = False
        self.undo_stack.clear()

    def snapshot(self) -> None:
        self.undo_stack.append((self.lines[:], self.row, self.col, self.anchor))
        if len(self.undo_stack) > 300:
            self.undo_stack.pop(0)

    def undo(self) -> bool:
        if not self.undo_stack:
            return False
        self.lines, self.row, self.col, self.anchor = self.undo_stack.pop()
        self.dirty = True
        return True

    def clamp(self) -> None:
        self.row = max(0, min(self.row, len(self.lines) - 1))
        self.col = max(0, min(self.col, len(self.lines[self.row])))

    def selection(self) -> tuple[tuple[int, int], tuple[int, int]] | None:
        if self.anchor is None:
            return None
        a = self.anchor
        c = (self.row, self.col)
        return (a, c) if a <= c else (c, a)

    def selected_text(self) -> str:
        sel = self.selection()
        if sel is None or sel[0] == sel[1]:
            return ""
        (r1, c1), (r2, c2) = sel
        if r1 == r2:
            return self.lines[r1][c1:c2]
        parts = [self.lines[r1][c1:]]
        parts.extend(self.lines[r1 + 1:r2])
        parts.append(self.lines[r2][:c2])
        return "\n".join(parts)

    def delete_selection(self, snapshot: bool = True) -> str:
        sel = self.selection()
        if sel is None or sel[0] == sel[1]:
            self.anchor = None
            return ""
        (r1, c1), (r2, c2) = sel
        text = self.selected_text()
        if snapshot:
            self.snapshot()
        head = self.lines[r1][:c1]
        tail = self.lines[r2][c2:]
        self.lines[r1:r2 + 1] = [head + tail]
        self.row, self.col, self.anchor = r1, c1, None
        self.dirty = True
        return text

    def insert_text(self, text: str) -> None:
        if not text:
            return
        self.delete_selection(snapshot=False)
        self.snapshot()
        parts = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        line = self.lines[self.row]
        head, tail = line[:self.col], line[self.col:]
        if len(parts) == 1:
            self.lines[self.row] = head + parts[0] + tail
            self.col += len(parts[0])
        else:
            new = [head + parts[0]] + parts[1:-1] + [parts[-1] + tail]
            self.lines[self.row:self.row + 1] = new
            self.row += len(parts) - 1
            self.col = len(parts[-1])
        self.anchor = None
        self.dirty = True

    def backspace(self) -> None:
        if self.selection():
            self.delete_selection()
            return
        if self.col > 0:
            self.snapshot()
            line = self.lines[self.row]
            self.lines[self.row] = line[:self.col - 1] + line[self.col:]
            self.col -= 1
            self.dirty = True
        elif self.row > 0:
            self.snapshot()
            prev = self.lines[self.row - 1]
            self.col = len(prev)
            prev += self.lines.pop(self.row)
            self.lines[self.row - 1] = prev
            self.row -= 1
            self.dirty = True

    def delete(self) -> None:
        if self.selection():
            self.delete_selection()
            return
        line = self.lines[self.row]
        if self.col < len(line):
            self.snapshot()
            self.lines[self.row] = line[:self.col] + line[self.col + 1:]
            self.dirty = True
        elif self.row + 1 < len(self.lines):
            self.snapshot()
            self.lines[self.row] += self.lines.pop(self.row + 1)
            self.dirty = True

    def tab(self) -> None:
        self.delete_selection(snapshot=False)
        self.snapshot()
        line = self.lines[self.row]
        stop = ((self.col // self.tab_size) + 1) * self.tab_size
        spaces = " " * (stop - self.col)
        self.lines[self.row] = line[:self.col] + spaces + line[self.col:]
        self.col = stop
        self.anchor = None
        self.dirty = True

    def select_all(self) -> None:
        self.anchor = (0, 0)
        self.row = len(self.lines) - 1
        self.col = len(self.lines[self.row])

    def move(self, dr: int, dc: int, extend: bool) -> None:
        if extend and self.anchor is None:
            self.anchor = (self.row, self.col)
        elif not extend:
            self.anchor = None
        row, col = self.row, self.col
        if dr:
            row = max(0, min(row + dr, len(self.lines) - 1))
            col = min(col, len(self.lines[row]))
        if dc:
            col = max(0, min(col + dc, len(self.lines[row])))
        self.row, self.col = row, col

    def word_left(self, extend: bool = False) -> None:
        """Move to the beginning of the previous word (Ctrl+Left)."""
        if extend and self.anchor is None:
            self.anchor = (self.row, self.col)
        elif not extend:
            self.anchor = None
        while True:
            line = self.lines[self.row]
            c = min(self.col, len(line))
            if c > 0:
                while c > 0 and not _is_word(line[c - 1]):
                    c -= 1
                while c > 0 and _is_word(line[c - 1]):
                    c -= 1
                self.col = c
                return
            if self.row == 0:
                self.col = 0
                return
            self.row -= 1
            self.col = len(self.lines[self.row])

    def word_right(self, extend: bool = False) -> None:
        """Move to the beginning of the next word (Ctrl+Right)."""
        if extend and self.anchor is None:
            self.anchor = (self.row, self.col)
        elif not extend:
            self.anchor = None
        while True:
            line = self.lines[self.row]
            n = len(line)
            c = min(self.col, n)
            if c < n:
                if _is_word(line[c]):
                    while c < n and _is_word(line[c]):
                        c += 1
                while c < n and not _is_word(line[c]):
                    c += 1
                if c < n:
                    self.col = c
                    return
            if self.row == len(self.lines) - 1:
                self.col = n
                return
            self.row += 1
            self.col = 0
            if self.col < len(self.lines[self.row]) and _is_word(self.lines[self.row][0]):
                return

    def home(self, extend: bool) -> None:
        if extend and self.anchor is None:
            self.anchor = (self.row, self.col)
        elif not extend:
            self.anchor = None
        self.col = 0

    def end(self, extend: bool) -> None:
        if extend and self.anchor is None:
            self.anchor = (self.row, self.col)
        elif not extend:
            self.anchor = None
        self.col = len(self.lines[self.row])

    def ctrl_home(self, extend: bool) -> None:
        if extend and self.anchor is None:
            self.anchor = (self.row, self.col)
        elif not extend:
            self.anchor = None
        self.row, self.col = 0, 0

    def ctrl_end(self, extend: bool) -> None:
        if extend and self.anchor is None:
            self.anchor = (self.row, self.col)
        elif not extend:
            self.anchor = None
        self.row = len(self.lines) - 1
        self.col = len(self.lines[self.row])

    def find_next(self, pattern: str, case: bool = False, backwards: bool = False) -> bool:
        if not pattern:
            return False
        needle = pattern if case else pattern.lower()
        hay = (lambda s: s if case else s.lower())
        n = len(self.lines)
        start = (self.row, self.col)
        for step in range(n + 1):
            r = (start[0] - step) % n if backwards else (start[0] + step) % n
            line = hay(self.lines[r])
            if step == 0:
                pos = line.rfind(needle, 0, start[1]) if backwards else line.find(needle, start[1])
            else:
                pos = line.rfind(needle) if backwards else line.find(needle)
            if pos >= 0:
                self.anchor = None
                self.row, self.col = r, pos
                # select the match, as classic editors do
                self.anchor = (r, pos)
                self.row, self.col = r, pos + len(pattern)
                return True
        return False

    def replace_all(self, pattern: str, repl: str, case: bool = False) -> int:
        if not pattern:
            return 0
        count = 0
        for i, line in enumerate(self.lines):
            if case:
                count += line.count(pattern)
                new = line.replace(pattern, repl)
            else:
                low, low_pat = line.lower(), pattern.lower()
                out = []
                idx = 0
                while True:
                    p = low.find(low_pat, idx)
                    if p < 0:
                        out.append(line[idx:])
                        break
                    out.append(line[idx:p])
                    out.append(repl)
                    idx = p + len(pattern)
                    count += 1
                new = "".join(out)
            self.lines[i] = new
        if count:
            self.snapshot()
            self.dirty = True
            self.clamp()
        return count

    def load(self, path: str) -> str | None:
        try:
            with open(path, "rb") as f:
                raw = f.read()
        except OSError as e:
            return str(e)
        if b"\r\n" in raw:
            newline = "\r\n"
        elif b"\r" in raw and b"\n" not in raw:
            newline = "\r"
        else:
            newline = "\n"
        try:
            text = raw.decode("utf-8")
            enc = "utf-8"
        except UnicodeDecodeError:
            text, enc = _detect_dos_encoding(raw)
        self.path = path
        self.encoding = enc
        self.newline = newline
        self.lines = self._split(text)
        self.row = self.col = 0
        self.anchor = None
        self.dirty = False
        self.binary = _looks_binary(raw)
        self.undo_stack.clear()
        return None

    def save(self, path: str) -> str | None:
        text = self.newline.join(self.lines) + (self.newline if self.lines else "")
        raw = text.encode(self.encoding, errors="replace")
        try:
            with open(path, "wb") as f:
                f.write(raw)
        except OSError as e:
            return str(e)
        self.path = path
        self.dirty = False
        self.binary = _looks_binary(raw)
        return None


# --------------------------------------------------------------------------- #
# Editor
# --------------------------------------------------------------------------- #

# (title, Alt-hotkey, ((label, action, shortcut, underlined letter), ...))
MENUS = (
    ("File", "f", (
        ("New", "new", "", "N"),
        ("Open...", "open", "", "O"),
        ("Save", "save", "F2", "S"),
        ("Save As...", "save_as", "", "A"),
        ("Reload", "reload", "F5", "R"),
        ("", None, "", None),
        ("Exit", "exit", "Ctrl+Q", "X"),
    )),
    ("Edit", "e", (
        ("Cut", "cut", "Shift+Del", "C"),
        ("Copy", "copy", "Ctrl+Ins", "O"),
        ("Paste", "paste", "Shift+Ins", "P"),
        ("Clear", "clear", "Del", "L"),
        ("", None, "", None),
        ("Select All", "select_all", "Ctrl+A", "S"),
        ("Undo", "undo", "Ctrl+Z", "U"),
    )),
    ("Search", "s", (
        ("Find...", "find", "", "F"),
        ("Find Next", "find_next", "F3", "N"),
        ("Replace...", "replace", "", "R"),
        ("", None, "", None),
        ("Go To Line...", "goto", "", "G"),
    )),
    ("Options", "o", (
        ("Colors...", "colors", "", "C"),
        ("Tabs...", "tabs", "", "T"),
        ("", None, "", None),
        ("Function Key Bar", "keybar", "", "F"),
    )),
    ("Help", "h", (
        ("Keyboard", "help", "F1", "K"),
        ("About vryx...", "about", "", "A"),
    )),
)

ABOUT_TEXT = (
    f"vryx {__version__} © 2026 Badrudin Magomedov\n"
    "\n"
    "A minimalist editor for Linux,\n"
    "inspired by DOS EDIT.COM as a tribute,\n"
    "and written in pure Python.\n"
    "\n"
    "  Development: Badrudin Magomedov\n"
    "       Coding: Bender Pickle, Engineer\n"
    "  Inspiration: Gabibula Magomedov\n"
    " Chief Tester: Terminus Dipp, PhD"
)


def comment_start(line: str) -> int | None:
    """Index of the first '#' that starts a comment, ignoring quoted strings.

    Following YAML / Docker Compose rules, '#' only starts a comment at the
    beginning of a line or after whitespace; a '#' inside '...' or "..." (or
    an unquoted word like a URL fragment) is ordinary text.
    """
    quote: str | None = None
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if quote is None:
            if ch in ("'", '"'):
                quote = ch
            elif ch == "#" and (i == 0 or line[i - 1].isspace()):
                return i
        elif ch == "\\" and quote == '"' and i + 1 < n:
            i += 2
            continue
        elif ch == quote:
            if quote == "'" and i + 1 < n and line[i + 1] == "'":
                i += 2
                continue
            quote = None
        i += 1
    return None


class Editor:
    def __init__(self, path: str | None = None) -> None:
        self.doc = Document()
        self.pending_path: str | None = None
        if path:
            path = os.path.expanduser(path)
            if os.path.exists(path):
                # Defer reading until run(), after the large-file and binary
                # confirmations. A rejected binary must never enter the buffer
                # or reach the terminal (raw bytes break terminal alignment).
                self.pending_path = path
            else:
                # Like MS-DOS EDIT.COM: a missing file starts a new buffer with that name
                self.doc.new(path)
        self.screen = Screen()
        self.inp = Input(sys.stdin.fileno())
        self.clipboard = ""
        self.top = 0
        self.left = 0
        self.menu: int | None = None
        self.item = 0
        self.dialog: Dialog | None = None
        self.help = False
        self.keybar = True
        self.message = ""
        self.running = True
        self.resized = False

    # --- status / messages -------------------------------------------------- #

    def say(self, text: str) -> None:
        self.message = text

    def msg_box(self, title: str, text: str, width: int = 56, height: int = 9) -> None:
        d = Dialog(self, title, width, height)
        d.label(text)
        d.set_buttons(("OK", "ok"))
        self.dialog = d
        d.run()

    def confirm(self, title: str, text: str) -> str:
        d = Dialog(self, title)
        d.label(text)
        d.set_buttons(("Yes", "yes"), ("No", "no"), ("Cancel", "cancel"))
        self.dialog = d
        return d.run() or "cancel"

    # --- rendering ---------------------------------------------------------- #

    def render(self) -> None:
        s = self.screen
        s.clear(THEME.text_fg, THEME.text_bg)
        h, w = s.h, s.w
        bar_h = 1 if self.keybar else 0
        view_top = 1
        view_h = max(1, h - 1 - bar_h)
        total_lines = len(self.doc.lines)
        scrollbar = total_lines > view_h
        text_w = w - 1 if scrollbar else w

        # keep cursor visible
        if self.doc.row < self.top:
            self.top = self.doc.row
        if self.doc.row >= self.top + view_h:
            self.top = self.doc.row - view_h + 1
        if self.doc.col < self.left:
            self.left = self.doc.col
        if self.doc.col >= self.left + text_w:
            self.left = self.doc.col - text_w + 1

        sel = self.doc.selection()
        for y in range(view_h):
            r = self.top + y
            if r >= total_lines:
                continue
            full = self.doc.lines[r]
            tab = self.doc.tab_size
            vis = _expand_tabs(full[self.left:self.left + text_w], self.left, tab)[:text_w]
            s.put(0, view_top + y, vis, THEME.text_fg, THEME.text_bg)
            cs = comment_start(full[:self.left + text_w])
            if cs is not None and cs >= self.left:
                cx = len(_expand_tabs(full[self.left:cs], self.left, tab))
                if cx < len(vis):
                    s.put(cx, view_top + y, vis[cx:], THEME.dim_fg, THEME.text_bg)
            if sel:
                (r1, c1), (r2, c2) = sel
                if r1 <= r <= r2:
                    a = max(self.left, c1 if r == r1 else 0)
                    b = min(self.left + text_w, c2 if r == r2 else len(full))
                    if b > a:
                        va = len(_expand_tabs(full[self.left:a], self.left, tab))
                        vb = len(_expand_tabs(full[self.left:b], self.left, tab))
                        if vb > va:
                            s.put(va, view_top + y, vis[va:vb], THEME.sel_fg, THEME.sel_bg)

        if scrollbar:
            self._render_scrollbar(w - 1, view_top, view_h, total_lines)

        # Menu bar
        s.fill(0, 0, w, 1, " ", THEME.menu_fg, THEME.menu_bg)
        x = 1
        for i, (name, hot, _) in enumerate(MENUS):
            active = self.menu == i
            fg = THEME.hot_fg if active else THEME.menu_fg
            bg = THEME.hot_bg if active else THEME.menu_bg
            s.put(x, 0, " " + name + " ", fg, bg, hot=hot)
            x += len(name) + 2
        title = f" {self.doc.title}{'*' if self.doc.dirty else ''} "
        if len(title) < w - x - 1:
            s.put(w - len(title) - 1, 0, title, THEME.menu_fg, THEME.menu_bg)

        # Pull-down menu
        if self.menu is not None:
            self._render_menu()

        # Status / function-key bar
        if self.keybar:
            y = h - 1
            s.fill(0, y, w, 1, " ", THEME.bar_fg, THEME.bar_bg)
            hints = " F1=Help  F2=Save  F3=Find Next  F5=Reload  F10=Menu "
            if self.message:
                hints = " " + self.message + "  "
            s.put(0, y, hints[:w], THEME.bar_fg, THEME.bar_bg)
            info = f"Ln {self.doc.row + 1}, Col {self.doc.col + 1} "
            if len(info) < w - len(hints) - 1:
                s.put(w - len(info), y, info, BLUE, THEME.bar_bg)

        cursor = None
        if self.dialog:
            cursor = self.dialog.render()
        if self.help:
            self._render_help()

        block_cursor = self.menu is None and self.dialog is None and not self.help
        if block_cursor:
            full = self.doc.lines[self.doc.row]
            tab = self.doc.tab_size
            cx = _visual_col(full, self.doc.col, tab) - _visual_col(full, self.left, tab)
            cursor = (cx, self.doc.row - self.top + view_top)
        s.present(cursor, block_cursor=block_cursor)

    def _render_scrollbar(self, x: int, view_top: int, view_h: int,
                          total_lines: int) -> None:
        s = self.screen
        s.put(x, view_top, "▲", LGRAY, THEME.text_bg)
        s.put(x, view_top + view_h - 1, "▼", LGRAY, THEME.text_bg)
        track_top = view_top + 1
        track_h = max(1, view_h - 2)
        for y in range(track_top, track_top + track_h):
            s.put(x, y, "│", DGRAY, THEME.text_bg)
        thumb_h = max(1, min(track_h, round(track_h * view_h / total_lines)))
        max_top = total_lines - view_h
        off = round(self.top / max_top * (track_h - thumb_h)) if max_top > 0 else 0
        for y in range(track_top + off, track_top + off + thumb_h):
            if y < track_top + track_h:
                s.put(x, y, "█", LGRAY, THEME.text_bg)

    def _render_menu(self) -> None:
        s = self.screen
        name, _, items = MENUS[self.menu]
        x = 1
        for i in range(self.menu):
            x += len(MENUS[i][0]) + 2
        width = max(len(label) + len(shortcut) + 6 for label, _, shortcut, _ in items if label)
        width = max(width, len(name) + 4, 26)
        width = min(width, s.w - x - 2)
        y = 1
        height = len(items) + 2
        s.box(x, y, width, height, THEME.border_fg, THEME.dialog_bg, double=True, shadow=True)
        for idx, (label, _, shortcut, hot) in enumerate(items):
            yy = y + 1 + idx
            if not label:
                s.put(x + 1, yy, "─" * (width - 2), THEME.dim_fg, THEME.dialog_bg)
                continue
            active = idx == self.item
            fg = THEME.hot_fg if active else THEME.dialog_fg
            bg = THEME.hot_bg if active else THEME.dialog_bg
            s.fill(x + 1, yy, width - 2, 1, " ", fg, bg)
            s.put(x + 3, yy, label, fg, bg, hot=hot)
            if shortcut:
                s.put(x + width - len(shortcut) - 2, yy, shortcut, fg, bg)

    def _render_help(self) -> None:
        s = self.screen
        w, h = min(74, s.w - 4), min(24, s.h - 2)
        x, y = (s.w - w) // 2, (s.h - h) // 2
        s.box(x, y, w, h, THEME.border_fg, THEME.dialog_bg, double=True, shadow=True)
        s.put(x + 2, y + 1, " vryx - Keyboard Help ", THEME.hot_fg, THEME.hot_bg)
        lines = [
            "",
            "  Shift + Arrow keys     Extend selection",
            "  Ctrl + A               Select all text",
            "  Ctrl + Insert          Copy selection to clipboard",
            "  Shift + Insert         Paste from clipboard",
            "  Shift + Delete         Cut selection to clipboard",
            "  Delete / Backspace     Delete character or selection",
            "  Tab / Enter            Tab (8 spaces) / New line",
            "  Ctrl + Home / End      Beginning / End of file",
            "  Ctrl + Z               Undo",
            "",
            "  Alt + F/E/S/O/H        Open menu (F10 also opens menu)",
            "  F1  Help    F2  Save    F3  Find Next    F5  Reload",
            "  Esc                    Close menu, dialog or help",
            "",
            "  Terminal fallback (if Ins/Del modifiers are lost):",
            "  Alt + C  Copy     Alt + V  Paste     Alt + X  Cut",
            "",
            "  Press Esc or F1 to return to editing.",
        ]
        for i, line in enumerate(lines):
            if y + 2 + i < y + h - 1 and 0 <= x + 2:
                s.put(x + 2, y + 2 + i, line[:w - 4], THEME.dialog_fg, THEME.dialog_bg)

    # --- main loop ---------------------------------------------------------- #

    def run(self) -> None:
        old = enter_terminal()
        signal.signal(signal.SIGWINCH, self._on_resize)
        self.inp.on_tick = self._check_resize
        try:
            if self.pending_path:
                path = self.pending_path
                self.pending_path = None
                ok = self._confirm_large_file(path)
                if ok and _file_looks_binary(path):
                    ok = self._confirm_binary_open()
                if ok:
                    err = self.doc.load(path)
                    if err:
                        print(f"vryx: cannot open {path}: {err}", file=sys.stderr)
                        self.running = False
                else:
                    self.running = False
            while self.running:
                self._check_resize()
                self.render()
                k = self.inp.read_key()
                self._check_resize()
                if k.name == "none":
                    break
                if k.name == "paste_start":
                    self._handle_paste()
                    continue
                if self.dialog:
                    self.dialog.handle(k)
                elif self.help:
                    if key_is(k, "esc") or key_is(k, "f1") or key_is(k, "enter"):
                        self.help = False
                elif self.menu is not None:
                    self._menu_key(k)
                else:
                    self._editor_key(k)
        finally:
            self.inp.on_tick = None
            leave_terminal(old)

    def _on_resize(self, *_args) -> None:
        self.resized = True

    def _check_resize(self) -> bool:
        w, h = shutil.get_terminal_size((80, 25))
        if (w, h) == (self.screen.w, self.screen.h) and not self.resized:
            return False
        self.resized = False
        self.screen.resize()
        if self.dialog:
            self.dialog.recenter()
        self.render()
        return True

    def _handle_paste(self) -> None:
        chunks = []
        while True:
            k = self.inp.read_key()
            if k.name in ("paste_end", "none"):
                break
            if k.name == "char":
                chunks.append(k.ch)
            elif key_is(k, "enter"):
                chunks.append("\n")
            elif key_is(k, "tab"):
                chunks.append("\t")
        text = "".join(chunks).replace("\t", " " * self.doc.tab_size)
        if text:
            self.doc.insert_text(text)

    def _editor_key(self, k: Key) -> None:
        d = self.doc
        shift = bool(k.mods & SHIFT)
        alt = bool(k.mods & ALT)
        ctrl = bool(k.mods & CTRL)

        # Classic DOS key combinations
        if key_is(k, "ins", CTRL):
            self.copy()
            return
        if key_is(k, "ins", SHIFT):
            self.paste()
            return
        if key_is(k, "del", SHIFT):
            self.cut()
            return
        if key_is(k, "a", CTRL):
            self.select_all()
            return
        if key_is(k, "z", CTRL):
            self.undo()
            return
        if key_is(k, "q", CTRL):
            self.action("exit")
            return
        if key_is(k, "s", CTRL):
            self.action("save")
            return
        if key_is(k, "o", CTRL):
            self.action("open")
            return
        if key_is(k, "f", CTRL):
            self.action("find")
            return
        # Extra aliases for terminals that swallow Ins/Del modifiers
        if key_is(k, "c", CTRL):
            self.copy()
            return
        if key_is(k, "v", CTRL):
            self.paste()
            return
        if key_is(k, "x", CTRL):
            self.cut()
            return

        # Terminal fallbacks for Ins/Del modifier loss
        ac = alt_char(k)
        if ac in ("c", "v", "x") and not shift:
            {"c": self.copy, "v": self.paste, "x": self.cut}[ac]()
            return

        # Function keys
        if key_is(k, "f1"):
            self.help = True
            return
        if key_is(k, "f2"):
            self.action("save")
            return
        if key_is(k, "f3"):
            self.action("find_next")
            return
        if key_is(k, "f5"):
            self.action("reload")
            return
        if key_is(k, "f10"):
            self._open_menu(0)
            return

        # Alt+letter menu shortcut (generic)
        hotkeys = [m[1] for m in MENUS]
        if ac in hotkeys and not shift:
            self._open_menu(hotkeys.index(ac))
            return

        # Navigation
        if ctrl and k.name == "left":
            d.word_left(extend=shift)
            return
        if ctrl and k.name == "right":
            d.word_right(extend=shift)
            return
        moves = {
            "up": (-1, 0), "down": (1, 0), "left": (0, -1), "right": (0, 1),
        }
        if k.name in moves:
            d.move(*moves[k.name], extend=shift)
            return
        if k.name == "home":
            (d.ctrl_home if ctrl else d.home)(extend=shift)
            return
        if k.name == "end":
            (d.ctrl_end if ctrl else d.end)(extend=shift)
            return
        if k.name in ("pgup", "pgdn"):
            page = max(1, self.screen.h - 3)
            d.move(-page if k.name == "pgup" else page, 0, extend=shift)
            return

        # Editing
        if k.name == "char" and not ctrl and not alt:
            d.insert_text(k.ch)
            return
        if key_is(k, "enter"):
            d.insert_text("\n")
            return
        if key_is(k, "tab") and not shift:
            d.tab()
            return
        if key_is(k, "backspace"):
            d.backspace()
            return
        if key_is(k, "del") and not shift:
            d.delete()
            return

    def _open_menu(self, index: int) -> None:
        self.menu = index % len(MENUS)
        items = MENUS[self.menu][2]
        self.item = next((i for i, (label, _, _, _) in enumerate(items) if label), 0)

    def _step_menu(self, delta: int) -> None:
        items = MENUS[self.menu][2]
        n = len(items)
        idx = self.item
        for _ in range(n):
            idx = (idx + delta) % n
            if items[idx][0]:  # skip separator lines
                break
        self.item = idx

    def _menu_key(self, k: Key) -> None:
        items = MENUS[self.menu][2]
        if key_is(k, "esc"):
            self.menu = None
        elif key_is(k, "left"):
            self._open_menu(self.menu - 1)
        elif key_is(k, "right"):
            self._open_menu(self.menu + 1)
        elif key_is(k, "up"):
            self._step_menu(-1)
        elif key_is(k, "down"):
            self._step_menu(1)
        elif key_is(k, "enter"):
            _, action, _, _ = items[self.item]
            self.menu = None
            if action:
                self.action(action)
        else:
            ac = alt_char(k)
            if ac in [m[1] for m in MENUS]:
                self._open_menu([m[1] for m in MENUS].index(ac))
                return
            ch = hot_char(k)
            if ch is not None:
                hit = next((i for i, (_, action, _, hot)
                            in enumerate(items) if hot and action
                            and ch == hot.lower()), None)
                if hit is not None:
                    self.menu = None
                    self.action(items[hit][1])
                    return
            self.menu = None
            self._editor_key(k)

    # --- commands ----------------------------------------------------------- #

    def copy(self) -> None:
        text = self.doc.selected_text()
        if text:
            self.clipboard = text
            self.say("Selection copied")

    def cut(self) -> None:
        text = self.doc.delete_selection()
        if text:
            self.clipboard = text
            self.say("Selection cut")

    def paste(self) -> None:
        if self.clipboard:
            self.doc.insert_text(self.clipboard)
            self.say("Pasted")

    def clear(self) -> None:
        if self.doc.delete_selection():
            self.say("Selection cleared")

    def select_all(self) -> None:
        self.doc.select_all()
        self.say("All text selected")

    def undo(self) -> None:
        if self.doc.undo():
            self.say("Undo")
        else:
            self.say("Nothing to undo")

    def _confirm_lose_changes(self) -> bool:
        if not self.doc.dirty:
            return True
        ans = self.confirm("File not saved", "Save changes before continuing?")
        if ans == "cancel":
            return False
        if ans == "yes":
            return self.action("save")
        return True

    def _confirm_binary_open(self) -> bool:
        return self.confirm("Binary file", "This file looks binary.\nOpen anyway?") == "yes"

    def _confirm_large_file(self, path: str) -> bool:
        try:
            size = os.path.getsize(path)
        except OSError:
            return True
        if size <= LARGE_FILE_THRESHOLD:
            return True
        mib = size / (1024 * 1024)
        return self.confirm("Large file",
                            f"{os.path.basename(path)} is {mib:.1f} MiB.\n"
                            "Loading may be slow. Open anyway?") == "yes"

    def _confirm_binary_save(self) -> bool:
        return self.confirm("Binary file",
                            "Saving may change line endings in this binary file.\n"
                            "Save anyway?") == "yes"

    def _replace_one(self, pattern: str, repl: str, case: bool) -> bool:
        """Replace current selection or next match, then select the next match."""
        d = self.doc
        if not pattern:
            self.say('Enter text in "Find:" first.')
            return False
        sel = d.selected_text()
        same = sel and (sel == pattern if case else sel.lower() == pattern.lower())
        if not same:
            d.anchor = None
            if not d.find_next(pattern, case):
                self.say(f'Cannot find "{pattern}"')
                return False
        d.insert_text(repl)
        d.anchor = None
        if d.find_next(pattern, case):
            self.say("Replaced 1; next match selected")
        else:
            self.say("Replaced 1; no more matches")
        return True

    def action(self, name: str) -> bool:
        d = self.doc
        if name == "exit":
            if not self._confirm_lose_changes():
                return False
            self.running = False
            return True
        if name == "new":
            if not self._confirm_lose_changes():
                return False
            d.new()
            self.say("New file")
            return True
        if name == "open":
            if not self._confirm_lose_changes():
                return False
            p = Dialog(self, "Open File").prompt("File name:", d.path or "")
            if p is None:
                return False
            path = os.path.expanduser(p)
            if not os.path.exists(path):
                d.new(path)
                self.say(f"New file: {d.title}")
                return True
            if not self._confirm_large_file(path):
                return False
            if _file_looks_binary(path) and not self._confirm_binary_open():
                return False
            err = d.load(path)
            if err:
                self.msg_box("Error", f"Cannot open file:\n{err}")
                return False
            self.say(f"Opened {d.title} ({d.encoding})")
            return True
        if name == "save":
            if not d.path:
                return self.action("save_as")
            if d.binary and not self._confirm_binary_save():
                return False
            err = d.save(d.path)
            if err:
                self.msg_box("Error", f"Cannot save file:\n{err}")
                return False
            self.say(f"Saved {d.title}")
            return True
        if name == "save_as":
            p = Dialog(self, "Save As").prompt("File name:", d.path or "")
            if p is None:
                return False
            if d.binary and not self._confirm_binary_save():
                return False
            err = d.save(os.path.expanduser(p))
            if err:
                self.msg_box("Error", f"Cannot save file:\n{err}")
                return False
            self.say(f"Saved {d.title}")
            return True
        if name == "reload":
            if not d.path:
                self.say("No file name — cannot reload")
                return False
            if d.dirty:
                ans = self.confirm("Reload file", "Discard unsaved changes and reload from disk?")
                if ans != "yes":
                    return False
            if not self._confirm_large_file(d.path):
                return False
            if _file_looks_binary(d.path) and not self._confirm_binary_open():
                return False
            old_row, old_col = d.row, d.col
            err = d.load(d.path)
            if err:
                self.msg_box("Error", f"Cannot reload file:\n{err}")
                return False
            d.row = min(old_row, len(d.lines) - 1)
            d.col = min(old_col, len(d.lines[d.row]))
            self.top = self.left = 0
            self.say(f"Reloaded {d.title} ({d.encoding})")
            return True
        if name in ("cut", "copy", "paste", "clear", "select_all", "undo"):
            {"cut": self.cut, "copy": self.copy, "paste": self.paste,
             "clear": self.clear, "select_all": self.select_all,
             "undo": self.undo}[name]()
            return True
        if name == "find":
            res = Dialog(self, "Find").find()
            if res:
                d.find_text, d.find_case = res
                return self.action("find_next")
            return False
        if name == "find_next":
            if not d.find_text:
                res = Dialog(self, "Find").find()
                if not res:
                    return False
                d.find_text, d.find_case = res
            if not d.find_next(d.find_text, d.find_case):
                self.msg_box("Find", f"Cannot find \"{d.find_text}\"")
                return False
            self.say(f"Found \"{d.find_text}\"")
            return True
        if name == "replace":
            dlg = Dialog(self, "Replace")

            def step() -> None:
                pat, repl, case = dlg.input, dlg.second, dlg.case
                d.find_text, d.find_case = pat, case
                self._replace_one(pat, repl, case)

            dlg.on_field_enter = step
            res = dlg.replace()
            if not res:
                return False
            pat, repl, case, _ = res
            d.find_text, d.find_case = pat, case
            count = d.replace_all(pat, repl, case)
            self.msg_box("Replace", f"Replaced {count} occurrence(s).")
            return True
        if name == "goto":
            p = Dialog(self, "Go To Line").prompt("Line number:", str(d.row + 1))
            if p is None:
                return False
            try:
                n = int(p)
            except ValueError:
                self.msg_box("Error", "Enter a valid line number.")
                return False
            d.anchor = None
            d.row = max(0, min(n - 1, len(d.lines) - 1))
            d.col = 0
            d.clamp()
            return True
        if name == "colors":
            dlg = Dialog(self, "Colors")
            fg, bg = dlg.colors()
            if fg is not None:
                THEME.text_fg, THEME.text_bg = fg, bg
                self.say(f"Colors: {COLORS[fg]} on {COLORS[bg]}")
            return True
        if name == "tabs":
            p = Dialog(self, "Tab Stops").prompt("Tab width:", str(d.tab_size))
            if p is None:
                return False
            try:
                n = int(p)
                if 1 <= n <= 32:
                    d.tab_size = n
                    self.say(f"Tab width: {n}")
            except ValueError:
                pass
            return True
        if name == "keybar":
            self.keybar = not self.keybar
            self.say("Function key bar toggled")
            return True
        if name == "help":
            self.help = True
            return True
        if name == "about":
            self.msg_box("About vryx", ABOUT_TEXT, width=54, height=16)
            return True
        return False


# --------------------------------------------------------------------------- #
# Classic gray-box dialogs
# --------------------------------------------------------------------------- #

class Dialog:
    """Classic gray pull-down dialog with text fields, checkboxes and buttons."""

    def __init__(self, editor: Editor, title: str, width: int = 56, height: int = 9) -> None:
        self.ed = editor
        self.title = title
        self.base_w, self.base_h = width, height
        self.w = min(width, max(20, editor.screen.w - 4))
        self.h = min(height, max(8, editor.screen.h - 4))
        self.x = (editor.screen.w - self.w) // 2
        self.y = (editor.screen.h - self.h) // 2
        self.text = ""
        self.input = ""
        self.second = ""
        self.labels: list[tuple[str, str]] = []  # (caption, attribute name)
        self.buttons: list[tuple[str, str]] = []
        self.active = 0
        self.caret = 0
        self.sel_anchor: int | None = None
        self.case = False
        self.checkbox = False
        self.color_mode = False
        self.on_field_enter: callable | None = None
        self.cursor_pos: tuple[int, int] | None = None
        self.fg = LGRAY
        self.bg = BLUE
        self._result: str | None = None

    def size(self, h: int) -> None:
        self.base_h = h
        self.recenter()

    def recenter(self) -> None:
        s = self.ed.screen
        self.w = min(self.base_w, max(20, s.w - 4))
        self.h = min(self.base_h, max(8, s.h - 4))
        self.x = (s.w - self.w) // 2
        self.y = (s.h - self.h) // 2

    def label(self, text: str) -> None:
        self.text = text

    def set_buttons(self, *items: tuple[str, str]) -> None:
        self.buttons = list(items)

    def prompt(self, label: str, default: str = "") -> str | None:
        self.labels = [(label, "input")]
        self.input = default
        self.checkbox = False
        self.buttons = [("OK", "ok"), ("Cancel", "cancel")]
        self.size(8)
        self.ed.dialog = self
        res = self.run()
        return self.input if res == "ok" else None

    def find(self) -> tuple[str, bool] | None:
        self.labels = [("Find:", "input")]
        self.input = self.ed.doc.find_text
        self.case = self.ed.doc.find_case
        self.checkbox = True
        self.buttons = [("OK", "ok"), ("Cancel", "cancel")]
        self.size(9)
        self.ed.dialog = self
        res = self.run()
        return (self.input, self.case) if res == "ok" else None

    def replace(self) -> tuple[str, str, bool, str] | None:
        self.labels = [("Find:", "input"), ("Replace with:", "second")]
        self.input = self.ed.doc.find_text
        self.second = ""
        self.case = self.ed.doc.find_case
        self.checkbox = True
        self.buttons = [("All", "all"), ("Cancel", "cancel")]
        self.size(11)
        self.ed.dialog = self
        res = self.run()
        return (self.input, self.second, self.case, res) if res == "all" else None

    def colors(self) -> tuple[int | None, int | None]:
        self.color_mode = True
        self.labels = [("Foreground", "fg"), ("Background", "bg")]
        self.fg, self.bg = THEME.text_fg, THEME.text_bg
        self.buttons = [("OK", "ok"), ("Cancel", "cancel")]
        self.size(10)
        self.ed.dialog = self
        res = self.run()
        return (self.fg, self.bg) if res == "ok" else (None, None)

    def _total(self) -> int:
        return len(self.labels) + (1 if self.checkbox else 0) + len(self.buttons)

    def _focus(self, idx: int) -> None:
        self.active = idx % max(1, self._total())
        self.caret = 0
        self.sel_anchor = None
        if self.active < len(self.labels) and not self.color_mode:
            self.caret = len(getattr(self, self.labels[self.active][1]))

    def _sel_range(self) -> tuple[int, int]:
        if self.sel_anchor is None:
            return (self.caret, self.caret)
        return (min(self.sel_anchor, self.caret), max(self.sel_anchor, self.caret))

    def _selected(self) -> str:
        value = getattr(self, self.labels[self.active][1])
        a, b = self._sel_range()
        return value[a:b]

    def _delete_sel(self) -> str:
        a, b = self._sel_range()
        if a == b:
            self.sel_anchor = None
            return ""
        attr = self.labels[self.active][1]
        value = getattr(self, attr)
        removed = value[a:b]
        setattr(self, attr, value[:a] + value[b:])
        self.caret = a
        self.sel_anchor = None
        return removed

    def run(self) -> str | None:
        self._focus(0)
        self.ed.render()  # draw the dialog immediately, before waiting for input
        # Nested read loop; the outer main loop keeps calling render() -> self.render()
        while self.ed.dialog is self:
            k = self.ed.inp.read_key()
            self.ed._check_resize()
            self.handle(k)
            if self.ed.dialog is self:
                self.ed.render()
        return self._result

    def _mnemonic(self, k: Key) -> bool:
        ch = hot_char(k)
        if ch is None:
            return False
        for label, result in self.buttons:
            if ch == label[0].lower():
                self._close(result)
                return True
        return False

    def handle(self, k: Key) -> None:
        if k.name == "none" or key_is(k, "esc"):
            self._close("cancel")
            return
        n = len(self.labels)
        cb = 1 if self.checkbox else 0
        base = n + cb
        total = base + len(self.buttons)

        if key_is(k, "tab", SHIFT):
            self._focus(self.active - 1)
            return
        if key_is(k, "tab"):
            self._focus(self.active + 1)
            return
        if key_is(k, "enter"):
            if self.on_field_enter and not self.color_mode and self.active < n:
                self.on_field_enter()
                return
            if self.color_mode and self.active < n:
                self._focus(self.active + 1)
            elif self.active == n and self.checkbox:
                self.case = not self.case
            elif self.buttons:
                idx = max(0, min(len(self.buttons) - 1, self.active - base))
                self._close(self.buttons[idx][1])
            else:
                self._close("ok")
            return

        if alt_char(k) == "c":
            self.case = not self.case
            return

        # Checkbox and buttons: arrows move focus, Space toggles the checkbox
        if self.active >= base or (self.active == n and self.checkbox):
            if self._mnemonic(k):
                return
            if (self.active == n and self.checkbox
                    and k.name == "char" and not k.mods and k.ch == " "):
                self.case = not self.case
                return
            if key_is(k, "left") or key_is(k, "up"):
                self._focus(self.active - 1)
                return
            if key_is(k, "right") or key_is(k, "down"):
                self._focus(self.active + 1)
                return
            return
        if n == 0 and self._mnemonic(k):
            return

        _, attr = self.labels[self.active]
        if self.color_mode:
            if k.name in ("up", "down", "left", "right"):
                delta = 1 if k.name in ("right", "down") else -1
                setattr(self, attr, (getattr(self, attr) + delta) % 16)
            return

        s = getattr(self, attr)
        c = self.caret
        shift = bool(k.mods & SHIFT)
        ctrl = bool(k.mods & CTRL)

        # Copy / cut / paste
        if key_is(k, "c", CTRL) or key_is(k, "ins", CTRL):
            self.ed.clipboard = self._selected() or s
            return
        if key_is(k, "x", CTRL) or key_is(k, "del", SHIFT):
            sel = self._selected()
            if sel:
                self.ed.clipboard = self._delete_sel()
            else:
                self.ed.clipboard = s
                setattr(self, attr, "")
                self.caret = 0
                self.sel_anchor = None
            return
        if key_is(k, "v", CTRL) or key_is(k, "ins", SHIFT):
            self._delete_sel()
            s = getattr(self, attr)
            c = self.caret
            text = self.ed.clipboard
            setattr(self, attr, s[:c] + text + s[c:])
            self.caret = c + len(text)
            return
        if key_is(k, "a", CTRL):
            self.sel_anchor = 0
            self.caret = len(s)
            return

        # Selection-aware editing
        if key_is(k, "backspace"):
            if self._delete_sel():
                return
            if c > 0:
                setattr(self, attr, s[:c - 1] + s[c:])
                self.caret = c - 1
            return
        if key_is(k, "del"):
            if not self._delete_sel():
                setattr(self, attr, s[:c] + s[c + 1:])
            return

        # Caret movement (Shift extends the selection)
        if key_is(k, "up"):
            self._focus(self.active - 1)
            return
        if key_is(k, "down"):
            self._focus(self.active + 1)
            return
        if k.name in ("left", "right", "home", "end"):
            if not shift:
                self.sel_anchor = None
            elif self.sel_anchor is None:
                self.sel_anchor = self.caret
            if k.name == "home":
                self.caret = 0
            elif k.name == "end":
                self.caret = len(s)
            elif k.name == "left":
                if ctrl:
                    pos = c
                    while pos > 0 and not _is_word(s[pos - 1]):
                        pos -= 1
                    while pos > 0 and _is_word(s[pos - 1]):
                        pos -= 1
                    self.caret = pos
                else:
                    self.caret = max(0, c - 1)
            else:
                if ctrl:
                    pos = c
                    while pos < len(s) and _is_word(s[pos]):
                        pos += 1
                    while pos < len(s) and not _is_word(s[pos]):
                        pos += 1
                    self.caret = pos
                else:
                    self.caret = min(len(s), c + 1)
            return

        if k.name == "char" and not (k.mods & (CTRL | ALT)):
            self._delete_sel()
            s = getattr(self, attr)
            c = self.caret
            setattr(self, attr, s[:c] + k.ch + s[c:])
            self.caret = c + 1

    def _close(self, result: str) -> None:
        self._result = result
        self.ed.dialog = None
        self.ed.render()  # repaint area under dialog immediately

    def render(self) -> tuple[int, int] | None:
        s = self.ed.screen
        x, y, w, h = self.x, self.y, self.w, self.h
        s.box(x, y, w, h, THEME.border_fg, THEME.dialog_bg, double=True, shadow=True)
        s.put(x + 1, y + 1, " " + self.title + " ", THEME.hot_fg, THEME.hot_bg)
        inner_x = x + 3
        inner_w = max(4, w - 6)
        self.cursor_pos = None

        if self.text:
            for i, line in enumerate(self.text.split("\n")):
                s.put(inner_x, y + 3 + i, line[:inner_w], THEME.dialog_fg, THEME.dialog_bg)
        else:
            for idx, (caption, attr) in enumerate(self.labels):
                yy = y + 3 + idx * 2
                s.put(inner_x, yy, caption, THEME.dialog_fg, THEME.dialog_bg)
                if self.color_mode:
                    color = getattr(self, attr)
                    bx = inner_x + 14
                    fg = WHITE if attr == "fg" else THEME.dialog_fg
                    s.put(bx, yy, f" < {COLORS[color]:<12} > ", fg, color)
                    if self.active == idx:
                        s.put(bx - 1, yy, ">", THEME.hot_fg, THEME.hot_bg)
                        s.put(bx + 20, yy, "<", THEME.hot_fg, THEME.hot_bg)
                else:
                    value = getattr(self, attr)
                    max_len = inner_w - 1
                    scroll = max(0, len(value) - max_len)
                    if self.active == idx:
                        if self.caret < scroll:
                            scroll = self.caret
                        if self.caret - scroll >= max_len:
                            scroll = self.caret - max_len + 1
                        self.cursor_pos = (inner_x + self.caret - scroll, yy + 1)
                    field_y = yy + 1
                    s.put(inner_x, field_y, " " * inner_w, BLACK, WHITE)
                    a, b = self._sel_range() if self.active == idx else (0, 0)
                    lo, hi = max(scroll, a), min(scroll + max_len, b)
                    if lo < hi:
                        sx = inner_x + lo - scroll
                        s.put(inner_x, field_y, value[scroll:lo], BLACK, WHITE)
                        s.put(sx, field_y, value[lo:hi], THEME.sel_fg, THEME.sel_bg)
                        s.put(sx + hi - lo, field_y, value[hi:scroll + max_len], BLACK, WHITE)
                    else:
                        s.put(inner_x, field_y, value[scroll:scroll + max_len], BLACK, WHITE)
            if self.checkbox and not self.color_mode:
                opt = "[X]" if self.case else "[ ]"
                focused = self.active == len(self.labels)
                fg = THEME.hot_fg if focused else THEME.dialog_fg
                bg = THEME.hot_bg if focused else THEME.dialog_bg
                s.put(inner_x, y + h - 4, f" {opt} Match case  (Alt+C/Space) ", fg, bg)
            if self.color_mode:
                s.put(inner_x, y + h - 4, " Arrows: change color   Esc: cancel ", DGRAY, THEME.dialog_bg)

        # buttons
        n = len(self.labels) + (1 if self.checkbox else 0)
        total = sum(len(lbl) + 4 for lbl, _ in self.buttons)
        bx = x + max(2, (w - total) // 2)
        by = y + h - 2
        for idx, (label, _) in enumerate(self.buttons):
            active = self.active == n + idx or (n == 0 and self.active == 0 and idx == 0)
            fg = THEME.hot_fg if active else THEME.dialog_fg
            bg = THEME.hot_bg if active else THEME.dialog_bg
            s.put(bx, by, f" {label} ", fg, bg)
            bx += len(label) + 4
        return self.cursor_pos


def key_diagnostic() -> None:
    """Interactive key-sequence viewer for diagnosing terminal key bindings."""
    old = enter_terminal()
    s = Screen()
    inp = Input(sys.stdin.fileno())
    history: list[str] = []

    def draw() -> None:
        s.clear(LGRAY, BLUE)
        w, h = s.w, s.h
        bw, bh = min(76, w - 2), min(22, h - 2)
        x, y = (w - bw) // 2, (h - bh) // 2
        s.box(x, y, bw, bh, THEME.border_fg, THEME.text_bg, double=True, shadow=True)
        s.fill(x + 1, y + 1, bw - 2, 1, " ", THEME.hot_fg, THEME.hot_bg)
        s.put(x + 2, y + 1, " vryx - Key Diagnostic ", THEME.hot_fg, THEME.hot_bg)
        s.put(x + 2, y + 3, "Press Ctrl+Ins / Shift+Ins / Shift+Del / Shift+arrows", LGRAY, BLUE)
        s.put(x + 2, y + 4, "Esc or Ctrl+Q to exit", DGRAY, BLUE)
        s.put(x + 2, y + 6, "─" * (bw - 4), DGRAY, BLUE)
        for i, line in enumerate(history):
            if y + 7 + i < y + bh - 1:
                s.put(x + 2, y + 7 + i, line[:bw - 4], WHITE if i == 0 else LGRAY, BLUE)
        s.present(None)

    try:
        while True:
            draw()
            k = inp.read_key()
            if k.name == "none":
                break
            raw = bytes(inp.raw)
            mods = "+".join(name for bit, name in
                            ((SHIFT, "Shift"), (ALT, "Alt"), (CTRL, "Ctrl")) if k.mods & bit) or "-"
            vis = "".join(chr(c) if 32 <= c < 127 else f"\\x{c:02x}" for c in raw)
            line = f"{k.name:<9} {mods:<12} {' '.join(f'{c:02x}' for c in raw):<24} {vis}"
            history.insert(0, line)
            del history[12:]
            if key_is(k, "esc") or key_is(k, "q", CTRL):
                break
    finally:
        leave_terminal(old)


# --------------------------------------------------------------------------- #
# Midnight Commander integration
# --------------------------------------------------------------------------- #

MC_VRYX_EDITOR = 'export EDITOR="vryx"'
MC_PREV_MARK = "# vryx: previous EDITOR="
_MC_VRYX_RE = re.compile(r'^\s*(?:export\s+)?EDITOR\s*=\s*["\']?vryx["\']?\s*(?:#.*)?$')
_MC_EDITOR_RE = re.compile(r'^\s*(?:export\s+)?EDITOR\s*=\s*(.*)$')
_MC_PREV_RE = re.compile(r'^\s*#\s*vryx:\s*previous EDITOR=(.*)$')
_MC_KEY_RE = re.compile(r'^(\s*use_internal_edit\s*=\s*)([^#\s]*)(.*)$')
_MC_SECTION_RE = re.compile(r'^\s*\[([^\]]+)\]\s*$')


def _mc_home(home: str | None = None) -> str:
    return home if home is not None else os.path.expanduser("~")


def _mc_ini_path(home: str | None = None) -> str:
    h = _mc_home(home)
    for rel in (".config/mc/ini", ".mc/ini"):
        p = os.path.join(h, rel)
        if os.path.isfile(p):
            return p
    return os.path.join(h, ".config/mc/ini")


def _mc_profile_path(home: str | None = None) -> str:
    h = _mc_home(home)
    for rel in (".bashrc", ".profile"):
        p = os.path.join(h, rel)
        if os.path.isfile(p):
            return p
    return os.path.join(h, ".bashrc")


def _mc_display_path(path: str, home: str | None = None) -> str:
    h = _mc_home(home)
    if path == h:
        return "~"
    if path.startswith(h + os.sep):
        return "~" + path[len(h):]
    return path


def _mc_read_lines(path: str) -> tuple[list[str], str]:
    """Read lines preserving the file's EOL style (LF or CRLF)."""
    try:
        with open(path, "r", encoding="utf-8", errors="surrogateescape", newline="") as f:
            raw = f.read()
    except OSError:
        return [], "\n"
    eol = "\r\n" if "\r\n" in raw else "\n"
    norm = raw.replace("\r\n", "\n")
    lines = norm.split("\n")
    if norm.endswith("\n"):
        lines.pop()
    return lines, eol


def _mc_write_lines(path: str, lines: list[str], eol: str) -> None:
    """Atomically write lines, keeping the existing file mode and EOL style."""
    parent = os.path.dirname(path)
    os.makedirs(parent, exist_ok=True)
    mode = stat.S_IMODE(os.stat(path).st_mode) if os.path.exists(path) else None
    fd, tmp = tempfile.mkstemp(prefix=".vryx-", dir=parent)
    try:
        data = (eol.join(lines) + eol if lines else "").encode("utf-8", "surrogateescape")
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _mc_ini_use_internal_edit(path: str) -> int | None:
    """Return use_internal_edit from [Midnight-Commander], or None if absent."""
    lines, _ = _mc_read_lines(path)
    in_section, result = False, None
    for line in lines:
        m = _MC_SECTION_RE.match(line)
        if m:
            in_section = m.group(1).strip() == "Midnight-Commander"
            continue
        if in_section:
            m = _MC_KEY_RE.match(line)
            if m and m.group(2).strip() in ("0", "1"):
                result = int(m.group(2).strip())
    return result


def _mc_set_ini_use_internal_edit(path: str, value: int) -> bool:
    """Set use_internal_edit in [Midnight-Commander] without touching other lines."""
    lines, eol = _mc_read_lines(path)
    in_section, key_seen = False, False
    for line in lines:
        m = _MC_SECTION_RE.match(line)
        if m:
            in_section = m.group(1).strip() == "Midnight-Commander"
            continue
        if in_section and _MC_KEY_RE.match(line):
            key_seen = True
            break

    out: list[str] = []
    in_section, seen_section, inserted, changed = False, False, False, False
    for line in lines:
        m = _MC_SECTION_RE.match(line)
        if m:
            is_mc = m.group(1).strip() == "Midnight-Commander"
            out.append(line)
            if is_mc:
                in_section, seen_section = True, True
                if not key_seen and not inserted:
                    out.append(f"use_internal_edit={value}")
                    inserted, changed = True, True
            else:
                in_section = False
            continue
        if in_section:
            m = _MC_KEY_RE.match(line)
            if m:
                new = f"{m.group(1)}{value}{m.group(3)}"
                if new != line:
                    changed = True
                out.append(new)
                continue
        out.append(line)
    if not seen_section:
        if out and out[-1] != "":
            out.append("")
        out.append("[Midnight-Commander]")
        out.append(f"use_internal_edit={value}")
        changed = True
    if changed:
        _mc_write_lines(path, out, eol)
    return changed


def _mc_profile_has_vryx(path: str) -> bool:
    lines, _ = _mc_read_lines(path)
    return any(_MC_VRYX_RE.match(line) for line in lines)


def _mc_active_editors(lines: list[str]) -> list[int]:
    return [i for i, line in enumerate(lines)
            if _MC_EDITOR_RE.match(line) and not _MC_VRYX_RE.match(line)]


def _mc_saved_prev_editor(lines: list[str]) -> str | None:
    for line in lines:
        m = _MC_PREV_RE.match(line)
        if m:
            return m.group(1).strip()
    return None


def _mc_profile_enable_vryx(path: str) -> None:
    """Append export EDITOR="vryx" last so it wins, remembering any previous value."""
    lines, eol = _mc_read_lines(path)
    if any(_MC_VRYX_RE.match(line) for line in lines):
        return
    if _mc_saved_prev_editor(lines) is None:
        active = _mc_active_editors(lines)
        if active:
            rhs = _MC_EDITOR_RE.match(lines[active[-1]]).group(1).strip()
            lines.append(f"{MC_PREV_MARK}{rhs}")
    lines.append(MC_VRYX_EDITOR)
    _mc_write_lines(path, lines, eol)


def _mc_profile_disable_vryx(path: str) -> None:
    """Remove our EDITOR line and restore the previous value if needed."""
    lines, eol = _mc_read_lines(path)
    prev = _mc_saved_prev_editor(lines)
    kept = [line for line in lines
            if not _MC_VRYX_RE.match(line) and not _MC_PREV_RE.match(line)]
    if kept == lines and prev is None:
        return
    if prev and not _mc_active_editors(kept):
        kept.append(f"export EDITOR={prev}")
    _mc_write_lines(path, kept, eol)


def setup_mc(enable: bool, home: str | None = None) -> None:
    """Set up or tear down vryx as Midnight Commander's external editor."""
    if shutil.which("mc") is None:
        print("Midnight Commander is not installed on your system.")
        return
    if shutil.which("vryx") is None:
        print("vryx is not in PATH; MC may not find it.")

    h = _mc_home(home)
    ini = _mc_ini_path(h)
    candidates = [os.path.join(h, ".bashrc"), os.path.join(h, ".profile")]
    vryx_profiles = [p for p in candidates if _mc_profile_has_vryx(p)]
    profile = vryx_profiles[0] if vryx_profiles else _mc_profile_path(h)

    ini_external = _mc_ini_use_internal_edit(ini) == 0
    has_vryx_editor = bool(vryx_profiles)

    if enable:
        if ini_external and has_vryx_editor:
            print("vryx is already set as the editor for Midnight Commander.")
            return
        _mc_set_ini_use_internal_edit(ini, 0)
        _mc_profile_enable_vryx(profile)
        print("vryx has been set as the editor for Midnight Commander; thank you for your choice.")
        print(f"Restart your shell or run: source {_mc_display_path(profile, h)}")
    else:
        if not ini_external and not has_vryx_editor:
            print("vryx is not used as an editor for Midnight Commander on your system.")
            return
        if os.path.exists(ini):
            _mc_set_ini_use_internal_edit(ini, 1)
        for p in vryx_profiles or [profile]:
            _mc_profile_disable_vryx(p)
        print("vryx has been removed as the editor for Midnight Commander. Default editor restored.")
        print(f"Restart your shell or run: source {_mc_display_path(profile, h)}")


def main() -> None:
    argv = sys.argv[1:]
    if argv and argv[0] in ("--version", "-V"):
        print(f"vryx {__version__}")
        return
    if argv and argv[0] in ("--help", "-h"):
        print(USAGE, end="")
        return
    if argv and argv[0] == "--keys":
        key_diagnostic()
        return
    if argv and argv[0] in ("--setupmc-on", "--setupmc-off"):
        setup_mc(argv[0] == "--setupmc-on")
        return
    path = None
    if argv and not argv[0].startswith("-"):
        path = argv[0]
    try:
        Editor(path).run()
    except KeyboardInterrupt:
        # Ctrl+C during a long load/encode must exit cleanly (e.g. back to MC)
        sys.exit(0)


if __name__ == "__main__":
    main()
