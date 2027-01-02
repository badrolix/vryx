"""Headless self-test for vryx: key parser, document model, dialogs, rendering."""
import contextlib
import importlib.util
import os
import sys
from contextlib import contextmanager

try:
    import tomllib
except ImportError:  # Python < 3.11
    tomllib = None

spec = importlib.util.spec_from_file_location("vryx", os.path.join(os.path.dirname(__file__), "vryx.py"))
v = importlib.util.module_from_spec(spec)
spec.loader.exec_module(v)


@contextmanager
def _argv(args):
    old = sys.argv
    sys.argv = ["vryx"] + args
    try:
        yield
    finally:
        sys.argv = old


def keys(data):
    inp = v.Input(0)
    inp.buf = data
    out = []
    while inp.buf:
        k = inp.read_key()
        if k.name == "none":
            break
        out.append(k)
    return out


expect = [
    (b"\x1b[27;5;2~", v.Key("ins", v.CTRL)),
    (b"\x1b[27;2;2~", v.Key("ins", v.SHIFT)),
    (b"\x1b[27;2;3~", v.Key("del", v.SHIFT)),
    (b"\x1b[2;5~", v.Key("ins", v.CTRL)),       # Windows Terminal Ctrl+Ins
    (b"\x1b[2;2~", v.Key("ins", v.SHIFT)),      # Windows Terminal Shift+Ins
    (b"\x1b[3;2~", v.Key("del", v.SHIFT)),      # Windows Terminal Shift+Del
    (b"\x1b[2~", v.Key("ins")),
    (b"\x1b[3~", v.Key("del")),
    (b"\x1b[1;2C", v.Key("right", v.SHIFT)),
    (b"\x1b[1;2D", v.Key("left", v.SHIFT)),
    (b"\x1b[C", v.Key("right")),
    (b"\x01", v.Key("a", v.CTRL)),
    (b"\x1a", v.Key("z", v.CTRL)),
    (b"\x1b[21~", v.Key("f10")),
    (b"\x1bOP", v.Key("f1")),
    (b"\x1b[15~", v.Key("f5")),
    (b"\x1bf", v.Key("char", v.ALT, "f")),
    (b"\r", v.Key("enter")),
    (b"\x7f", v.Key("backspace")),
]
for raw, exp in expect:
    got = keys(raw)
    assert got and got[0] == exp, (raw, got[:1], exp)

k = keys("привет".encode())
assert "".join(x.ch for x in k) == "привет", k

# Hotkeys must be layout-independent: Russian ЙЦУКЕН -> QWERTY for Alt and mnemonics
for ch, letter in (("а", "f"), ("у", "e"), ("ы", "s"), ("щ", "o"), ("р", "h"),
                   ("А", "f"), ("С", "c"), ("М", "v")):
    assert v.alt_char(v.Key("char", v.ALT, ch)) == letter, (ch, letter)
    assert v.hot_char(v.Key("char", 0, ch)) == letter, (ch, letter)
assert v.alt_char(k[0]) is None and v.hot_char(v.Key("char", 0, "ё")) is None

k = keys(b"\x1b[200~abc\x1b[201~")
assert [x.name for x in k] == ["paste_start", "char", "char", "char", "paste_end"], k
print("parser OK")

# VGA palette -> ANSI SGR mapping (classic light gray on blue, not red)
assert v.sgr(v.LGRAY, v.BLUE) == "\x1b[37;44m", v.sgr(v.LGRAY, v.BLUE)
assert v.sgr(v.WHITE, v.LBLUE) == "\x1b[97;104m", v.sgr(v.WHITE, v.LBLUE)
assert v.sgr(v.BLACK, v.LGRAY) == "\x1b[30;47m", v.sgr(v.BLACK, v.LGRAY)
print("palette OK")

real_write = os.write
os.write = lambda fd, data: len(data)


def make_editor(text=""):
    ed = v.Editor.__new__(v.Editor)
    ed.doc = v.Document(text=text)
    ed.screen = v.Screen()
    ed.inp = v.Input(0)
    ed.clipboard = ""
    ed.top = ed.left = 0
    ed.menu = None
    ed.item = 0
    ed.dialog = None
    ed.help = False
    ed.keybar = True
    ed.message = ""
    ed.running = True
    ed.resized = False
    return ed


ed = make_editor("alpha\nbeta\ngamma")
ed.render()
assert ed.doc.lines == ["alpha", "beta", "gamma"]
ed._editor_key(v.Key("right"))
for _ in range(3):
    ed._editor_key(v.Key("right", v.SHIFT))
assert ed.doc.selected_text() == "lph", ed.doc.selected_text()
# Selected characters must stay visible with selection attributes
ed.render()
assert "".join(ed.screen.chars[1][1:4]) == "lph", ed.screen.chars[1][:6]
assert all(ed.screen.attrs[1][x] == (v.THEME.sel_fg, v.THEME.sel_bg) for x in (1, 2, 3))
assert ed.screen.attrs[1][0] == (v.THEME.text_fg, v.THEME.text_bg)
ed._editor_key(v.Key("ins", v.CTRL))
assert ed.clipboard == "lph"
ed._editor_key(v.Key("del", v.SHIFT))
assert ed.doc.lines == ["aa", "beta", "gamma"], ed.doc.lines
assert ed.clipboard == "lph"
ed._editor_key(v.Key("ins", v.SHIFT))
assert ed.doc.lines == ["alpha", "beta", "gamma"], ed.doc.lines
ed._editor_key(v.Key("a", v.CTRL))
assert ed.doc.selected_text() == "alpha\nbeta\ngamma"
ed._editor_key(v.Key("ins", v.CTRL))
assert ed.clipboard == "alpha\nbeta\ngamma"
ed._editor_key(v.Key("z", v.CTRL))
assert ed.doc.dirty
print("editor keys OK")

# Alt+F opens File menu
ed._editor_key(v.Key("char", v.ALT, "f"))
assert ed.menu == 0, ed.menu
ed._menu_key(v.Key("esc"))
assert ed.menu is None
ed.menu = 0
ed.render()
ed._menu_key(v.Key("down"))
ed._menu_key(v.Key("down"))
ed.inp.buf = b"t.txt\r"
ed._menu_key(v.Key("enter"))
assert ed.doc.path == "t.txt" and not ed.doc.dirty, (ed.doc.path, ed.doc.dirty)
assert os.path.exists("t.txt")
os.remove("t.txt")
print("menu/dialog/save OK")

ed.inp.buf = b"beta\r"
ed.action("find")
assert (ed.doc.row, ed.doc.col) == (1, 4), (ed.doc.row, ed.doc.col)
ed.inp.buf = b"\tBETA\t\t\r"
ed.action("replace")
assert "BETA" in ed.doc.lines[1], ed.doc.lines
print("find/replace OK")

p = "/tmp/opencode/cp866.txt"
os.makedirs("/tmp/opencode", exist_ok=True)
with open(p, "wb") as f:
    f.write("Привет".encode("cp866") + b"\r\n" + "Мир".encode("cp866") + b"\r\n")
d = v.Document()
d.load(p)
assert d.encoding == "cp866" and d.newline == "\r\n"
assert d.lines == ["Привет", "Мир"], d.lines
d.save("/tmp/opencode/cp866_out.txt")
with open("/tmp/opencode/cp866_out.txt", "rb") as f:
    assert f.read() == "Привет\r\nМир\r\n".encode("cp866")
print("cp866 OK")

ed.inp.buf = b"\x1b[C\r\t\r"
ed.action("colors")
assert v.THEME.text_fg == (v.LGRAY + 1) % 16
ed.help = True
ed.render()
hw, hh = min(74, ed.screen.w - 4), min(24, ed.screen.h - 2)
hx, hy = (ed.screen.w - hw) // 2, (ed.screen.h - hh) // 2
assert ed.screen.attrs[hy][hx] == (v.THEME.border_fg, v.THEME.dialog_bg), "help border not gray"
assert ed.screen.attrs[hy + 1][hx + 3] == (v.THEME.hot_fg, v.THEME.hot_bg), "help title wrong"
assert ed.screen.attrs[hy + 3][hx + 4] == (v.THEME.dialog_fg, v.THEME.dialog_bg), \
    "help body not gray"
ed.help = False
ed.inp.buf = b"\r"
ed.action("about")
# Dialog body must be filled with dialog_bg (not show editor through it)
d = v.Dialog(ed, "Fill test")
d.label("Dialog fill test")
d.set_buttons(("OK", "ok"))
ed.dialog = d
ed.render()
assert ed.screen.attrs[d.y + 3][d.x + 2] == (v.THEME.dialog_fg, v.THEME.dialog_bg), \
    ed.screen.attrs[d.y + 3][d.x + 2]
assert ed.screen.attrs[d.y + 1][d.x + d.w] == (v.BLACK, v.BLACK), "shadow missing"
ed.dialog = None
print("overlays OK")

# Exit with unsaved changes: confirm dialog with mnemonic N
ed.doc.dirty = True
ed.inp.buf = b"c"
ed._editor_key(v.Key("q", v.CTRL))
assert ed.running, "Cancel should abort exit"
ed.inp.buf = b"n"
ed._editor_key(v.Key("q", v.CTRL))
assert not ed.running, "No should exit without saving"
print("exit confirmation OK")

# Regression: launching with a nonexistent file must create a new buffer, not fail
new_path = "/tmp/opencode/vryx_new_file.txt"
if os.path.exists(new_path):
    os.remove(new_path)
ed2 = v.Editor(new_path)
assert ed2.doc.path == new_path and ed2.doc.lines == [""] and not ed2.doc.dirty
ed2.doc.insert_text("hello")
assert ed2.action("save") is True
with open(new_path, "r", encoding="utf-8") as f:
    assert f.read() == "hello\n"
os.remove(new_path)
print("new file on launch OK")

# Regression: menu navigation skips separators
for m_idx, (_, _, items) in enumerate(v.MENUS):
    selectable = [i for i, (label, _, _, _) in enumerate(items) if label]
    ed.menu = m_idx
    ed.item = selectable[0]
    visited = []
    for _ in range(len(selectable)):
        assert ed.item in selectable, (m_idx, ed.item)
        visited.append(ed.item)
        ed._step_menu(1)
    assert visited == selectable and ed.item == selectable[0], (m_idx, visited)
    for _ in range(len(selectable)):
        ed._step_menu(-1)
        assert ed.item in selectable, (m_idx, ed.item)
ed._open_menu(0)
ed.item = 3  # Save As...
ed._step_menu(1)
assert ed.item == 4, ed.item  # Reload
ed._step_menu(1)
assert ed.item == 6, ed.item  # Exit (separator at 5 skipped)
print("menu separators OK")

# Regression: dialogs must repaint on every key, so Tab/arrows visibly move focus
captured = bytearray()
os.write = lambda fd, data: (captured.extend(data), len(data))[1]
d = v.Dialog(ed, "Nav test")
d.labels = [("Name:", "input")]
d.input = "abc"
d.set_buttons(("OK", "ok"), ("Cancel", "cancel"))
ed.dialog = d
ed.inp.buf = b"\t\t\x1b"
assert d.run() == "cancel"
out = bytes(captured)
assert b"\x1b[97;44m OK " in out, "OK button never highlighted"
assert b"\x1b[97;44m Cancel " in out, "Cancel button never highlighted"
assert b"\x1b[30;47m OK " in out, "OK button never unhighlighted"
os.write = lambda fd, data: len(data)

d = v.Dialog(ed, "Replace")
d.labels = [("Find:", "input"), ("Replace with:", "second")]
d.buttons = [("All", "ok"), ("Cancel", "cancel")]
ed.dialog = d
d.handle(v.Key("down"))
assert d.active == 1
d.handle(v.Key("up"))
assert d.active == 0
d.active = 2
d.handle(v.Key("left"))
assert d.active == 1
ed.dialog = None
print("dialog navigation OK")

# Regression: text fields show a hardware caret and support caret editing
captured = bytearray()
os.write = lambda fd, data: (captured.extend(data), len(data))[1]
d = v.Dialog(ed, "Save As")
d.labels = [("File name:", "input")]
d.input = "textfile.txt"
d.set_buttons(("OK", "ok"), ("Cancel", "cancel"))
ed.dialog = d
ed.inp.buf = b"\r"
d.run()
assert d.cursor_pos == (d.x + 3 + len("textfile.txt"), d.y + 4), d.cursor_pos
d.input = "textfile.txt"
d.labels = [("File name:", "input")]
d.set_buttons(("OK", "ok"), ("Cancel", "cancel"))
ed.dialog = d
ed.render()
assert b"\x1b[" + str(d.cursor_pos[1] + 1).encode() + b";" + \
       str(d.cursor_pos[0] + 1).encode() + b"H\x1b[?25h" in captured, "caret not shown"
d.handle(v.Key("left"))
assert d.caret == len("textfile.txt") - 1
d.handle(v.Key("char", 0, "X"))
assert d.input == "textfile.txXt" and d.caret == 12, (d.input, d.caret)
d.handle(v.Key("backspace"))
assert d.input == "textfile.txt"
ed.dialog = None
print("dialog caret OK")

# Regression: Tab reaches Match case, Space toggles it, Replace field 2 is not overwritten
d = v.Dialog(ed, "Replace")
d.labels = [("Find:", "input"), ("Replace with:", "second")]
d.input, d.second = "old", "replacement value"
d.checkbox = True
d.case = False
d.h = 11
d.set_buttons(("All", "ok"), ("Cancel", "cancel"))
ed.dialog = d
# Walk the focus chain explicitly
d.active = 0
d.caret = 0
d.handle(v.Key("tab"))
assert d.active == 1, d.active
d.handle(v.Key("tab"))
assert d.active == 2, d.active  # checkbox
d.handle(v.Key("char", 0, " "))
assert d.case is True
d.handle(v.Key("tab"))
assert d.active == 3, d.active  # All button
ed.render()
checkbox_y = d.y + d.h - 4
field2_y = d.y + 3 + 1 * 2 + 1
assert checkbox_y > field2_y, (checkbox_y, field2_y)
assert "".join(ed.screen.chars[field2_y][d.x + 3:d.x + 3 + len("replacement value")]) == \
    "replacement value"
assert "".join(ed.screen.chars[checkbox_y][d.x + 3:d.x + 8]) == " [X] "
ed.dialog = None
print("dialog checkbox/replace layout OK")

# Regression: vertical scrollbar appears only when the document exceeds the viewport
ed.menu = None
ed.doc.lines = ["line"] * 5
ed.top = 0
ed.render()
assert not any("▲" in row or "│" in row for row in ed.screen.chars), "scrollbar on short file"
assert not any(ed.screen.under[y][x]
               for y in range(1, ed.screen.h - 1) for x in range(ed.screen.w)), \
    "underline leaked into text area"
ed.doc.lines = [f"line {i}" for i in range(60)]
ed.top = 0
ed.render()
sb_x = ed.screen.w - 1
assert ed.screen.chars[1][sb_x] == "▲"
assert ed.screen.chars[ed.screen.h - 2][sb_x] == "▼"
assert any(ed.screen.chars[y][sb_x] == "█" for y in range(2, ed.screen.h - 2))
assert any(ed.screen.chars[y][sb_x] == "│" for y in range(2, ed.screen.h - 2))
thumb_top = next(y for y in range(2, ed.screen.h - 2)
                 if ed.screen.chars[y][sb_x] == "█")
ed.doc.row = 45
ed.top = 40
ed.render()
thumb_down = next(y for y in range(2, ed.screen.h - 2)
                  if ed.screen.chars[y][sb_x] == "█")
assert thumb_down > thumb_top, (thumb_top, thumb_down)
assert ed.screen.chars[2][0:5] == ["l", "i", "n", "e", " "], "text clipped wrong"

# Regression: menu bar and pull-down items underline their hot keys
ed.menu = None
ed.render()
x = 1
for name, hot, _ in v.MENUS:
    underlined = [ed.screen.chars[0][xx] for xx in range(x, x + len(name) + 2)
                  if ed.screen.under[0][xx]]
    assert underlined == [hot.upper()], (name, underlined)
    x += len(name) + 2
for m_idx, (name, _, items) in enumerate(v.MENUS):
    ed._open_menu(m_idx)
    ed.render()
    mx = 1 + sum(len(v.MENUS[j][0]) + 2 for j in range(m_idx)) + 3
    for idx, (label, _, _, hot) in enumerate(items):
        if not label:
            continue
        yy = 2 + idx
        ul = [ed.screen.chars[yy][xx] for xx in range(mx, mx + len(label))
              if ed.screen.under[yy][xx]]
        assert len(ul) == 1 and ul[0].upper() == hot.upper(), (name, label, ul, hot)
# plain lowercase mnemonic activates the underlined item (Options -> Function Key Bar)
before = ed.keybar
ed._open_menu(3)
ed._menu_key(v.Key("char", 0, "f"))
assert ed.menu is None and ed.keybar == (not before), (ed.menu, ed.keybar)
print("scrollbar and menu hotkeys OK")

# Regression: case-sensitive Replace must report the number of replacements
doc = v.Document()
doc.lines = ["xtx xtx", "XTX xtx", "xtx"]
assert doc.replace_all("xtx", "txt", case=True) == 4
assert doc.lines == ["txt txt", "XTX txt", "txt"], doc.lines
assert doc.dirty
doc.lines[1] = "XTX"
assert doc.replace_all("xtx", "txt", case=True) == 0
assert doc.replace_all("xtx", "TXT", case=False) == 1
assert doc.lines == ["txt txt", "TXT", "txt"], doc.lines

# Regression: Del and Shift+Ins work inside dialog input fields
d = v.Dialog(ed, "Save As")
d.labels = [("File name:", "input")]
d.input = "abcdef.txt"
d.set_buttons(("OK", "ok"), ("Cancel", "cancel"))
ed.dialog = d
d._focus(0)
d.caret = 1
d.handle(v.Key("del"))
assert d.input == "acdef.txt" and d.caret == 1, (d.input, d.caret)
ed.clipboard = "XY"
d.handle(v.Key("ins", v.SHIFT))
assert d.input == "aXYcdef.txt" and d.caret == 3, (d.input, d.caret)
ed.dialog = None
print("case replace and Del/Paste in dialog OK")

# Regression: resize updates screen size and recenters open dialogs (both ways)
d = v.Dialog(ed, "Resize test")
d.size(9)
ed.dialog = d
ed.screen.w, ed.screen.h = 100, 40
d.recenter()
assert (d.x, d.y) == (22, 15), (d.x, d.y)
ed.screen.w, ed.screen.h = 50, 20
d.recenter()
assert (d.w, d.h, d.x, d.y) == (46, 9, 2, 5), (d.w, d.h, d.x, d.y)
ed.screen.w, ed.screen.h = 100, 40
d.recenter()
assert (d.w, d.h) == (56, 9) and (d.x, d.y) == (22, 15), (d.w, d.h, d.x, d.y)
ed.dialog = None
ed.screen.resize()
# _check_resize must redraw immediately when terminal size changes (no key needed)
captured = bytearray()
os.write = lambda fd, data: (captured.extend(data), len(data))[1]
real_gts = v.shutil.get_terminal_size
v.shutil.get_terminal_size = lambda default=(80, 25): os.terminal_size((100, 35))
assert ed._check_resize() is True
assert (ed.screen.w, ed.screen.h) == (100, 35)
assert len(captured) > 500, "resize did not repaint"
assert ed._check_resize() is False
v.shutil.get_terminal_size = real_gts
os.write = lambda fd, data: len(data)
ed.screen.resize()
print("resize OK")

# Encoding round-trip: UTF-8, CP866, CP1251 preserving CRLF and Cyrillic
for enc, text in (("utf-8", "Привет, мир!\nВторая строка"),
                  ("cp866", "Привет, мир!\nВторая строка"),
                  ("cp1251", "Привет, мир!\nВторая строка")):
    path = f"/tmp/opencode/enc_{enc}.txt"
    with open(path, "wb") as f:
        f.write((text + "\r\n").encode(enc))
    doc = v.Document()
    assert doc.load(path) is None
    assert (doc.encoding, doc.newline, doc.lines) == (enc, "\r\n", text.split("\n")), \
        (enc, doc.encoding, doc.newline, doc.lines)
    doc.lines[0] += "!"
    assert doc.save(path) is None
    edited = text.split("\n")
    edited[0] += "!"
    with open(path, "rb") as f:
        assert f.read() == ("\r\n".join(edited) + "\r\n").encode(enc), enc
    os.remove(path)
print("encoding round-trip OK")

# Regression: Ctrl+Left / Ctrl+Right jump by words in the main document
doc = v.Document()
doc.lines = ["foo bar_baz  qux", "second line"]
doc.row, doc.col = 0, 0
doc.word_right()
assert (doc.row, doc.col) == (0, 4), (doc.row, doc.col)
doc.word_right()
assert (doc.row, doc.col) == (0, 13), (doc.row, doc.col)
doc.word_right()
assert (doc.row, doc.col) == (1, 0), (doc.row, doc.col)
doc.word_left()
assert (doc.row, doc.col) == (0, 13), (doc.row, doc.col)
doc.word_left()
assert (doc.row, doc.col) == (0, 4), (doc.row, doc.col)
doc.word_left()
assert (doc.row, doc.col) == (0, 0), (doc.row, doc.col)
# Ctrl+Shift+Right extends the selection
doc.col = 0
doc.anchor = None
ed.doc.lines = ["alpha beta gamma"]
ed.doc.row = ed.doc.col = 0
ed.doc.anchor = None
ed._editor_key(v.Key("right", v.CTRL | v.SHIFT))
assert ed.doc.selected_text() == "alpha ", ed.doc.selected_text()
assert (ed.doc.row, ed.doc.col) == (0, 6)
print("word jump OK")

# Regression: dialog fields support Shift+arrow selection, copy/paste, highlight
d = v.Dialog(ed, "Replace")
d.labels = [("Find:", "input"), ("Replace with:", "second")]
d.input, d.second = "old text", ""
d.checkbox = True
d.size(11)
d.set_buttons(("All", "ok"), ("Cancel", "cancel"))
ed.dialog = d
d._focus(0)
for _ in range(3):
    d.handle(v.Key("left", v.SHIFT))
assert (d.caret, d.sel_anchor) == (5, 8), (d.caret, d.sel_anchor)
assert d._selected() == "ext", d._selected()
ed.render()
sel_y = d.y + 4
sel_x = d.x + 3 + 5
assert "".join(ed.screen.chars[sel_y][sel_x:sel_x + 3]) == "ext"
assert all(ed.screen.attrs[sel_y][x] == (v.THEME.sel_fg, v.THEME.sel_bg)
           for x in range(sel_x, sel_x + 3)), "selection not highlighted"
d.handle(v.Key("ins", v.CTRL))       # Ctrl+Ins copies selection
assert ed.clipboard == "ext", ed.clipboard
d.handle(v.Key("tab"))               # move to "Replace with:"
d.handle(v.Key("ins", v.SHIFT))      # Shift+Ins pastes
assert d.second == "ext", d.second
d.handle(v.Key("char", 0, "a"))
assert d.second == "exta", d.second
d.handle(v.Key("a", v.CTRL))         # Ctrl+A selects whole field
assert d._selected() == "exta"
d.handle(v.Key("del"))               # Del removes selection
assert d.second == "" and d.caret == 0
d.input = "hello world"
d._focus(0)
d.handle(v.Key("left", v.CTRL | v.SHIFT))  # Ctrl+Shift+Left selects a word
assert d._selected() == "world", d._selected()
d.handle(v.Key("x", v.CTRL))         # Ctrl+X cuts selection
assert d.input == "hello " and ed.clipboard == "world"
ed.dialog = None
print("dialog selection OK")

# Regression: Replace dialog distinguishes Enter (one replacement, dialog stays)
# from the All button (replace everything and close)
ed = make_editor("foo bar foo baz foo")
ed.doc.find_text = ""
ed.doc.find_case = False
# "foo" in Find:, Tab, "X" in Replace with:, Enter twice (step), Tab Tab to All, Enter,
# Enter to close the "Replaced N occurrence(s)" message box
ed.inp.buf = b"foo\tX\r\r\t\t\r\r"
assert ed.action("replace") is True
assert ed.doc.lines == ["X bar X baz X"], ed.doc.lines
assert ed.dialog is None
assert (ed.doc.find_text, ed.doc.find_case) == ("foo", False)

# Every Enter replaces exactly one occurrence and selects the next match
ed = make_editor("a a a")
ed.doc.find_text = ""
ed._replace_one("a", "b", False)
assert ed.doc.lines == ["b a a"] and ed.doc.selected_text() == "a"
ed._replace_one("a", "b", False)
assert ed.doc.lines == ["b b a"] and ed.doc.selected_text() == "a"
ed._replace_one("a", "b", False)
assert ed.doc.lines == ["b b b"] and ed.doc.selection() is None
assert "no more matches" in ed.message
assert ed._replace_one("a", "b", False) is False
assert 'Cannot find "a"' in ed.message
assert ed._replace_one("", "b", False) is False
assert 'Enter text in "Find:" first.' in ed.message

# Case-sensitive step replace skips differently cased matches
ed = make_editor("Foo foo FOO")
ed.doc.find_text = ""
ed._replace_one("foo", "bar", True)
assert ed.doc.lines == ["Foo bar FOO"] and ed.doc.selection() is None
assert ed._replace_one("foo", "bar", True) is False

# Focus on All button / mnemonic closes; Enter in a field calls on_field_enter
d = v.Dialog(ed, "Replace")
d.labels = [("Find:", "input"), ("Replace with:", "second")]
d.input, d.second = "foo", "bar"
d.checkbox = True
d.buttons = [("All", "all"), ("Cancel", "cancel")]
calls = []
d.on_field_enter = lambda: calls.append((d.input, d.second, d.case))
ed.dialog = d
d.handle(v.Key("enter"))
assert ed.dialog is d and calls == [("foo", "bar", False)], (ed.dialog, calls)
d.handle(v.Key("tab"))           # Replace with:
d.handle(v.Key("enter"))
assert len(calls) == 2 and calls[1][1] == "bar", calls
d.handle(v.Key("tab", v.SHIFT))  # back to Find:
d.handle(v.Key("end"))
d.handle(v.Key("char", 0, "!"))
d.handle(v.Key("enter"))
assert len(calls) == 3 and calls[2][0] == "foo!", calls
d._focus(2)  # Match case checkbox
d.handle(v.Key("enter"))
assert d.case is True and len(calls) == 3
d._focus(3)  # All button
d.handle(v.Key("enter"))
assert ed.dialog is None and d._result == "all"
ed.dialog = None
print("replace step vs All OK")

# Regression: Alt+F/E/S/O/H, menu mnemonics and dialog mnemonics work in Russian layout
ed = make_editor("alpha\nbeta\ngamma")
for ch, idx in (("а", 0), ("у", 1), ("ы", 2), ("щ", 3), ("р", 4)):
    ed.menu = None
    ed._editor_key(v.Key("char", v.ALT, ch))
    assert ed.menu == idx, (ch, ed.menu, idx)
ed.menu = None
ed.doc.row, ed.doc.col, ed.doc.anchor = 0, 4, (0, 1)
ed._editor_key(v.Key("char", v.ALT, "с"))  # Alt+С -> copy fallback
assert ed.clipboard == "lph" and ed.doc.selected_text() == "lph"
# Plain Cyrillic letter in an open menu triggers the underlined mnemonic
ed.menu = 2  # Search
ed.item = 0
ed.doc.row = 0
ed.inp.buf = b"\x012\r"                   # Ctrl+A in prompt, then "2", Enter
ed._menu_key(v.Key("char", 0, "п"))       # п == physical G -> Go To Line
assert (ed.menu, ed.doc.row) == (None, 1), (ed.menu, ed.doc.row)
# Plain Cyrillic letters still type normally into dialog fields
d = v.Dialog(ed, "Layout test")
d.labels = [("Find:", "input")]
d.input = ""
d.checkbox = True
d.set_buttons(("All", "all"), ("Cancel", "cancel"))
ed.dialog = d
d._focus(0)
d.handle(v.Key("char", 0, "п"))
assert d.input == "п", d.input
d.handle(v.Key("char", v.ALT, "с"))       # Alt+С toggles Match case
assert d.case is True
d._focus(3)                               # All button
d.handle(v.Key("char", 0, "ф"))           # ф == physical A -> All mnemonic
assert ed.dialog is None and d._result == "all"
print("keyboard layout OK")

# Regression: About vryx shows the full credits without clipping or overlapping OK
ed = make_editor()
lines = v.ABOUT_TEXT.split("\n")
assert len(lines) == 10 and all(not line.endswith(" ") for line in lines)
assert lines[0] == f"vryx {v.__version__} © 2026 Badrudin Magomedov"
assert lines[7] == "       Coding: Bender Pickle, Engineer"
assert lines[9] == " Chief Tester: Terminus Dipp, PhD"
assert len({line.index(":") for line in lines[6:]}) == 1, "credits not aligned"
d = v.Dialog(ed, "About vryx", 54, 16)
d.label(v.ABOUT_TEXT)
d.set_buttons(("OK", "ok"))
ed.dialog = d
ed.render()
for i, line in enumerate(lines):
    if line:
        yy = d.y + 3 + i
        assert "".join(ed.screen.chars[yy][d.x + 3:d.x + 3 + len(line)]) == line, \
            (i, "".join(ed.screen.chars[yy][d.x + 3:d.x + 3 + len(line)]))
assert d.y + 3 + len(lines) < d.y + d.h - 2, "About text overlaps OK button"
ed.inp.buf = b"\r"
ed.action("about")
assert ed.dialog is None
print("about dialog OK")

# CLI: --version / --help work without entering the terminal
import io

root = os.path.dirname(__file__)
for flag in ("--version", "-V"):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), _argv([flag]):
        v.main()
    assert out.getvalue().strip() == f"vryx {v.__version__}", out.getvalue()
for flag in ("--help", "-h"):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), _argv([flag]):
        v.main()
    assert "Usage: vryx" in out.getvalue() and "--keys" in out.getvalue()
if tomllib is not None:
    with open(os.path.join(root, "pyproject.toml"), "rb") as f:
        meta = tomllib.load(f)
    assert meta["project"]["name"] == "vryx"
    assert meta["project"]["version"] == v.__version__
    assert meta["project"]["scripts"]["vryx"] == "vryx:main"
    assert meta["project"]["dependencies"] == []
assert os.path.isfile(os.path.join(root, "README.md"))
assert os.path.isfile(os.path.join(root, "README.ru.md"))
assert os.path.isfile(os.path.join(root, "LICENSE"))
assert "MIT License" in open(os.path.join(root, "LICENSE"), encoding="utf-8").read()
print("packaging metadata OK")

# Regression: comment highlighting (# ...) is render-only and respects quoted strings
cases = [
    ("# whole line", 0),
    ("  # indented", 2),
    ("image: nginx # tag", 13),
    ('url: "http://a/#frag" # real', 22),
    ("msg: 'it''s # fine' # yes", 20),
    ("url: http://a/#anchor", None),
    ('quote: "escaped \\" # inside" # outside', 29),
    ("no comment at all", None),
]
for line, expected in cases:
    assert v.comment_start(line) == expected, (line, v.comment_start(line), expected)

yaml_text = (
    "services:\n"
    "  web:\n"
    "    image: nginx:1.25  # pinned tag\n"
    "    environment:\n"
    '      NOTE: "a # b"  # quoted hash\n'
)
ed = make_editor(yaml_text)
ed.doc.row, ed.doc.col = 4, 13
ed.render()
assert (ed.doc.row, ed.doc.col) == (4, 13), "render moved the cursor"
assert ed.doc.lines[2] == "    image: nginx:1.25  # pinned tag"
row2 = 1 + 2  # line 2 (0-based) starts on screen row 3, below the menu bar
cs2 = v.comment_start(ed.doc.lines[2])
assert ed.screen.attrs[row2][cs2 - 1] == (v.THEME.text_fg, v.THEME.text_bg)
assert ed.screen.attrs[row2][cs2] == (v.THEME.dim_fg, v.THEME.text_bg)
assert ed.screen.attrs[row2][cs2 + 4] == (v.THEME.dim_fg, v.THEME.text_bg)
row4 = 1 + 4
assert ed.screen.attrs[row4][13] == (v.THEME.text_fg, v.THEME.text_bg), '"a # b" dimmed'
cs4 = v.comment_start(ed.doc.lines[4])
assert ed.screen.attrs[row4][cs4] == (v.THEME.dim_fg, v.THEME.text_bg)
# horizontal scroll shifts the dimmed region without touching the text
ed.left = 10
ed.render()
assert ed.screen.attrs[row2][cs2 - 10] == (v.THEME.dim_fg, v.THEME.text_bg)
assert ed.screen.attrs[row2][cs2 - 11] == (v.THEME.text_fg, v.THEME.text_bg)
assert ed.doc.lines[2] == "    image: nginx:1.25  # pinned tag"
# selection remains visible over a comment
ed.left = 0
ed.doc.row, ed.doc.col, ed.doc.anchor = 2, cs2 + 5, (2, cs2 + 1)
ed.render()
assert ed.screen.attrs[row2][cs2 + 2] == (v.THEME.sel_fg, v.THEME.sel_bg)
print("comment highlighting OK")

# Regression: F5 / File -> Reload re-reads disk changes, protects unsaved edits
import tempfile

fd, reload_path = tempfile.mkstemp(prefix="vryx_reload_", suffix=".yml")
try:
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("services:\n  web:\n    image: nginx:1.25  # old\n")
    ed = make_editor()
    assert ed.doc.load(reload_path) is None
    ed.doc.row, ed.doc.col = 2, 14
    with open(reload_path, "w", encoding="utf-8") as f:
        f.write("services:\n  web:\n    image: nginx:1.27  # new\n")
    ed._editor_key(v.Key("f5"))
    assert ed.doc.lines[2] == "    image: nginx:1.27  # new", ed.doc.lines
    assert (ed.doc.row, ed.doc.col) == (2, 14), (ed.doc.row, ed.doc.col)
    assert "Reloaded" in ed.message and ed.doc.dirty is False

    # Unsaved edits: "No" keeps the buffer, "Yes" discards and reloads
    ed.doc.insert_text("!")
    assert ed.doc.dirty is True
    ed.inp.buf = b"n"
    assert ed.action("reload") is False and ed.dialog is None
    assert ed.doc.dirty is True and "!" in ed.doc.lines[2]
    ed.inp.buf = b"y"
    assert ed.action("reload") is True and ed.dialog is None
    assert ed.doc.dirty is False and ed.doc.lines[2] == "    image: nginx:1.27  # new"

    # Missing file reports an error and keeps the current buffer
    os.remove(reload_path)
    captured = bytearray()
    os.write = lambda fd, data: (captured.extend(data), len(data))[1]
    ed.inp.buf = b"\r"
    assert ed.action("reload") is False and ed.dialog is None
    assert b"Cannot reload file" in captured, captured
    os.write = real_write
    assert ed.doc.lines[2] == "    image: nginx:1.27  # new"
finally:
    if os.path.exists(reload_path):
        os.remove(reload_path)
ed = make_editor()
assert ed.action("reload") is False and "No file name" in ed.message
print("reload OK")

# Regression: CP1251 undefined bytes (0x80, 0x98, ...) must not crash on load
raw = b"x" * 25 + b"\x80" + b"y" * 2870 + b"\x98\n"  # user's MC traceback pattern
text, enc = v._detect_dos_encoding(raw)
assert enc in ("cp866", "cp1252", "latin-1"), enc
assert text.encode(enc) == raw, "detected encoding is not lossless"
fd, bad_path = tempfile.mkstemp(prefix="vryx_bytes_", suffix=".bin")
try:
    with os.fdopen(fd, "wb") as f:
        f.write(raw)
    doc = v.Document()
    assert doc.load(bad_path) is None
    assert doc.encoding == enc
    assert doc.save(bad_path) is None
    with open(bad_path, "rb") as f:
        assert f.read() == raw, "save altered undefined bytes"
finally:
    os.remove(bad_path)
all_bytes = bytes(range(256))
t_all, enc_all = v._detect_dos_encoding(all_bytes)
assert t_all.encode(enc_all) == all_bytes
print("undefined byte fallback OK")

# Regression: binary files are detected and control bytes never reach the terminal
v.THEME.text_fg = v.LGRAY
assert v._looks_binary(b"hello world\n") is False
assert v._looks_binary(b"ELF\x00\x01\x02") is True
assert v._looks_binary(b"\x01" * 20 + b"A" * 30) is True
# Archive/format signatures are detected by content, not by file extension
for magic in (b"\x1f\x8b\x08", b"PK\x03\x04", b"!<arch>\n", b"\xed\xab\xee\xdb",
              b"\x89PNG\r\n\x1a\n", b"%PDF-1.7", b"\x7fELF"):
    assert v._looks_binary(magic + b"A" * 200), magic
# Cyrillic text is high-byte content and must never be mistaken for binary
assert v._looks_binary("services:\n  image: nginx:1.25  # тег\n".encode("utf-8")) is False
assert v._looks_binary("Привет, мир!\n".encode("cp866")) is False
assert v._looks_binary("Привет, мир!\n".encode("cp1251")) is False
assert v._expand_tabs("a\tb", 0, 8) == "a       b"
assert v._expand_tabs("a\tb\tc", 9, 8) == "a      b       c"

sc = v.Screen()
sc.put(0, 0, "A\x1b[2J\x00\x7fB", v.LGRAY, v.BLUE)
assert "".join(sc.chars[0][:8]) == "A" + v.CTRL_PLACEHOLDER + "[2J" + v.CTRL_PLACEHOLDER * 2 + "B"
assert sc.attrs[0][1] == (v.THEME.dim_fg, v.BLUE)
captured = bytearray()
os.write = lambda fd, data: (captured.extend(data), len(data))[1]
sc.present()
os.write = real_write
assert b"\x1b[2J" not in captured and b"\x00" not in captured and b"\x7f" not in captured
# Tabs in a loaded file are expanded to spaces for display, never sent literally
ed_tab = make_editor("a\tb # note\n")
captured = bytearray()
os.write = lambda fd, data: (captured.extend(data), len(data))[1]
ed_tab.render()
ed_tab.screen.present()
os.write = real_write
assert b"\t" not in captured
assert "".join(ed_tab.screen.chars[1][:11]) == "a       b #"
assert ed_tab.screen.attrs[1][10] == (v.THEME.dim_fg, v.THEME.text_bg)
# Cursor uses visual columns, so it stays on the character after an expanded tab
ed_tab.doc.col = 2
captured = bytearray()
os.write = lambda fd, data: (captured.extend(data), len(data))[1]
ed_tab.render()
assert b"\x1b[2;9H" in captured, captured[-80:]  # screen row 2, visual col 9
os.write = real_write
# Screen.put itself never emits raw control characters, including Tab
sc2 = v.Screen()
sc2.put(0, 0, "A\tB", v.LGRAY, v.BLUE)
assert "".join(sc2.chars[0][:3]) == "A" + v.CTRL_PLACEHOLDER + "B"

fd, bin_path = tempfile.mkstemp(prefix="vryx_bin_", suffix=".bin")
try:
    raw_bin = b"\x7fELF\x02\x01\x01\x00" + b"\x1b[2J" + b"A" * 40 + b"\n"
    with os.fdopen(fd, "wb") as f:
        f.write(raw_bin)
    doc = v.Document()
    assert doc.load(bin_path) is None and doc.binary is True
    ed = make_editor()
    ed.doc = doc
    ed.inp.buf = b"n"
    assert ed._confirm_binary_open() is False and ed.dialog is None
    ed.inp.buf = b"y"
    assert ed._confirm_binary_open() is True and ed.dialog is None
    # Save of a binary buffer asks for confirmation; "No" leaves the file untouched
    ed.inp.buf = b"n"
    assert ed.action("save") is False and ed.dialog is None
    with open(bin_path, "rb") as f:
        assert f.read() == raw_bin
    ed.inp.buf = b"y"
    assert ed.action("save") is True and ed.dialog is None
finally:
    if os.path.exists(bin_path):
        os.remove(bin_path)
print("binary safety OK")

# Regression: huge / compressed files load fast, ask first, and Ctrl+C is clean
import time

big = b"\x1f\x8b\x08\x00" + os.urandom(12 * 1024 * 1024)
t0 = time.monotonic()
t_big, enc_big = v._detect_dos_encoding(big)
assert time.monotonic() - t0 < 1.0, "encoding detection too slow on large files"
assert t_big.encode(enc_big) == big

fd, huge_path = tempfile.mkstemp(prefix="vryx_huge_", suffix=".log")
try:
    os.ftruncate(fd, v.LARGE_FILE_THRESHOLD + 1024)  # sparse file, > 10 MiB
    os.close(fd)
    ed = v.Editor(huge_path)
    assert ed.pending_path == huge_path and ed.doc.lines == [""]
    ed.inp.buf = b"n"
    assert ed._confirm_large_file(huge_path) is False and ed.dialog is None
    ed.inp.buf = b"y"
    assert ed._confirm_large_file(huge_path) is True and ed.dialog is None
    ed.pending_path = None
finally:
    os.remove(huge_path)

# Regression: wide / zero-width / C1 characters must never reach the terminal
# (they shift the cursor horizontally and corrupt dialogs rendered on top).
for bad in ("中", "\U0001f600", "Ａ", "\u0301", "\u200d", "\u202e", "\ufeff", "\x85", "\x9b"):
    assert v._cell_char(bad) == v.CTRL_PLACEHOLDER, repr(bad)
assert v._cell_char("A") == "A" and v._cell_char("Ж") == "Ж" and v._cell_char("╔") == "╔"
s = v.Screen()
s.resize()
s.put(0, 0, "A中B\u0301C", v.LGRAY, v.BLUE)
assert "".join(s.chars[0][:5]) == "A·B·C"
assert all(v._cell_char(ch) == ch for row in s.chars for ch in row), "screen holds a width != 1 char"

# Launching with a binary must defer loading until after confirmation, so a
# declined binary never renders raw bytes behind the dialog.
fd, go_path = tempfile.mkstemp(prefix="vryx_go_", suffix="_gotop")
try:
    with os.fdopen(fd, "wb") as f:
        f.write(b"\x7fELF" + b"Go build\x00" + "中文字😀".encode("utf-8") + b"\x9b" * 40)
    ed = v.Editor(go_path)
    assert ed.pending_path == go_path and ed.doc.lines == [""]
    assert v._file_looks_binary(go_path) is True
finally:
    os.remove(go_path)

# Regression: visible steady inverse-video block cursor in the editing area,
# with the old cell restored when the cursor moves (no ghost blocks).
captured = bytearray()
os.write = lambda fd, data: (captured.extend(data), len(data))[1]
try:
    s = v.Screen()
    s.resize()
    s.put(0, 0, "AB", v.LGRAY, v.BLUE)
    s.present((0, 0), block_cursor=True)
    seg = bytes(captured)
    assert b"\x1b[1;1H\x1b[37;44m\x1b[24m\x1b[7mA\x1b[27m" in seg and b"\x1b[?25l" in seg
    captured.clear()
    s.present((1, 0), block_cursor=True)
    seg = bytes(captured)
    assert b"\x1b[1;1H\x1b[37;44m\x1b[24mA" in seg, "old cursor cell not restored"
    assert b"\x1b[1;2H\x1b[37;44m\x1b[24m\x1b[7mB\x1b[27m" in seg, "new cursor cell not highlighted"
    captured.clear()
    s.present((1, 0), block_cursor=False)
    assert b"\x1b[1;2H\x1b[37;44m\x1b[24mB" in bytes(captured)
    # Dimmed comment or selected cell under the cursor must still get the
    # same high-contrast inverse block (not the leftover status-bar SGR).
    captured.clear()
    s.put(0, 0, "#", v.DGRAY, v.BLUE)
    s.put(1, 0, "X", v.WHITE, v.LBLUE)
    s.present((0, 0), block_cursor=True)
    assert b"\x1b[37;44m\x1b[24m\x1b[7m#\x1b[27m" in bytes(captured)
    captured.clear()
    s.present((1, 0), block_cursor=True)
    assert b"\x1b[37;44m\x1b[24m\x1b[7mX\x1b[27m" in bytes(captured)
    captured.clear()
    old_tcgetattr, old_setraw, old_tcsetattr = v.termios.tcgetattr, v.tty.setraw, v.termios.tcsetattr
    v.termios.tcgetattr = lambda fd: None
    v.tty.setraw = lambda fd: None
    v.termios.tcsetattr = lambda *a: None
    try:
        old_attr = v.enter_terminal()
        assert b"\x1b[?12l\x1b[2 q" in bytes(captured), "steady block cursor not requested"
        captured.clear()
        v.leave_terminal(old_attr)
        assert b"\x1b[?12h\x1b[0 q" in bytes(captured)
    finally:
        v.termios.tcgetattr, v.tty.setraw, v.termios.tcsetattr = old_tcgetattr, old_setraw, old_tcsetattr
finally:
    os.write = real_write
print("block cursor OK")

# A KeyboardInterrupt while loading exits cleanly, without a traceback
old_editor = v.Editor
v.Editor = lambda path=None: (_ for _ in ()).throw(KeyboardInterrupt)
try:
    with _argv(["any.log"]):
        try:
            v.main()
            raise AssertionError("KeyboardInterrupt was swallowed")
        except SystemExit as e:
            assert e.code == 0, e.code
finally:
    v.Editor = old_editor
print("large file / interrupt OK")

os.write = real_write

# --- Midnight Commander integration ---------------------------------------- #
import io
import tempfile
from contextlib import redirect_stdout

_real_which = v.shutil.which


_real_expanduser = v.os.path.expanduser


def _mc_run(flag, home, has_mc=True, has_vryx=True):
    def fake_which(name):
        if name == "mc" and has_mc:
            return "/usr/bin/mc"
        if name == "vryx" and has_vryx:
            return "/usr/local/bin/vryx"
        return None
    v.shutil.which = fake_which
    v.os.path.expanduser = lambda p: home if p == "~" else _real_expanduser(p)
    buf = io.StringIO()
    try:
        with _argv([flag]), redirect_stdout(buf):
            v.main()
    finally:
        v.shutil.which = _real_which
        v.os.path.expanduser = _real_expanduser
    return buf.getvalue()


try:
    with tempfile.TemporaryDirectory(prefix="vryx_mc_") as h:
        # 1. No mc installed: exact message, clean exit, no files created.
        out = _mc_run("--setupmc-on", h, has_mc=False)
        assert out == "Midnight Commander is not installed on your system.\n", out
        assert os.listdir(h) == [], os.listdir(h)
        out = _mc_run("--setupmc-off", h, has_mc=False)
        assert out == "Midnight Commander is not installed on your system.\n", out

        # 2. Clean config with an existing EDITOR and unrelated lines.
        bashrc = os.path.join(h, ".bashrc")
        with open(bashrc, "w", encoding="utf-8") as f:
            f.write('export LANG=C\n# export EDITOR="commented"\nexport EDITOR="nano"\nalias ll="ls -l"\n')
        ini = os.path.join(h, ".config", "mc", "ini")
        out = _mc_run("--setupmc-on", h, has_vryx=False)
        assert "vryx is not in PATH; MC may not find it.\n" in out, out
        assert "vryx has been set as the editor for Midnight Commander; thank you for your choice.\n" in out, out
        assert "Restart your shell or run: source ~/.bashrc\n" in out, out
        ini_text = open(ini, encoding="utf-8").read()
        assert ini_text == "[Midnight-Commander]\nuse_internal_edit=0\n", ini_text
        rc_text = open(bashrc, encoding="utf-8").read()
        assert rc_text == (
            'export LANG=C\n# export EDITOR="commented"\nexport EDITOR="nano"\nalias ll="ls -l"\n'
            '# vryx: previous EDITOR="nano"\nexport EDITOR="vryx"\n'
        ), rc_text

        # 3. Repeated --setupmc-on: "already set", no duplicates.
        before = (ini_text, rc_text)
        out = _mc_run("--setupmc-on", h)
        assert out == "vryx is already set as the editor for Midnight Commander.\n", out
        assert (open(ini, encoding="utf-8").read(), open(bashrc, encoding="utf-8").read()) == before

        # 4. --setupmc-off: restores use_internal_edit=1, keeps original EDITOR.
        out = _mc_run("--setupmc-off", h)
        assert "vryx has been removed as the editor for Midnight Commander. Default editor restored.\n" in out, out
        assert open(ini, encoding="utf-8").read() == "[Midnight-Commander]\nuse_internal_edit=1\n"
        assert open(bashrc, encoding="utf-8").read() == (
            'export LANG=C\n# export EDITOR="commented"\nexport EDITOR="nano"\nalias ll="ls -l"\n'
        )
        # 5. Repeated --setupmc-off: "not used", config unchanged.
        before = (open(ini, encoding="utf-8").read(), open(bashrc, encoding="utf-8").read())
        out = _mc_run("--setupmc-off", h)
        assert out == "vryx is not used as an editor for Midnight Commander on your system.\n", out
        assert (open(ini, encoding="utf-8").read(), open(bashrc, encoding="utf-8").read()) == before

        # 6. Old ~/.mc/ini layout, other sections and settings preserved.
        os.remove(ini)
        old_ini = os.path.join(h, ".mc", "ini")
        os.makedirs(os.path.dirname(old_ini))
        with open(old_ini, "w", encoding="utf-8") as f:
            f.write("[Midnight-Commander]\nauto_save_setup=0\nuse_internal_edit=1\n\n[Colors]\nbase_color=green\n")
        with open(bashrc, "w", encoding="utf-8") as f:
            f.write('export EDITOR="vi"\n')
        out = _mc_run("--setupmc-on", h)
        assert "thank you for your choice" in out
        txt = open(old_ini, encoding="utf-8").read()
        assert txt == (
            "[Midnight-Commander]\nauto_save_setup=0\nuse_internal_edit=0\n\n[Colors]\nbase_color=green\n"
        ), txt
        assert not os.path.exists(ini), "created a second ini instead of using ~/.mc/ini"
        # Previous EDITOR was deleted externally: --setupmc-off restores it from the marker.
        with open(bashrc, "w", encoding="utf-8") as f:
            f.write('# vryx: previous EDITOR="vi"\nexport EDITOR="vryx"\n')
        out = _mc_run("--setupmc-off", h)
        assert "Default editor restored" in out
        assert open(old_ini, encoding="utf-8").read().count("use_internal_edit=1") == 1
        assert open(bashrc, encoding="utf-8").read() == 'export EDITOR="vi"\n'

        # 7. ~/.profile fallback, no previous EDITOR, CRLF and partial state repair.
        os.remove(old_ini)
        os.remove(bashrc)
        profile = os.path.join(h, ".profile")
        with open(profile, "wb") as f:
            f.write(b"export PATH=$HOME/bin:$PATH\r\n")
        out = _mc_run("--setupmc-on", h)
        assert "Restart your shell or run: source ~/.profile\n" in out, out
        pdata = open(profile, "rb").read()
        assert b"\r\n" in pdata and b'export EDITOR="vryx"\r\n' in pdata, pdata
        assert b"previous EDITOR" not in pdata
        out = _mc_run("--setupmc-on", h)
        assert "already set" in out
        assert pdata == open(profile, "rb").read()
        out = _mc_run("--setupmc-off", h)
        assert "Default editor restored" in out
        assert open(profile, "rb").read() == b"export PATH=$HOME/bin:$PATH\r\n"
        # Partial state (ini=0, no EDITOR in profile) is repaired, not ignored.
        with open(ini, "w", encoding="utf-8") as f:
            f.write("[Midnight-Commander]\nuse_internal_edit=0\n")
        out = _mc_run("--setupmc-off", h)
        assert "Default editor restored" in out
        assert "use_internal_edit=1" in open(ini, encoding="utf-8").read()
        assert "vryx" not in open(profile, encoding="utf-8").read()
finally:
    v.shutil.which = _real_which
print("MC integration OK")

print("ALL TESTS PASSED")
