"""PTY smoke test: runs vryx in real pseudo-terminals and feeds raw key sequences."""
import fcntl
import os
import pty
import re
import select
import signal
import struct
import subprocess
import tempfile
import termios
import time

DIR = os.path.dirname(os.path.abspath(__file__))
RUN = os.path.join(DIR, "vryx")


class Session:
    def __init__(self, args=(), w=80, h=25):
        self.master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", h, w, 0, 0))
        self.p = subprocess.Popen([RUN, *args], stdin=slave, stdout=slave,
                                  stderr=slave, close_fds=True)
        os.close(slave)
        self.log = bytearray()
        end = time.time() + 5
        while b"\x1b[?1049h" not in self.log and time.time() < end:
            self.drain(0.05)
        assert b"\x1b[?1049h" in self.log, "editor did not start"

    def drain(self, timeout=0.25):
        out = bytearray()
        end = time.time() + timeout
        while time.time() < end:
            r, _, _ = select.select([self.master], [], [], 0.04)
            if r:
                try:
                    chunk = os.read(self.master, 65536)
                except OSError:
                    break
                if not chunk:
                    break
                out.extend(chunk)
        self.log.extend(out)
        return bytes(out)

    def send(self, data, wait=0.25):
        os.write(self.master, data)
        return self.drain(wait)

    def resize(self, w, h):
        fcntl.ioctl(self.master, termios.TIOCSWINSZ, struct.pack("HHHH", h, w, 0, 0))
        os.kill(self.p.pid, signal.SIGWINCH)
        return self.drain(0.6)

    def finish(self):
        self.send(b"\x11", 0.3)  # Ctrl+Q
        if self.p.poll() is None:
            self.send(b"n", 0.4)  # discard unsaved changes
        for _ in range(30):
            if self.p.poll() is not None:
                break
            time.sleep(0.1)
        rc = self.p.poll()
        os.close(self.master)
        assert rc == 0, (rc, bytes(self.log[-500:]))
        return rc


def strip_ansi(data):
    return re.sub(rb"\x1b\[[0-9;?]*[A-Za-z]", b"", data)


def temp_file(text):
    fd, path = tempfile.mkstemp(prefix="vryx_smoke_", suffix=".txt", dir="/tmp/opencode")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    return path


# --- 1. Editing, classic clipboard keys, F1 help, underlined menu ------------- #
s = Session()
s.send(b"Hello")
s.send(b"\x1b[D\x1b[1;2C\x1b[1;2C")          # select "ll"
s.send(b"\x1b[27;5;2~")                       # Ctrl+Ins copy
assert b"Selection copied" in s.log
s.send(b"\x1b[27;2;3~")                       # Shift+Del cut
s.send(b"\x1b[27;2;2~")                       # Shift+Ins paste
assert b"Pasted" in s.log
seg = s.send(b"\x1bOP")                       # F1 help
assert b"Keyboard Help" in seg and b"\x1b[30;47m" in seg, "F1 help is not gray"
s.send(b"\x1b")                               # Esc close help
s.send(b"\x1bf")                              # Alt+F File menu
plain = re.sub(rb"\x1b\[[0-9;?]*[A-Za-z]", b"", bytes(s.log))
assert b"Save As..." in plain and b"\x1b[4m" in s.log, "File menu did not render"
s.send(b"\x1b")                               # Esc close menu

# --- 2. Resize with an open dialog (grow and shrink, no keypresses) ----------- #
s.send(b"\x1bf")                              # Alt+F, 3x Down -> Save As...
seg = s.send(b"\x1b[B" * 3 + b"\r")
assert re.search(rb"\x1b\[9;(?:2|13)H", seg), "Save As not centered at 80x25"
seg = s.resize(100, 40)
assert len(seg) > 500, "no repaint after growing terminal"
assert re.search(rb"\x1b\[1[89];\d+H", seg) and b"\x1b[40;", "dialog not recentered"
seg = s.resize(80, 25)
assert len(seg) > 500 and re.search(rb"\x1b\[9;(?:1|2|13)H", seg), \
    "dialog not recentered back"
s.send(b"\x1b")                               # Esc close Save As
assert s.finish() == 0
print("PTY editing / clipboard / menu / resize OK")

# --- 3. Ctrl+Left / Ctrl+Right word jumps, dialog selection and copy/paste ---- #
path = temp_file("alpha beta gamma\n")
try:
    s = Session([path])
    seg = s.send(b"\x1b[1;5C")                # Ctrl+Right -> "beta"
    assert b"\x1b[2;7H" in seg, seg
    seg = s.send(b"\x1b[1;5C")                # Ctrl+Right -> "gamma"
    assert b"\x1b[2;12H" in seg and b"Col 12" in seg, seg
    seg = s.send(b"\x1b[1;5D")                # Ctrl+Left -> "beta"
    assert b"\x1b[2;7H" in seg, seg

    s.send(b"\x1bs")                          # Alt+S -> Search menu
    seg = s.send(b"r")                        # Replace...
    assert b"Replace" in seg
    s.send(b"alpha")
    seg = s.send(b"\x1b[1;2D" * 2)            # Shift+Left x2 -> select "ha"
    assert b"\x1b[97;104m" in seg, "selection not highlighted in dialog"
    s.send(b"\x1b[2;5~")                      # Ctrl+Ins copy
    s.send(b"\t")                             # focus "Replace with:"
    seg = s.send(b"\x1b[2;2~")                # Shift+Ins paste
    assert b"\x1b[30;107mha" in seg, seg
    s.send(b"\x1b")                           # Esc close Replace
    assert s.finish() == 0
finally:
    os.remove(path)
print("PTY word jump / dialog selection OK")

# --- 4. Replace: Enter steps one occurrence, All replaces the rest ------------ #
path = temp_file("foo bar foo baz foo\n")
try:
    s = Session([path])
    s.send(b"\x1bs")
    s.send(b"r")
    s.send(b"foo\tX")
    seg = s.send(b"\r")                       # Enter: replace first "foo"
    assert b"Replaced" in seg and b"1; next" in seg and b"\x1b[97;104mfoo" in seg
    seg = s.send(b"\r")                       # Enter: replace second "foo"
    assert b"X baz " in seg and b"\x1b[97;104mfoo" in seg
    assert b"Replace with:" in bytes(s.log[-3000:]), "dialog closed on Enter"
    s.send(b"\t\t")                           # Match case -> All button
    seg = s.send(b"\r")                       # All: replace remaining "foo"
    assert b"occurrence(s)" in seg
    s.send(b"\r")                             # close "Replaced N" message box
    s.send(b"\x1b[12~")                       # F2 save
    assert s.finish() == 0
    with open(path, "r", encoding="utf-8") as f:
        assert f.read() == "X bar X baz X\n"
finally:
    os.remove(path)
print("PTY step replace / All OK")

# --- 5. Hotkeys work with the Russian keyboard layout active ---------------- #
s = Session()
seg = s.send(b"\x1b" + "а".encode("utf-8"))       # Alt+А = physical Alt+F
assert b"Save As..." in strip_ansi(seg), seg
s.send(b"\x1b")                                   # Esc
seg = s.send(b"\x1b[27;3;1072~")                  # modifyOtherKeys Alt+а (U+0430)
assert b"Save As..." in strip_ansi(seg), seg
s.send(b"\x1b")
seg = s.send(b"\x1b" + "ы".encode("utf-8"))       # Alt+Ы = physical Alt+S
assert b"Replace..." in strip_ansi(seg), seg
seg = s.send("п".encode() + b"1\r")                # plain п = physical G -> Go To Line
assert b"Line number:" in strip_ansi(seg), seg
seg = s.send(b"\x1b" + "у".encode("utf-8"))       # Alt+У = physical Alt+E
assert b"Select All" in strip_ansi(seg), seg
s.send(b"\x1b")
seg = s.send(b"\x1bh")                        # Alt+H -> Help menu
assert b"About vryx..." in strip_ansi(seg), seg
seg = s.send(b"a")                            # About vryx
plain = strip_ansi(seg)
assert (b"vryx 0.2.5 \xc2\xa9 2026 Badrudin Magomedov" in plain
        and b"Coding: Bender Pickle, Engineer" in plain
        and b"Chief Tester: Terminus Dipp, PhD" in plain), seg
s.send(b"\r")                                 # close About
assert s.finish() == 0
print("PTY Russian layout hotkeys OK")

# --- 6. Comments are dimmed without altering the text ------------------------ #
path = temp_file('image: nginx:1.25  # pinned tag\nNOTE: "a # b"  # quoted hash\n')
try:
    s = Session([path])
    s.drain(0.3)
    seg = bytes(s.log)
    assert b"\x1b[90;44m# pinned tag" in seg, "inline comment not dimmed"
    row3 = seg.split(b"\x1b[3;1H", 1)[1]
    before_dim = row3.split(b"\x1b[90;44m", 1)[0]
    assert b'"a # b"' in before_dim, "hash inside quotes should not be dimmed"
    assert b"\x1b[90;44m# quoted hash" in row3, "trailing comment not dimmed"
    assert s.finish() == 0
finally:
    os.remove(path)
print("PTY comment highlighting OK")

# --- 7. F5 reloads changes made to the file outside the editor --------------- #
path = temp_file("services:\n  web:\n    image: nginx:1.25  # old\n")
try:
    s = Session([path])
    with open(path, "w", encoding="utf-8") as f:
        f.write("services:\n  web:\n    image: nginx:1.27  # new\n")
    seg = s.send(b"\x1b[15~")                  # F5 -> Reload
    plain = strip_ansi(seg)
    assert b"Reloaded" in plain and b"new" in plain, "file not reloaded"
    assert s.finish() == 0
finally:
    os.remove(path)
print("PTY F5 reload OK")

# --- 8. Binary file warning and control-character sanitization --------------- #
fd, path = tempfile.mkstemp(prefix="vryx_bin_", suffix=".bin", dir="/tmp/opencode")
with os.fdopen(fd, "wb") as f:
    f.write(b"\x7fELF\x02\x01\x01\x00" + b"\x1b[2J" + b"A" * 40 + b"\n")
try:
    s = Session([path])
    s.drain(0.3)
    assert b"Binary file" in strip_ansi(bytes(s.log)), "no binary warning"
    seg = s.send(b"n")                         # decline -> clean exit back to MC
    assert s.finish() == 0
    s = Session([path])
    s.drain(0.3)
    assert b"Binary file" in strip_ansi(bytes(s.log)), "no binary warning"
    seg = s.send(b"y")                         # open anyway, safely sanitized
    full = bytes(s.log)
    assert b"\x1b[2J" not in full and b"\x00" not in full, "control bytes leaked to terminal"
    assert "·".encode() in full, "control placeholder not rendered"
    assert s.finish() == 0
finally:
    os.remove(path)

# Binary with valid UTF-8 wide/zero-width sequences (Go binary style): must not
# shift characters horizontally in the warning dialog or in the editor window.
wide = "中文字😀\u0301\u200d".encode("utf-8")
fd, path = tempfile.mkstemp(prefix="vryx_go_", suffix="_gotop", dir="/tmp/opencode")
with os.fdopen(fd, "wb") as f:
    f.write(b"\x7fELF" + b"\x00" + b"Go build ID" + b"\n" + wide + b"\x9b" * 40)
try:
    s = Session([path])
    s.drain(0.3)
    full = bytes(s.log)
    assert b"Binary file" in strip_ansi(full) and b"Open anyway?" in strip_ansi(full)
    assert not any(c.encode() in full for c in "中文字😀\u0301\u200d"), "wide char leaked to terminal"
    seg = s.send(b"n")
    assert b"Traceback" not in seg
    assert s.finish() == 0
    s = Session([path])
    s.drain(0.3)
    s.send(b"y")
    full = bytes(s.log)
    assert not any(c.encode() in full for c in "中文字😀\u0301\u200d"), "wide char leaked after open"
    assert s.finish() == 0
finally:
    os.remove(path)
print("PTY binary safety OK")

# --- 9. Archive magic, huge files, and clean SIGINT exit --------------------- #
fd, arc = tempfile.mkstemp(prefix="vryx_arc_", suffix=".deb", dir="/tmp/opencode")
with os.fdopen(fd, "wb") as f:
    f.write(b"!<arch>\n" + b"debian-binary    " + b"2.0\n" * 40)
try:
    s = Session([arc])
    s.drain(0.3)
    assert b"Binary file" in strip_ansi(bytes(s.log)), "archive magic not detected"
    assert s.finish() == 0
finally:
    os.remove(arc)

fd, path = tempfile.mkstemp(prefix="vryx_huge_", suffix=".gz", dir="/tmp/opencode")
with os.fdopen(fd, "wb") as f:
    f.write(b"\x1f\x8b\x08\x00")
    f.truncate(11 * 1024 * 1024)            # sparse > 10 MiB, compressed header
try:
    s = Session([path])
    s.drain(0.3)
    assert b"Large file" in strip_ansi(bytes(s.log)), "no large-file warning"
    seg = s.send(b"n")                      # decline -> clean exit, no traceback
    assert b"Traceback" not in seg
    assert s.finish() == 0
    s = Session([path])
    s.drain(0.3)
    os.kill(s.p.pid, signal.SIGINT)         # Ctrl+C while dialog is open
    for _ in range(30):
        if s.p.poll() is not None:
            break
        time.sleep(0.1)
    assert s.p.poll() == 0, (s.p.poll(), bytes(s.log[-300:]))
    assert b"Traceback" not in bytes(s.log)
    os.close(s.master)
finally:
    os.remove(path)
print("PTY large file / SIGINT OK")

# --- 10. Steady inverse-video block cursor, restored when moved --------------- #
path = temp_file("AB\n")
try:
    s = Session([path])
    s.drain(0.3)
    full = bytes(s.log)
    assert b"\x1b[?12l\x1b[2 q" in full, "steady caret not requested"
    assert b"\x1b[37;44m\x1b[24m\x1b[7mA\x1b[27m\x1b[?25l" in full, "block cursor not drawn"
    seg = s.send(b"\x1b[C")                    # move right to "B"
    assert b"\x1b[37;44m\x1b[24m\x1b[7mB\x1b[27m" in seg, "block cursor not moved"
    assert b"\x1b[37;44m\x1b[24mA" in seg, "old cursor cell not restored"
    assert s.finish() == 0
finally:
    os.remove(path)
print("PTY block cursor OK")
print("PTY smoke test OK")
