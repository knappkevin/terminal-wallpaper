#!/usr/bin/env python3
"""Terminal Wallpaper helper (thin).

Renders transparent VTE terminals on the Wayland BOTTOM layer (above the
QML wallpaper the plugin now renders, below every normal window). Empty and
erased cells are see-through, so the wallpaper behind shows through the
text. A flat tint rectangle under each terminal gives its configured
background opacity.

The wallpaper image, theme palette and the 420ms reveal transition are all
handled in QML by Service.qml (ported from omarchy.background), using the
same IPC-driven detection stock uses. This helper owns NONE of that: no
image loading, no animation, no mtime poll of the background symlink, no
daemonization, no singleton lock. It is a plain child of omarchy-shell,
respawned by the plugin on exit.

Theme palette + settings are re-applied in place on SIGHUP, which the plugin
sends whenever the shell's Color singleton changes (the same event stock's
UI reacts to) or when the settings file changes.

While the wallpaper cannot be seen (session locked, monitor in DPMS off, or
covered by a fullscreen/maximised window set) the terminal's child process
group is SIGSTOPped and resumed with SIGCONT. The decision comes from explicit
Hyprland state (request + event sockets), not frame callbacks, the same way
mpvpaper --auto-mode and Wallpaper Engine do it. The frozen last frame stays
on screen; no surface is ever unmapped.
"""

import signal

# The plugin signals us on session lock (SIGUSR1) / unlock (SIGUSR2). A signal
# that lands before run() installs the real handlers would kill the helper
# (default action: terminate), so ignore both before anything else -- even
# before the heavy gi imports below, which take a noticeable moment.
signal.signal(signal.SIGUSR1, signal.SIG_IGN)
signal.signal(signal.SIGUSR2, signal.SIG_IGN)

import argparse
import json
import math
import os
import re
import socket
import stat
import subprocess
import sys
import time
import unicodedata

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("Pango", "1.0")
gi.require_version("Vte", "2.91")
gi.require_version("GtkLayerShell", "0.1")
from gi.repository import Gdk, GLib, GLibUnix, Gtk, GtkLayerShell, Pango, Vte

THEME_COLORS_PATH = "~/.local/state/omarchy/current/theme/colors.toml"

# Every terminal costs a VTE plus a bash per monitor; a runaway settings file
# must not be able to spawn hundreds.
MAX_TERMINALS = 16

# Hyprland request socket: a reply larger or slower than this is a
# misbehaving peer; callers treat the failure as "leave state unchanged".
HYPR_MAX_REPLY = 8 * 1024 * 1024
HYPR_DEADLINE = 2.0

_PYTHON_NAME = re.compile(r"^python[0-9.]*$")
# Interpreter flags that take a separate argument.
_PYTHON_ARG_FLAGS = ("-X", "-W")


def is_helper_cmdline(parts, cwd=None):
    """True when a /proc cmdline (list of args) is a python interpreter
    running exactly this script. Matching on the bare file name would hit an
    editor or pager that merely has a term-bg.py open."""
    parts = [p for p in parts if p]
    if len(parts) < 2 or not _PYTHON_NAME.match(os.path.basename(parts[0])):
        return False
    i = 1
    while i < len(parts) and parts[i].startswith("-"):
        if parts[i] in ("-c", "-m") or parts[i].startswith("-c") or parts[i].startswith("-m"):
            return False  # not running a script file
        i += 2 if parts[i] in _PYTHON_ARG_FLAGS else 1
    if i >= len(parts):
        return False
    script = parts[i]
    if cwd and not os.path.isabs(script):
        script = os.path.join(cwd, script)
    return os.path.realpath(script) == os.path.realpath(__file__)


# (Terminal widget is sized to whole VTE cells and aligned to the bar by
# _cell_aligned_rect -- no fixed pixel inset needed here.)

# Hard cap on our own stderr output. The plugin relays the long-running
# helper's stderr into QML; each print/traceback here would otherwise be
# buffered by the shell without a byte bound (e.g. a settings file that stays
# invalid lets reload() emit a new error on every SIGHUP forever).
#
# C libraries do not write through Python's sys.stderr: GLib's g_log() and
# g_printerr() reach file descriptor 2 directly, bypassing the wrapper below.
# _bound_glib_log() re-roots every g_log-routed message (Gtk-WARNING,
# GLib-critical, layer-shell errors, ...) through this same cap; raw
# g_printerr() calls that skip g_log are the one residual unbounded channel,
# and nothing in this codebase emits them. Everything covered -- our prints,
# tracebacks, and g_log messages -- is bounded to STDERR_CAP bytes for the
# lifetime of the process.
STDERR_CAP = 64 * 1024

# Bound on the settings file the plugin hands us. The real file is a few
# hundred bytes; capping the read keeps a huge or replaced file from exhausting
# the helper, and pairs with the O_NOFOLLOW open in load_config so the size
# cap cannot be escaped through a symlinked substitute.
CONFIG_MAX = 2 * 1024 * 1024


def _read_regular_file(path, cap=CONFIG_MAX):
    """Read a regular file via one O_NOFOLLOW open, capped at `cap` bytes.

    Returns the raw bytes, or None for a missing, symlinked (ELOOP), non-regular,
    unreadable, or oversized file. The open and the fstat happen on the same fd,
    so there is no check-then-open race and the size cap cannot be escaped
    through a substituted symlink; os.read then reads exactly the fstat'd size.
    O_NONBLOCK makes a FIFO planted at the path fail the regular-file check
    instead of blocking the main loop in open(); it changes nothing for a
    regular file.
    """
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > cap:
            return None
        return os.read(fd, st.st_size)
    finally:
        os.close(fd)


class _CappedStderr:
    """File-like mirror of stderr that relays, then drops past a byte cap."""

    def __init__(self, real, cap=STDERR_CAP):
        self._real = real
        self._cap = cap
        self._used = 0
        # Expose the same metadata a real stderr has.
        self.encoding = getattr(real, "encoding", None)
        self.errors = getattr(real, "errors", None)

    def write(self, s):
        if self._used >= self._cap:
            return len(s)  # pretend success; print() must not break
        if isinstance(s, (bytes, bytearray)):
            try:
                s = bytes(s).decode(self.encoding or "utf-8", "replace")
            except Exception:
                return len(s)
        s = str(s)
        keep = min(self._cap - self._used, len(s))
        if keep:
            self._used += keep
            try:
                self._real.write(s[:keep])
            except Exception:
                pass
        return len(s)

    def flush(self):
        try:
            self._real.flush()
        except Exception:
            pass

    def fileno(self):
        return self._real.fileno()

    def isatty(self):
        return self._real.isatty()


def _bound_glib_log(log_level, fields, _n_fields, _user_data=None):
    """GLogWriterFunc: funnel C-side diagnostics through the stderr cap.

    Installed by main() via GLib.log_set_writer_func() (this PyGObject build
    does not expose log_set_default_handler; the writer callback is marshalled
    as (level, fields, count), with the log domain carried in a GLIB_DOMAIN
    field). Without a writer, GLib's g_log/g_message/g_warning writes reach
    fd 2 from C, bypassing the Python _CappedStderr wrapper; with it, every
    g_log-routed message (Gtk-WARNING, GLib-critical, layer-shell errors,
    ...) is formatted by GLib's own log_writer_format_fields() and written
    through the same byte bound the Python escapes use. Returning HANDLED
    keeps GLib from emitting the same line unchanged to fd 2 on top of ours.
    G_LOG_LEVEL_ERROR still aborts inside GLib after this handler returns,
    unchanged by installing a writer.
    """

    try:
        line = GLib.log_writer_format_fields(log_level, fields, False)
        if isinstance(line, bytes):
            line = line.decode("utf-8", "replace")
        sys.stderr.write(line.rstrip("\n") + "\n")
    except Exception:
        pass
    return GLib.LogWriterOutput.HANDLED


def hex_to_rgba(color, alpha):
    s = str(color or "").lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    if len(s) < 6:
        s = "cacccc"
    try:
        r = int(s[0:2], 16) / 255.0
        g = int(s[2:4], 16) / 255.0
        b = int(s[4:6], 16) / 255.0
    except ValueError:
        r = g = b = 0.8
    return Gdk.RGBA(r, g, b, max(0.0, min(1.0, alpha)))


# Each terminal's command when its settings carry none: fastfetch, matching
# Service.qml's default (kept in step by hand).
DEFAULT_COMMAND = "fastfetch"

# A change to any of these needs a fresh VTE child. A live set_font() (no
# respawn) reflows the existing buffer but leaves a stale scroll offset from
# the old cell size, so the top of the output stays scrolled off ("stuck at
# the top, cut off") -- most visible after a max->min size swing. Respawning
# re-runs the command against a reset terminal, regenerating the output at the
# new size with a clean viewport. The same applies to a size change: a one-shot
# command (fastfetch) prints once at spawn size and will not re-fit a larger
# surface. Position (posX/posY) is intentionally excluded -- moving a terminal
# never needs a re-render -- and so are colours, opacity and interactivity.
# runId is the "Run" button: any change reruns the command. (A shared
# fontFamily change respawns every terminal; see terminals_to_respawn.)
RESPAWN_KEYS = ("command", "fontSize", "sizeX", "sizeY", "runId")


def _bool(value, default):
    """`value` when it is a real JSON boolean, else `default`: a hand-edited
    "no" must not read as true the way bool("no") does."""
    return value if isinstance(value, bool) else default


def _num(value, default, lo, hi):
    """`value` as a float clamped to [lo, hi]; `default` when it is not a
    finite number (a bool is not a number here)."""
    if value is None or isinstance(value, bool):
        return default
    try:
        num = float(value)
    except (TypeError, ValueError, OverflowError):  # OverflowError: an int past float range
        return default
    if not math.isfinite(num):
        return default
    return max(lo, min(hi, num))


def normalize_terminal(raw):
    """One terminal's settings from a JSON object, every value coerced and
    clamped; a missing or unusable one falls back to its default."""
    command = raw.get("command")
    return {
        "command": command if isinstance(command, str) else DEFAULT_COMMAND,
        # Default: 80% of the screen, centred, so a new install shows a frame
        # with corners to grab rather than a wall-to-wall terminal.
        "posX": _num(raw.get("posX"), 10.0, 0.0, 100.0),
        "posY": _num(raw.get("posY"), 10.0, 0.0, 100.0),
        "sizeX": _num(raw.get("sizeX"), 80.0, 1.0, 100.0),
        "sizeY": _num(raw.get("sizeY"), 80.0, 1.0, 100.0),
        "fontSize": _num(raw.get("fontSize"), 13.0, 1.0, 200.0),
        "bgOpacity": _num(raw.get("bgOpacity"), 0.0, 0.0, 1.0),
        "interactive": _bool(raw.get("interactive"), False),
        "runId": int(_num(raw.get("runId"), 0, -(2 ** 53), 2 ** 53)),
    }


def load_config(path, strict=False):
    """Settings file -> {"terminals": [per-terminal dicts, stacking order,
    later on top], plus the keys every terminal shares}.

    Canonical defaults live in Service.qml; the plugin always writes a complete
    merged file, so the defaults here are only safety fallbacks for a
    hand-edited one that drops a key. A legacy file (no usable "terminals"
    array) carries one terminal's settings at the top level."""
    data = {}
    if path:
        raw = _read_regular_file(path)
        try:
            if raw is None:
                raise ValueError("missing, symlinked, or oversized")
            parsed = json.loads(raw.decode("utf-8", "replace"))
            if not isinstance(parsed, dict):
                raise ValueError("not a JSON object")
            data = parsed
        except Exception as exc:  # noqa: BLE001 -- also RecursionError from deeply nested JSON
            # strict (a live reload): keep the settings already applied, since
            # this is most likely a hand edit in progress or a file caught
            # mid-write. At startup there is nothing to keep: use defaults.
            if strict:
                raise
            print("term-bg: failed to read config: %s" % exc, file=sys.stderr)
    entries = data.get("terminals")
    terminals = []
    if isinstance(entries, list):
        # Cap before normalising: MAX_TERMINALS keeps the first entries.
        terminals = [normalize_terminal(e)
                     for e in [e for e in entries if isinstance(e, dict)][:MAX_TERMINALS]]
    if not terminals:
        terminals = [normalize_terminal(data)]
    return {
        "terminals": terminals,
        "fontFamily": str(data.get("fontFamily") or "monospace"),
        "fgColor": str(data.get("fgColor") or "#dddddd"),
        "bgColor": str(data.get("bgColor") or "#111111"),
        "autoRestart": _bool(data.get("autoRestart"), False),
        "cursorVisible": _bool(data.get("cursorVisible"), False),
        "useTheme": _bool(data.get("useTheme"), True),
        "pauseWhenCovered": _bool(data.get("pauseWhenCovered"), True),
        "debug": _bool(data.get("debug"), False),
    }


def terminals_to_respawn(old, new):
    """Indices of the terminals whose command must restart when the config goes
    from `old` to `new`; None when the terminal count changed, which needs a
    rebuild of every surface instead."""
    a, b = old["terminals"], new["terminals"]
    if len(a) != len(b):
        return None
    if old["fontFamily"] != new["fontFamily"]:
        return list(range(len(b)))
    return [k for k, (x, y) in enumerate(zip(a, b))
            if any(x[key] != y[key] for key in RESPAWN_KEYS)]


def _covered_by(rect, others, n=12):
    """True when every sample point of `rect` (x, y, w, h) lies inside one of
    `others`: the rect has no exposed surface."""
    if not others:
        return False
    x, y, w, h = rect
    for a in range(n + 1):
        for b in range(n + 1):
            px = x + w * a / n
            py = y + h * b / n
            if not any(ox <= px <= ox + ow and oy <= py <= oy + oh
                       for ox, oy, ow, oh in others):
                return False
    return True


def terminal_at(rects, x, y):
    """Index of the terminal a click at the point picks, None on bare
    wallpaper. Normally the topmost rect containing it (later entries draw on
    top). But a terminal under it that is buried -- the ones stacked above it
    cover all of it, so it has no exposed surface anywhere -- wins instead, or
    it could never be picked. Service.qml's editor applies the same rule."""
    top = hidden = None
    for k in range(len(rects) - 1, -1, -1):
        rx, ry, rw, rh = rects[k]
        if not (rx <= x < rx + rw and ry <= y < ry + rh):
            continue
        if top is None:
            top = k
        elif hidden is None and _covered_by(rects[k], rects[k + 1:]):
            hidden = k
    return hidden if hidden is not None else top


def _rgba_mix(a, b, t):
    return Gdk.RGBA(
        a.red + (b.red - a.red) * t,
        a.green + (b.green - a.green) * t,
        a.blue + (b.blue - a.blue) * t,
        1.0,
    )


def load_theme_colors():
    """Map colors.toml onto VTE slots exactly like omarchy-theme-set's
    generated ghostty.conf/alacritty.toml."""
    import tomllib

    data = {}
    path = os.path.expanduser(THEME_COLORS_PATH)
    raw = _read_regular_file(path)
    if raw is not None:
        try:
            data = tomllib.loads(raw.decode("utf-8", "replace"))
        except Exception as exc:  # noqa: BLE001 -- TOMLDecodeError, RecursionError on deep nesting, ...
            print("term-bg: cannot read %s: %s" % (path, exc), file=sys.stderr)

    def rgb(r, g, b):
        return Gdk.RGBA(r, g, b, 1.0)

    def key(name, fallback):
        val = data.get(name)
        if isinstance(val, str) and val.startswith("#"):
            return hex_to_rgba(val, 1.0)
        return fallback

    fg = key("foreground", rgb(1.0, 1.0, 1.0))
    bg = key("background", rgb(0.0, 0.0, 0.0))
    bright_fg = key("bright_foreground", fg)
    muted = key("muted", _rgba_mix(bg, fg, 0.4))
    selection = key("selection", _rgba_mix(bg, fg, 0.25))
    hues = ("red", "green", "yellow", "blue", "magenta", "cyan")
    hue_defaults = {
        "red": (1.0, 0.33, 0.33), "green": (0.33, 1.0, 0.33),
        "yellow": (1.0, 1.0, 0.33), "blue": (0.33, 0.55, 1.0),
        "magenta": (1.0, 0.33, 1.0), "cyan": (0.33, 1.0, 1.0),
    }

    # 0=black(background) 7=white(foreground) 8=bright black(muted),
    # mirroring the generated ghostty palette entries.
    palette = [bg]
    for name in hues:
        d = hue_defaults[name]
        palette.append(key(name, rgb(*d)))
    palette.append(fg)
    palette.append(muted)
    for i, name in enumerate(hues):  # 9-14 fall back to the normal hue
        palette.append(key("bright_" + name, palette[i + 1]))
    palette.append(bright_fg)

    return {
        "fg": fg,
        "bg": bg,
        "palette": palette,
        "cursor_bg": bright_fg,
        "cursor_fg": bg,
        "sel_bg": selection,
        "sel_fg": bright_fg,
    }


def manual_theme(fg, base):
    """Manual hex mode: only the two configured colors, VTE default palette."""
    return {
        "fg": fg,
        "bg": base,
        "palette": None,
        "cursor_bg": base,
        "cursor_fg": fg,
        "sel_bg": base,
        "sel_fg": fg,
    }


def resolve_theme(cfg):
    if cfg["useTheme"]:
        return load_theme_colors()
    return manual_theme(
        hex_to_rgba(cfg["fgColor"], 1.0),
        hex_to_rgba(cfg["bgColor"], 1.0),
    )


def apply_terminal_colors(terminal, theme, opacity):
    # The widget carries no background of its own: centring shifts it, so its
    # blank cells reach past the terminal rect. The tint paints the rect's
    # background at `opacity` instead.
    bg = Gdk.RGBA(theme["bg"].red, theme["bg"].green, theme["bg"].blue, 0.0)
    terminal.set_colors(theme["fg"], bg, theme["palette"])
    terminal.set_color_highlight(theme["sel_bg"])
    terminal.set_color_highlight_foreground(theme["sel_fg"])
    terminal.set_color_cursor(theme["cursor_bg"])
    terminal.set_color_cursor_foreground(theme["cursor_fg"])


# ------------------------------------------------------- centre the output
# Programs like fastfetch (one-shot) and donut (fixed frame redrawn from the
# top-left) draw at the grid's top-left. We measure the block they drew, in
# cells, and shift the whole terminal widget by whole pixels so the block's
# centre lands on the terminal rect's centre.
#
# The box is the union of every measurement since the last spawn / geometry
# change, so it only grows: an animated frame converges instead of jittering,
# and a log that fills the screen grows to the full grid, where the shift is
# zero. Once the box fills the grid nothing is measured any more, so
# full-screen programs (btop, cmatrix) cost nothing here.
#
# Throttle, not debounce: an animation fires contents-changed continuously, so
# a timer restarted on every event would never run.
CENTER_THROTTLE_MS = 200


def _cells(s):
    """Display width of `s` in terminal cells (wide glyphs two, combining marks none)."""
    if s.isascii():
        return len(s)
    n = 0
    for ch in s:
        if unicodedata.combining(ch):
            continue
        n += 2 if unicodedata.east_asian_width(ch) in "WF" else 1
    return n


def split_screen_rows(text, cols):
    """Visible-screen text -> one string per screen row. VTE's get_text joins
    soft-wrapped rows into a single line, so cut those back at the grid width
    to keep list index == screen row."""
    rows = []
    for line in text.split("\n"):
        if cols <= 0 or _cells(line) <= cols:
            rows.append(line)
            continue
        chunk, width = [], 0
        for ch in line:
            w = _cells(ch)
            if width + w > cols:
                rows.append("".join(chunk))
                chunk, width = [], 0
            chunk.append(ch)
            width += w
        rows.append("".join(chunk))
    return rows


def text_box(lines, cursor_row):
    """Bounding box (c0, r0, c1, r1), inclusive cells, of the non-blank cells in
    `lines` (one string per screen row); None if nothing is drawn.
    `cursor_row` is the cursor's screen row or None. A one-shot command leaves
    the cursor on the line after its output, and its last rows may be only
    background-coloured spaces (fastfetch's colour blocks) that text can't
    see, so the row above a cursor sitting below the block counts too."""
    c0 = c1 = r0 = r1 = None
    for r, line in enumerate(lines):
        body = line.rstrip()
        if not body:
            continue
        left = _cells(body[:len(body) - len(body.lstrip())])
        right = _cells(body) - 1
        c0 = left if c0 is None else min(c0, left)
        c1 = right if c1 is None else max(c1, right)
        r0 = r if r0 is None else r0
        r1 = r
    if r0 is None:
        return None
    if cursor_row is not None:
        r1 = max(r1, min(cursor_row - 1, len(lines) - 1))
    return (c0, r0, c1, r1)


def union_box(a, b):
    if a is None:
        return b
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def _center_axis(start, length, rect_start, rect_len):
    """Shift (whole px) that centres [start, start+length) on the rect's centre,
    clamped so it stays inside the rect."""
    lo = rect_start - start
    hi = rect_start + rect_len - (start + length)
    if lo > hi:
        # Longer than the rect: can't fit, so keep the start (top-left of the
        # output) visible rather than cropping both ends.
        return lo
    want = (2 * rect_start + rect_len - 2 * start - length) // 2
    return max(lo, min(hi, want))


def center_offset(box, cell, origin, rect):
    """(dx, dy) in px to move the terminal widget so `box` (inclusive cells)
    is centred in `rect` (x, y, w, h). `origin` is the widget's unshifted
    top-left, `cell` the (w, h) cell size in px."""
    cw, ch = cell
    dx = _center_axis(origin[0] + box[0] * cw, (box[2] - box[0] + 1) * cw, rect[0], rect[2])
    dy = _center_axis(origin[1] + box[1] * ch, (box[3] - box[1] + 1) * ch, rect[1], rect[3])
    return dx, dy


# ------------------------------------------------------------ Hyprland IPC
# Fraction of the terminal's rect that opaque-ish windows must cover before the
# terminal counts as hidden. Not 100%: gaps between tiled windows (and the
# rounded corners) leave a few percent of wallpaper visible on a full screen.
COVER_THRESHOLD = 0.92
# Sampling grid for the union-of-rects coverage test: cheap, and the error is
# far below the threshold's slack.
COVER_GRID = (24, 14)
LOCKED_REASON = "session locked"
# Hyprland events after which the covered/DPMS state may have changed.
PAUSE_EVENT_PREFIXES = (
    "workspace", "moveworkspace", "focusedmon", "activespecial", "openwindow",
    "closewindow", "movewindow", "fullscreen", "changefloatingmode",
    "monitoradded", "monitorremoved",
)
# Omarchy 4.6's theme-intro cover (BackgroundIntro.qml) maps a full-screen
# window on the BOTTOM layer with this namespace.
INTRO_COVER_NAMESPACE = "omarchy-background"
PAUSE_DEBOUNCE_MS = 150
# Two frames at 60 Hz: long enough that the BACKGROUND hop reaches the
# compositor as its own commit, short enough that the time spent under the
# cover is barely visible.
RESTACK_STEP_MS = 34


def _hypr_socket_path(name):
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    signature = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
    if not runtime or not signature:
        return None
    return os.path.join(runtime, "hypr", signature, name)


def hypr_request(command, timeout=1.0):
    """One request over Hyprland's request socket, read to EOF, parsed as JSON.
    Talks to the socket directly: no hyprctl process per query (this runs
    every 2s plus on every window event). Raises on any failure, including a
    reply past HYPR_MAX_REPLY bytes or HYPR_DEADLINE seconds (the per-recv
    timeout alone lets a slowly streaming peer hold the GTK main loop)."""
    path = _hypr_socket_path(".socket.sock")
    if path is None:
        raise OSError("no Hyprland instance in the environment")
    deadline = time.monotonic() + HYPR_DEADLINE
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        sock.connect(path)
        sock.sendall(command.encode())
        chunks = []
        total = 0
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Hyprland reply deadline exceeded")
            sock.settimeout(min(timeout, remaining))
            chunk = sock.recv(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > HYPR_MAX_REPLY:
                raise OSError("Hyprland reply too large")
            chunks.append(chunk)
    return json.loads(b"".join(chunks))


def match_hypr_monitor(entries, model):
    """Pick the `hyprctl monitors -j` entry for a GDK monitor: its model id
    appears in the connector name or description. A lone monitor always
    matches. None when nothing matches."""
    for m in entries:
        name = m.get("name") or ""
        desc = m.get("description") or ""
        if not model or model in name or model in desc:
            return m
    if len(entries) == 1:
        return entries[0]
    return None


def cover_reason(mon, clients, rect):
    """Why the terminal at `rect` (global logical px: x, y, w, h) on Hyprland
    monitor entry `mon` is hidden by windows, or None when it is visible.
    Considers mapped, non-hidden clients on the monitor's active workspace and
    on its special workspace (when one is shown): any fullscreen one hides it
    outright, otherwise the union of their rects must cover at least
    COVER_THRESHOLD of `rect`."""
    # By name: Hyprland 0.57 gives special workspaces no "id" (only
    # address/name), so ids would never match a shown scratchpad's windows.
    ws_names = {(mon.get("activeWorkspace") or {}).get("name"),
                (mon.get("specialWorkspace") or {}).get("name")}
    ws_names.discard(None)
    ws_names.discard("")
    boxes = []
    for c in clients:
        if not c.get("mapped") or c.get("hidden"):
            continue
        if (c.get("workspace") or {}).get("name") not in ws_names:
            continue
        if int(c.get("fullscreen") or 0) > 0:
            return "fullscreen window"
        x, y = c["at"]
        w, h = c["size"]
        boxes.append((x, y, x + w, y + h))
    if not boxes:
        return None
    rx, ry, rw, rh = rect
    gx, gy = COVER_GRID
    hit = 0
    for j in range(gy):
        py = ry + (j + 0.5) * rh / gy
        row = [b for b in boxes if b[1] <= py < b[3]]
        if not row:
            continue
        for i in range(gx):
            px = rx + (i + 0.5) * rw / gx
            if any(b[0] <= px < b[2] for b in row):
                hit += 1
    frac = hit / float(gx * gy)
    if frac >= COVER_THRESHOLD:
        return "covered %d%%" % round(frac * 100)
    return None


class MonitorFixed(Gtk.Fixed):
    """A Gtk.Fixed that always asks for exactly the monitor's size.

    Centring moves the full-size terminal widget sideways, so part of it
    sits outside the terminal rect (blank, unpainted cells) or past the
    monitor edge. A plain Fixed grows its request to contain every child, the
    window follows, the layer surface commits a buffer bigger than the
    monitor, and Hyprland scales the whole wallpaper down to fit: the
    "squashed" terminal. Pinning the request keeps the buffer monitor-sized;
    the window clips whatever hangs over its edge."""

    def __init__(self, width, height):
        super().__init__()
        self._size = (width, height)

    def set_monitor_size(self, width, height):
        if (width, height) != self._size:
            self._size = (width, height)
            self.queue_resize()

    def do_get_preferred_width(self):
        return self._size[0], self._size[0]

    def do_get_preferred_height(self):
        return self._size[1], self._size[1]


class Slot:
    """One terminal on one monitor: the VTE, the tint under it and the gate over
    it. `rect` (monitor-local x, y, w, h) is what the tint and gate cover and
    what the terminal centres in; `k` is the terminal's index in the config."""

    __slots__ = ("k", "monitor", "terminal", "tint", "gate", "rect", "child_id", "font_key")

    def __init__(self, k, monitor, terminal, tint, gate):
        self.k = k
        self.monitor = monitor
        self.terminal = terminal
        self.tint = tint
        self.gate = gate
        self.rect = (0, 0, 0, 0)
        self.child_id = 0
        self.font_key = None


class TerminalWallpaper:
    def __init__(self, cfg, cfg_path, debug=False):
        self.cfg = cfg
        self.cfg_path = cfg_path
        self.debug = debug
        # Per monitor i: windows[i], backdrops[i] (the full-monitor click
        # target for bare wallpaper), monitors[i], _destroy_ids[i] and
        # slots[i] (one Slot per configured terminal, in stacking order).
        self.windows = []
        self.backdrops = []
        self.slots = []
        self.monitors = []
        self._destroy_ids = []
        self._slot_of = {}  # Vte.Terminal -> Slot, for every live terminal
        self._theme_bg = None
        self._bar_cache = []
        self.child_pids = {}
        self._reposition_pending = False
        self._rebuild_pending = False
        self._rebuilding = False
        self._monitor_signaled = set()
        self._surface_sizes = {}
        # Pause-when-hidden state. _paused maps terminal -> reason string while
        # its child group is SIGSTOPped (absent/None = running).
        self._paused = {}
        self._locked = False
        self._pause_source = None
        self._ev_sock = None
        self._ev_buf = b""
        self._ev_backoff = 1
        self._ev_retry_source = None
        self._restack_source = None

    def _dbg(self, msg):
        # Best-effort breadcrumb trail (capped); only written when the helper
        # is started with --debug. Default installs leave no log files behind.
        if not self.debug:
            return
        try:
            import time as _t
            p = os.path.expanduser("~/.local/state/terminal-wallpaper-debug.log")
            # One O_NOFOLLOW open atomically rejects symlinked targets
            # (ELOOP -> OSError -> silent skip); fstat/ftruncate on the same
            # fd avoid a separate pathname lookup, so there is no check/open
            # race and the target is never followed.
            flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
            # O_NONBLOCK + S_ISREG: a FIFO planted at the path would otherwise
            # block this open (or the write) and freeze the GTK main loop.
            flags |= getattr(os, "O_NONBLOCK", 0)
            fd = os.open(p, flags, 0o600)
            try:
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode):
                    return
                if st.st_size > 2_000_000:
                    os.ftruncate(fd, 0)
                os.write(fd, ("%.3f %s\n" % (_t.monotonic() % 100000, msg)).encode("utf-8", "replace"))
            finally:
                os.close(fd)
        except Exception:
            pass

    # ------------------------------------------------------------ per monitor
    def build_monitor(self, monitor):
        self._dbg("build_monitor entry")
        geom = self._logical_geometry(monitor)[0]
        mon_w, mon_h = geom.width, geom.height

        win = Gtk.Window()
        win.set_title("terminal-wallpaper")
        win.set_app_paintable(True)
        destroy_id = win.connect("destroy", lambda *a: Gtk.main_quit())

        screen = win.get_screen()
        visual = screen.get_rgba_visual()
        if visual and screen.is_composited():
            win.set_visual(visual)

        GtkLayerShell.init_for_window(win)
        GtkLayerShell.set_namespace(win, "omarchy-terminal-wallpaper")
        # BOTTOM layer: above the QML wallpaper (BACKGROUND layer) by protocol
        # guarantee, below every normal window. Never on BACKGROUND, where the
        # stacking order against the plugin's QML surface would be undefined.
        GtkLayerShell.set_layer(win, GtkLayerShell.Layer.BOTTOM)
        GtkLayerShell.set_monitor(win, monitor)
        # Anchor to every edge except the top. Anchoring the top would let the
        # desktop bar's exclusive zone push us down, leaving a gap behind the
        # (translucent) bar; bottom-anchoring keeps us at the very top so the
        # surface fills the whole monitor including behind the bar.
        for edge in (
            GtkLayerShell.Edge.LEFT,
            GtkLayerShell.Edge.RIGHT,
            GtkLayerShell.Edge.BOTTOM,
        ):
            GtkLayerShell.set_anchor(win, edge, True)
            GtkLayerShell.set_margin(win, edge, 0)
        GtkLayerShell.set_keyboard_mode(win, GtkLayerShell.KeyboardMode.NONE)

        fixed = MonitorFixed(mon_w, mon_h)
        win.add(fixed)

        # Full-screen transparent surface that forces the layer-shell window to
        # the whole monitor. A term-sized child would let bottom-anchoring
        # shrink the surface to the terminal's height and glue it to the bottom
        # of the screen, ignoring posY. It paints nothing, so the QML wallpaper
        # shows through. It is also what receives pointer events on the
        # "wallpaper space" no terminal occupies -- the QML wallpaper behind
        # never sees a click -- so a double-click there opens the menu. Every
        # terminal's own tint and gate cover only that terminal's rect.
        backdrop = Gtk.DrawingArea()
        backdrop.set_size_request(mon_w, mon_h)
        backdrop.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
        backdrop.connect("button-press-event", self._on_button_press)
        fixed.put(backdrop, 0, 0)

        theme = resolve_theme(self.cfg)
        self._theme_bg = Gdk.RGBA(theme["bg"].red, theme["bg"].green, theme["bg"].blue, 1.0)
        # List order is stacking order: each terminal's widgets go on top of
        # the previous terminal's.
        row = [self._build_slot(fixed, visual, monitor, geom, k, tcfg, theme)
               for k, tcfg in enumerate(self.cfg["terminals"])]

        win.show_all()
        idx = len(self.windows)
        self.windows.append(win)
        self.backdrops.append(backdrop)
        self.slots.append(row)
        self.monitors.append(monitor)
        self._destroy_ids.append(destroy_id)
        self._apply_interactive()
        # Record the surface size a fresh build negotiated so a later
        # reposition doesn't re-run the collapse trick on an already-correct
        # window (that would cause an avoidable flicker).
        self._surface_sizes[idx] = (mon_w, mon_h)

        # React to Hyprland scale/resolution changes the way the stock QML
        # background does via Quickshell's reactive screen model. GdkMonitor
        # emits notify::geometry and notify::scale-factor when the wl_output's
        # logical size or scale changes; GdkScreen::monitors-changed covers the
        # rest of a monitor reconfiguration. Connect per-monitor once: the
        # callback finds the monitor's current window index dynamically, so it
        # stays valid across window rebuilds (scale changes).
        if monitor not in self._monitor_signaled:
            monitor.connect("notify::geometry", self._on_monitor_changed, monitor)
            monitor.connect("notify::scale-factor", self._on_monitor_changed, monitor)
            self._monitor_signaled.add(monitor)
        if not getattr(self, "_screen_monitors_connected", False):
            win.get_screen().connect("monitors-changed", self._on_monitors_changed)
            self._screen_monitors_connected = True
        for slot in row:
            self._spawn_when_sized(slot.terminal)

    def _spawn_when_sized(self, terminal, tries=0):
        """Spawn once the terminal has its real allocation.

        show_all() only queues the size request; until the next allocation
        pass VTE still reports its default 80x24 pty, so a program that reads
        its size once at startup (cava) would draw as if the terminal were 24
        rows tall. Poll briefly, then spawn regardless rather than not at all.
        The pending poll is kept in terminal._spawn_poll so a restart or
        rebuild can cancel it; otherwise it would spawn a second child next to
        the one the restart started.
        """
        terminal._spawn_poll = 0
        if terminal not in self._slot_of:
            return GLib.SOURCE_REMOVE  # rebuilt away while we waited
        allocated = (terminal.get_realized()
                     and terminal.get_allocated_width() > 1
                     and terminal.get_allocated_height() > 1
                     and terminal.get_column_count() > 2)
        if allocated or tries >= 40:  # ~2 s
            self.spawn(terminal)
            return GLib.SOURCE_REMOVE
        terminal._spawn_poll = GLib.timeout_add(50, self._spawn_when_sized, terminal, tries + 1)
        return GLib.SOURCE_REMOVE

    def _cancel_spawn_poll(self, terminal):
        if getattr(terminal, "_spawn_poll", 0):
            GLib.source_remove(terminal._spawn_poll)
            terminal._spawn_poll = 0

    def _build_slot(self, fixed, visual, monitor, geom, k, tcfg, theme):
        """Create terminal k's tint, VTE and gate (bottom to top) in `fixed`."""
        # Theme background at this terminal's bgOpacity over its rect only. At
        # opacity 1 the terminal is solid; at 0 it is fully clear. Single flat
        # fill -- no image, no scaling, no animation -- so there is nothing
        # here that can crash the helper during a theme switch.
        tint = Gtk.DrawingArea()
        tint._opacity = tcfg["bgOpacity"]
        tint.connect("draw", self._draw_tint)
        tint.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
        tint.connect("button-press-event", self._on_button_press)
        fixed.put(tint, 0, 0)

        terminal = Vte.Terminal()
        terminal.set_scrollback_lines(0)
        terminal.set_mouse_autohide(True)
        terminal.set_cursor_blink_mode(Vte.CursorBlinkMode.OFF)

        if visual:
            terminal.set_visual(visual)
        # This VTE build never paints cells whose background is the default
        # (regardless of clear-background or alpha), which is ideal here: empty
        # AND erased cells stay see-through so the wallpaper behind shows
        # through, and app erases can never leave an opaque slab. Only
        # explicitly colored cells get painted by VTE.
        terminal.set_clear_background(False)

        font_key = (self.cfg["fontFamily"], int(tcfg["fontSize"]))
        terminal.set_font(Pango.FontDescription("%s %d" % font_key))
        apply_terminal_colors(terminal, theme, tcfg["bgOpacity"])
        terminal._restart_source = 0     # pending autoRestart timer
        terminal._restart_delay = 1.0    # its next backoff step, seconds
        terminal._cursor_timer = 0       # the cursor enforcer's slow beat

        # Transparent gate above the terminal, covering only its rect. It is
        # hidden by default (clickable terminal = on) and only shown when the
        # user turns interaction off, at which point it swallows every pointer
        # event.
        gate = Gtk.EventBox()
        gate.set_no_show_all(True)
        gate.add_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.SCROLL_MASK)
        gate.connect("button-press-event", self._on_gate_press)
        gate.connect("scroll-event", self._on_gate_scroll)

        slot = Slot(k, monitor, terminal, tint, gate)
        slot.font_key = font_key
        slot.child_id = terminal.connect("child-exited", self._on_child_exited)
        terminal.connect("button-press-event", self._on_button_press)
        fixed.put(terminal, 0, 0)
        fixed.put(gate, 0, 0)
        self._slot_of[terminal] = slot

        base, rect, key = self._layout_slot(slot, fixed, geom, tcfg)
        self._center_init(terminal, base, rect, key)
        self._center_place(terminal)
        terminal.connect("contents-changed", self._on_contents_changed)
        return slot

    def _draw_tint(self, tint, cr):
        # The tint widget is exactly its terminal's rect: fill it with the
        # theme background at that terminal's bgOpacity. The rest of the
        # full-screen surface stays transparent so the QML wallpaper behind
        # shows through.
        if tint._opacity <= 0.0:
            return True
        bg = self._theme_bg
        cr.set_source_rgba(bg.red, bg.green, bg.blue, tint._opacity)
        cr.paint()
        return True

    # --------------------------------------------- desktop-bar avoidance
    # GDK's GdkMonitor.get_workarea() does NOT reflect Hyprland layer-shell
    # exclusive zones, so the bar's height never reaches us that way. The bar
    # is a layer surface (namespace "omarchy-bar"); query `hyprctl layers` for
    # its geometry and subtract it from the terminal's vertical axis so output
    # is never hidden under the bar (fullscreen/top). The wallpaper surface
    # stays full-monitor (behind the bar); only the terminal + tint rect avoid.
    def _query_bar_layers(self):
        """Return [(x, y, w, h), ...] for every omarchy-bar layer surface."""
        try:
            out = subprocess.check_output(
                ["hyprctl", "layers", "-j"], timeout=2, stderr=subprocess.DEVNULL)
            data = json.loads(out)
        except Exception as exc:
            self._dbg("query_bar_layers failed: %r" % exc)
            return []
        bars = []
        try:
            for mon in data.values():
                for _level, entries in mon.get("levels", {}).items():
                    for l in entries:
                        if l.get("namespace") == "omarchy-bar":
                            bars.append((l.get("x", 0), l.get("y", 0),
                                         l.get("w", 0), l.get("h", 0)))
        except Exception as exc:
            self._dbg("query_bar_layers parse failed: %r" % exc)
        return bars

    def _bar_insets_for(self, geom):
        """(top, bottom, left, right) insets in pixels, relative to this
        monitor's edges, for omarchy-bar surfaces that overlap it. A bar is
        classified by orientation: a short bar spanning the width is a top or
        bottom bar (vertical inset); a narrow bar spanning the height is a
        left or right bar (horizontal inset). 0 on every axis if no bar."""
        top = bot = left = right = 0
        mon_left = geom.x
        mon_right = geom.x + geom.width
        mon_top = geom.y
        mon_bottom = geom.y + geom.height
        mon_cx = geom.x + geom.width / 2.0
        mon_cy = geom.y + geom.height / 2.0
        for (bx, by, bw, bh) in self._bar_cache or []:
            if not (bx < mon_right and bx + bw > mon_left and by < mon_bottom and by + bh > mon_top):
                continue  # no overlap with this monitor
            # Horizontal bar (top/bottom): spans most of the width, short.
            if bw >= geom.width * 0.5 and bh < geom.height * 0.5:
                if by + bh / 2.0 < mon_cy:
                    top = max(top, (by + bh) - mon_top)
                else:
                    bot = max(bot, mon_bottom - by)
            # Vertical bar (left/right): spans most of the height, narrow.
            elif bh >= geom.height * 0.5 and bw < geom.width * 0.5:
                if bx + bw / 2.0 < mon_cx:
                    left = max(left, (bx + bw) - mon_left)
                else:
                    right = max(right, mon_right - bx)
        return max(0, top), max(0, bot), max(0, left), max(0, right)

    def _logical_geometry(self, monitor):
        """Return (Gdk.Rectangle, ok) for a monitor's logical geometry. GDK's
        GdkMonitor geometry can lag the compositor after a Hyprland scale
        change (the wl_output logical size updates but GDK keeps the old
        value, so a reposition would size the surface wrong), so read the size
        from hyprctl -- which reports physical width/height plus scale -- and
        fall back to GDK on any failure, with ok=False so the caller can retry
        once the compositor settles. The monitor is matched to hyprctl by the
        GDK model id appearing in the connector name or description."""
        model = (monitor.get_model() or "").strip()
        try:
            out = subprocess.check_output(["hyprctl", "monitors", "-j"], timeout=2,
                                          stderr=subprocess.DEVNULL)
            entries = json.loads(out)
            pick = match_hypr_monitor(entries, model)
            if pick is not None:
                s = max(0.001, float(pick.get("scale") or 1))
                rect = Gdk.Rectangle()
                rect.x = int(pick.get("x", 0))
                rect.y = int(pick.get("y", 0))
                rect.width = int(pick.get("width", 0) / s)
                rect.height = int(pick.get("height", 0) / s)
                return rect, True
        except Exception as exc:
            self._dbg("logical_geometry failed: %r" % exc)
        g = monitor.get_geometry()
        return Gdk.Rectangle(g.x, g.y, g.width, g.height), False

    def _compute_geometry(self, monitor, tcfg, geom=None):
        """(full_w, full_h, term_x, term_y, term_w, term_h). full_* is the whole
        monitor (the wallpaper surface renders behind the bar); the terminal
        rect avoids the bar on whichever axes it occupies -- a top/bottom bar
        insets the vertical axis, a left/right bar insets the horizontal axis."""
        if not self._bar_cache:
            self._bar_cache = self._query_bar_layers()
        geom = geom if geom is not None else self._logical_geometry(monitor)[0]
        full_w, full_h = geom.width, geom.height
        top_in, bot_in, left_in, right_in = self._bar_insets_for(geom)
        eff_h = max(1, full_h - top_in - bot_in)
        eff_w = max(1, full_w - left_in - right_in)
        tw = max(1, int(round(eff_w * tcfg["sizeX"] / 100.0)))
        th = max(1, int(round(eff_h * tcfg["sizeY"] / 100.0)))
        tx = int(round(left_in + eff_w * tcfg["posX"] / 100.0))
        ty = int(round(top_in + eff_h * tcfg["posY"] / 100.0))
        return full_w, full_h, tx, ty, tw, th

    def _cell_aligned_rect(self, tx, ty, tw, th, top_in, bot_in, left_in, right_in,
                           cell_w, cell_h):
        """Round the terminal widget to exact VTE cell multiples and align the
        grid flush to the bar-adjacent edge. VTE aligns its cell grid to the
        widget's top-left, so any sub-cell remainder normally lands on the
        bottom/right -- which, for a bottom or right bar, is right next to the
        bar and reads as a "gap of nothing" (tint without text). By rounding to
        whole cells and shifting the widget so the grid's bar-adjacent edge
        sits exactly on the bar, the remainder is pushed to the opposite
        (non-bar) side, where it is invisible. The tint still covers the full
        rect (tx,ty,tw,th); only the terminal widget is shrunk to whole cells
        and shifted."""
        if cell_w and cell_w > 0:
            cols = max(1, int(tw // cell_w))
            term_w = cols * cell_w
        else:
            term_w = tw
        if cell_h and cell_h > 0:
            rows = max(1, int(th // cell_h))
            term_h = rows * cell_h
        else:
            term_h = th
        # Right bar -> right-align (leftover on the left). Else left-align.
        term_x = tx + (tw - term_w) if right_in > 0 else tx
        # Bottom bar -> bottom-align (leftover on top). Else top-align.
        term_y = ty + (th - term_h) if bot_in > 0 else ty
        return term_x, term_y, term_w, term_h

    # --------------------------------------- reactive geometry (scale etc.)
    def _on_monitor_changed(self, _monitor, pspec, mon):
        # A Hyprland scale change stalls IPC for a moment and GDK's monitor
        # geometry can lag the new logical size, so defer until the compositor
        # settles, then REBUILD the surfaces: gtk-layer-shell cannot reliably
        # resize an anchored surface across a scale jump (the window allocation
        # is pinned to the last configured size), but a freshly-created surface
        # is always negotiated at the monitor's current logical size. Geometry/
        # resolution changes are safe to reflow in place.
        if pspec and pspec.name == "scale-factor":
            self._schedule_rebuild(defer_ms=2000)
        else:
            self._schedule_reposition()

    def _on_monitors_changed(self, _screen):
        # A monitor reconfiguration (scale, resolution, layout) -- recompute
        # every surface in place. Coalesced so a multi-monitor reconfig that
        # fires several signals lands as one pass.
        self._schedule_reposition()

    def _schedule_reposition(self, defer_ms=0):
        if self._reposition_pending:
            return
        self._reposition_pending = True
        if defer_ms and defer_ms > 0:
            GLib.timeout_add(defer_ms, self._reposition_all)
        else:
            GLib.idle_add(self._reposition_all)

    def _schedule_rebuild(self, defer_ms=0):
        if getattr(self, "_rebuild_pending", False):
            return
        self._rebuild_pending = True
        if defer_ms and defer_ms > 0:
            GLib.timeout_add(defer_ms, self._rebuild_all)
        else:
            GLib.idle_add(self._rebuild_all)

    def _rebuild_all(self):
        """Scale changed: rebuild every monitor's surface from scratch. Fresh
        surfaces always negotiate at the monitor's current logical size, which
        the in-place resize never managed reliably across scale jumps."""
        self._rebuild_pending = False
        self._bar_cache = self._query_bar_layers()
        monitors = list(self.monitors)
        for mon in monitors:
            self._rebuild_monitor(self.monitors.index(mon))
        self._reposition_all()

    def _rebuild_monitor(self, idx):
        mon = self.monitors[idx]
        win = self.windows[idx]
        win.disconnect(self._destroy_ids[idx])
        for slot in self.slots[idx]:
            terminal = slot.terminal
            terminal.disconnect(slot.child_id)
            self._cancel_restart(terminal)
            self._cancel_spawn_poll(terminal)
            self._resume_terminal(terminal)
            # Destroying the widget only hangs up the pty; a descendant that
            # ignores SIGHUP would outlive it untracked, and the rebuilt
            # surface would start a second copy beside it.
            self._kill_child(terminal)
            self.child_pids.pop(terminal, None)
            del self._slot_of[terminal]
        self._rebuilding = True
        try:
            win.destroy()
        finally:
            self._rebuilding = False
        for lst in (self.windows, self.backdrops, self.slots, self.monitors,
                    self._destroy_ids):
            del lst[idx]
        self.build_monitor(mon)

    def _reposition_all(self):
        self._reposition_pending = False
        # Bar height can change with the theme/font; re-query before
        # repositioning so the terminal tracks the bar.
        self._bar_cache = self._query_bar_layers()
        for i in range(len(self.windows)):
            self._reposition(i)
        # If hyprctl was unreachable (scale-change IPC freeze) the geometry may
        # have fallen back to stale GDK values; retry once the compositor
        # settles so the surface renegotiates to the correct size.
        if not getattr(self, "_last_geom_ok", True):
            GLib.timeout_add(1500, self._reposition_all)

    def _layout_slot(self, slot, fixed, geom, tcfg):
        """Size and place one terminal's tint and gate for monitor geometry
        `geom`. Returns (base, rect, key): the VTE widget's unshifted top-left,
        the rect (x, y, w, h) it centres in, and a key that changes when either
        does. The VTE widget itself is moved by the centring code."""
        mw, mh, tx, ty, tw, th = self._compute_geometry(slot.monitor, tcfg, geom)
        t, b, l, r = self._bar_insets_for(geom)
        terminal = slot.terminal
        cell_w = terminal.get_char_width() or 0
        cell_h = terminal.get_char_height() or 0
        term_x, term_y, term_w, term_h = self._cell_aligned_rect(
            tx, ty, tw, th, t, b, l, r, cell_w, cell_h)
        self._dbg("layout k=%d geom=%dx%d insets=T%d B%d L%d R%d cell=%dx%d tx=%d ty=%d tw=%d th=%d -> term=%dx%d at(%d,%d)"
                  % (slot.k, mw, mh, t, b, l, r, cell_w, cell_h, tx, ty, tw, th, term_w, term_h, term_x, term_y))
        for widget in (slot.tint, slot.gate):
            widget.set_size_request(tw, th)
            fixed.move(widget, tx, ty)
        terminal.set_size_request(term_w, term_h)
        slot.rect = (tx, ty, tw, th)
        return ((term_x, term_y), (tx, ty, tw, th),
                (term_x, term_y, term_w, term_h, tx, ty, tw, th))

    def _reposition(self, i):
        """Recompute every terminal's geometry on monitor i from its CURRENT
        geometry (logical pixels, which already account for scale) and apply
        it in place: full-screen backdrop, each terminal's size + position with
        insets, tint and gate rects. A terminal's vertical axis avoids the
        desktop bar; the full-screen surface stays behind it. No VTE respawn,
        no layer-surface teardown."""
        if i >= len(self.windows) or i >= len(self.monitors):
            return
        win = self.windows[i]
        fixed = win.get_child()
        geom, geom_ok = self._logical_geometry(self.monitors[i])
        self._last_geom_ok = geom_ok
        mw, mh = geom.width, geom.height
        # Update the content size requests FIRST: the window's minimum size
        # comes from its children, so if the backdrop still requests the old
        # (larger) size the window can never shrink. Then renegotiate the
        # layer surface: gtk-layer-shell locks the window allocation to the
        # compositor's configured surface size, so a plain set_size_request or
        # resize is ignored. Per the library docs, set the request and then
        # resize to 1x1 to force re-allocation to the new request -- collapse
        # to a tiny size first so the allocation actually changes, making both
        # grow and shrink renegotiate the surface. Anchors on opposite edges
        # override the request on those axes -- we only anchor the bottom, so
        # the height comes from the request while left+right force the width
        # to the monitor.
        self.backdrops[i].set_size_request(mw, mh)
        fixed.set_monitor_size(mw, mh)
        tcfgs = self.cfg["terminals"]
        placed = [(slot,) + self._layout_slot(slot, fixed, geom, tcfgs[slot.k])
                  for slot in self.slots[i]]
        sizes = self._surface_sizes
        if sizes.get(i) != (mw, mh):
            win.set_size_request(1, 1)
            win.resize(1, 1)
            win.set_size_request(mw, mh)
            win.resize(1, 1)
            sizes[i] = (mw, mh)
        for slot, base, rect, key in placed:
            terminal = slot.terminal
            terminal._center_base = base
            terminal._center_rect = rect
            # Keep the offset through bar/scale changes: re-derive it from the
            # box already measured, against the new geometry; a changed grid or
            # rect measures afresh.
            self._center_apply(terminal, place=False)
            if key != terminal._center_geom:
                self._center_begin(terminal)
            terminal._center_geom = key
            self._center_place(terminal)
            slot.tint.queue_draw()

    # -------------------------------------------------- live re-apply (SIGHUP)
    def reload(self, *args):
        """Re-read settings + theme and apply in place. SIGHUP is sent by the
        plugin whenever the shell's Color singleton changes (the same event
        stock's UI reacts to) or when the settings file changes. The layer
        surface is never torn down -- that is the black flash -- unless the
        number of terminals changed; otherwise only a terminal whose command,
        font, size or runId changed respawns its VTE child."""
        self._dbg("reload entry")
        try:
            fresh = load_config(self.cfg_path, strict=True)
        except Exception as exc:
            print("term-bg: config re-read failed: %s" % exc, file=sys.stderr)
            return
        old = self.cfg
        if fresh["debug"] != old["debug"]:
            # --debug is fixed at process spawn, so a toggle needs a fresh
            # process: exit and let omarchy-shell relaunch us with the flag.
            self._kill_all_children()  # os._exit skips run()'s cleanup
            os._exit(0)
        respawn = terminals_to_respawn(old, fresh)
        self.cfg = fresh
        if respawn is None:
            # Terminals were added or removed: every monitor needs its widget
            # stack rebuilt, which is the scale-change path.
            self._rebuild_all()
            return

        theme = resolve_theme(fresh)
        self._theme_bg = Gdk.RGBA(theme["bg"].red, theme["bg"].green, theme["bg"].blue, 1.0)

        # The bar height tracks the theme/font; re-query before repositioning so
        # the terminals stay clear of it after a theme switch.
        self._bar_cache = self._query_bar_layers()

        # Theme + font go on first: the cell size they set is what the
        # geometry shared with the scale-change path rounds each terminal to.
        for i, row in enumerate(self.slots):
            for slot in row:
                tcfg = fresh["terminals"][slot.k]
                terminal = slot.terminal
                apply_terminal_colors(terminal, theme, tcfg["bgOpacity"])
                slot.tint._opacity = tcfg["bgOpacity"]
                font_key = (fresh["fontFamily"], int(tcfg["fontSize"]))
                if font_key != slot.font_key:
                    terminal.set_font(Pango.FontDescription("%s %d" % font_key))
                    slot.font_key = font_key
            self._reposition(i)
        self._apply_interactive()
        # Pause when covered may have been switched.
        self._schedule_pause_recompute()

        for row in self.slots:
            for slot in row:
                if slot.k in respawn:
                    self._restart_terminal(slot.terminal)

    # ---------------------------------------------------- centre the output
    def _center_init(self, terminal, base, rect, geom):
        terminal._center_base = base      # unshifted widget top-left (px)
        terminal._center_rect = rect      # tint rect (x, y, w, h) to centre in
        terminal._center_geom = geom
        terminal._center_box = None       # union of boxes since spawn / resize
        terminal._center_off = (0, 0)
        terminal._center_src = 0          # pending throttle timer

    def _center_place(self, terminal):
        fixed = terminal.get_parent()
        if fixed is None:
            return
        bx, by = terminal._center_base
        dx, dy = terminal._center_off
        fixed.move(terminal, bx + dx, by + dy)

    def _center_begin(self, terminal):
        """Forget the old box and measure again."""
        terminal._center_box = None
        self._center_schedule(terminal)

    def _center_clear(self, terminal):
        """Zero the offset (the screen was just reset)."""
        terminal._center_box = None
        if terminal._center_off != (0, 0):
            terminal._center_off = (0, 0)
            self._center_place(terminal)

    def _center_schedule(self, terminal):
        if terminal._center_src:
            return
        terminal._center_src = GLib.timeout_add(
            CENTER_THROTTLE_MS, self._center_measure, terminal)

    def _on_contents_changed(self, terminal):
        # A box that already fills the grid cannot grow, so stop measuring.
        box = terminal._center_box
        if (box is not None and box[0] == 0 and box[1] == 0
                and box[2] >= terminal.get_column_count() - 1
                and box[3] >= terminal.get_row_count() - 1):
            return
        self._center_schedule(terminal)

    def _center_measure(self, terminal):
        terminal._center_src = 0
        if terminal not in self._slot_of:
            return GLib.SOURCE_REMOVE
        try:
            box = self._measure_box(terminal)
        except Exception as exc:
            self._dbg("center measure failed: %r" % exc)
            return GLib.SOURCE_REMOVE
        if box is not None:
            terminal._center_box = union_box(terminal._center_box, box)
            self._center_apply(terminal)
        return GLib.SOURCE_REMOVE

    def _center_apply(self, terminal, place=True):
        box = terminal._center_box
        if box is None:
            return
        cw = terminal.get_char_width()
        ch = terminal.get_char_height()
        if not cw or not ch:
            return
        off = center_offset(box, (cw, ch), terminal._center_base, terminal._center_rect)
        if off != terminal._center_off:
            self._dbg("center box=%r cell=%dx%d off=%r" % (box, cw, ch, off))
            terminal._center_off = off
            if place:
                self._center_place(terminal)

    def _measure_box(self, terminal):
        """Bounding box of what is currently drawn on the visible screen."""
        cols = terminal.get_column_count()
        rows = terminal.get_row_count()
        # get_text_format returns exactly the visible rows. (The vadjustment
        # cannot be used to find them: with scrollback_lines=0 it never
        # updates.)
        text = terminal.get_text_format(Vte.Format.TEXT) or ""
        lines = split_screen_rows(text, cols)[:rows]
        box = text_box(lines, None)
        if box is None:
            return None
        # The cursor row is an absolute buffer row but the screen's first
        # absolute row is unknown, so find it: the window of `rows` buffer rows
        # ending at or after the cursor whose text equals the visible text.
        _col, cur = terminal.get_cursor_position()
        cache = {}

        def buffer_row(r):
            if r not in cache:
                got = terminal.get_text_range_format(Vte.Format.TEXT, r, 0, r, cols - 1)[0]
                cache[r] = (got or "").rstrip()
            return cache[r]

        want = [ln.rstrip() for ln in lines]
        for top in range(cur, max(-1, cur - rows), -1):
            if all(buffer_row(top + j) == want[j] for j in range(len(want))):
                return text_box(lines, cur - top)
        return box

    # -------------------------------------------------------------- cursor
    def _start_cursor_enforcer(self, terminal):
        """Drive cursor visibility with DECTCEM (\\e[?25l / \\e[?25h).

        This is the standard hide mechanism every shell uses; VTE's color
        API cannot hide the cursor because an unfocused terminal draws it
        as an outline whose stroke ignores the cursor colors' alpha.
        """
        visible = bool(self.cfg["cursorVisible"])
        seq = b"\x1b[?25h" if visible else b"\x1b[?25l"

        def feed_once():
            terminal.feed(seq)
            return False

        GLib.timeout_add(400, feed_once)
        if terminal._cursor_timer:
            return  # the slow beat already runs; a respawn must not stack another

        # Re-assert on a slow beat, consulting the LIVE config so the toggle
        # applies without any restart.
        def keep_hidden():
            if terminal not in self._slot_of or not terminal.get_has_window():
                terminal._cursor_timer = 0
                return False
            vis = bool(self.cfg["cursorVisible"])
            cur = b"\x1b[?25h" if vis else b"\x1b[?25l"
            if getattr(terminal, "_last_cursor_seq", None) != cur:
                terminal.feed(cur)
                terminal._last_cursor_seq = cur
            return True

        terminal._cursor_timer = GLib.timeout_add_seconds(2, keep_hidden)

    # -------------------------------------------------------------- spawn
    def spawn(self, terminal):
        argv = ["bash", "-lc", self.cfg["terminals"][self._slot_of[terminal].k]["command"]]
        try:
            ok, pid = terminal.spawn_sync(
                Vte.PtyFlags.DEFAULT,
                os.path.expanduser("~"),
                argv,
                None,
                GLib.SpawnFlags.DEFAULT,
                None,
                None,
            )
            if ok and pid:
                self.child_pids[terminal] = pid
                # A fresh child runs; re-evaluate shortly in case it is already hidden.
                self._paused.pop(terminal, None)
                self._schedule_pause_recompute()
                self._start_cursor_enforcer(terminal)
                self._center_begin(terminal)
            elif ok:
                print("term-bg: spawn returned no pid", file=sys.stderr)
        except GLib.Error as exc:
            print("term-bg: spawn failed: %s" % exc, file=sys.stderr)

    def _restart_terminal(self, terminal):
        """Kill this terminal's child and run its command again on a cleared
        screen. The other terminals are untouched."""
        self._cancel_restart(terminal)
        self._cancel_spawn_poll(terminal)
        self._resume_terminal(terminal)  # SIGKILL works on a stopped child too; this lets its descendants see the hangup
        self._kill_child(terminal)
        terminal.reset(True, True)
        self._center_clear(terminal)  # screen is blank again; the new output is re-measured
        self.spawn(terminal)

    def _kill_child(self, terminal):
        """SIGKILL the terminal child's whole process group, so whatever the
        command backgrounded dies with it (killing only the bash pid leaves
        children that ignore SIGHUP running, and the respawn would stack a
        second copy). Same guard as _signal_group: never our own group."""
        pid = self.child_pids.get(terminal)
        if not pid:
            return
        try:
            pgid = os.getpgid(pid)
        except ProcessLookupError:
            # The leader is already reaped. VTE children lead their own
            # session, so the group id is the child's pid, and the group
            # outlives its leader while any member remains.
            pgid = pid
        except OSError as exc:
            self._dbg("kill_child getpgid %s failed: %r" % (pid, exc))
            pgid = None
        if pgid is not None and pgid != os.getpgrp():
            try:
                os.killpg(pgid, signal.SIGKILL)
                return
            except ProcessLookupError:
                return
            except OSError as exc:
                self._dbg("kill_child group %s failed: %r" % (pgid, exc))
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    def _kill_all_children(self):
        """Every exit path: resume (a stopped group must not be left behind)
        and kill each terminal's process group."""
        for terminal in list(self.child_pids):
            self._resume_terminal(terminal)
            self._kill_child(terminal)
        self.child_pids.clear()

    def _cancel_restart(self, terminal):
        if terminal._restart_source:
            GLib.source_remove(terminal._restart_source)
            terminal._restart_source = 0

    def _on_child_exited(self, terminal, _status):
        if self._rebuilding:
            return
        if terminal not in self._slot_of:
            return
        self.child_pids.pop(terminal, None)
        self._paused.pop(terminal, None)
        if not self.cfg["autoRestart"]:
            return
        if terminal._restart_source:
            return
        # Backoff is per terminal: one crash-looping command must not slow
        # down (or respawn) the others.
        delay_ms = int(min(30.0, terminal._restart_delay) * 1000)
        terminal._restart_delay = min(30.0, terminal._restart_delay * 1.5)
        terminal._restart_source = GLib.timeout_add(delay_ms, self._respawn, terminal)

    def _respawn(self, terminal):
        terminal._restart_source = 0
        if terminal in self._slot_of:
            self.spawn(terminal)
        return GLib.SOURCE_REMOVE

    def _on_button_press(self, widget, event):
        # Double-click on a terminal, its tint or the bare wallpaper opens the
        # config menu. Single clicks fall through to the terminal (e.g.
        # clicking around a TUI); the QML wallpaper's MouseArea never fires
        # because the full-screen transparent surface sits above it.
        if event.type == Gdk.EventType.DOUBLE_BUTTON_PRESS and event.button == 1:
            self._open_menu_at(widget, event)
            return True
        return False

    def _on_gate_press(self, gate, event):
        # When 'clickable terminal' is off this gate sits above its terminal
        # and swallows every pointer event so a TUI like btop can't be poked.
        # Single clicks do nothing; double-clicks still open the menu.
        self._on_button_press(gate, event)
        return True

    def _on_gate_scroll(self, _gate, _event):
        return True

    def _open_menu_at(self, widget, event):
        """Open the menu on the tab of the topmost terminal under the click.
        Which widget got the event does not decide it: a terminal's blank
        cells reach past its rect when centring shifts it, and the gate and
        tint of a lower terminal sit under the upper ones. The click's
        position in the monitor's coordinates against the rects does."""
        fixed = widget.get_parent()
        i = self.windows.index(widget.get_toplevel())
        pos = widget.translate_coordinates(fixed, int(event.x), int(event.y))
        k = terminal_at([s.rect for s in self.slots[i]], *pos) if pos else None
        self.open_menu(k)

    def _apply_interactive(self):
        """Honor each terminal's 'clickable terminal' setting. When off, a
        transparent EventBox above the terminal, covering its rect, swallows
        clicks/scroll (no TUI interaction), while the double-click menu still
        opens. When on, the gate is hidden and the terminal receives clicks as
        usual. The compositor already denies keyboard focus
        (KeyboardMode.NONE), so this fully deactivates the terminal."""
        tcfgs = self.cfg["terminals"]
        for row in self.slots:
            for slot in row:
                slot.gate.set_visible(not tcfgs[slot.k]["interactive"])
        self._dbg("interactive=%s" % [t["interactive"] for t in tcfgs])

    def open_menu(self, k=None):
        """Open the settings menu, on terminal k's tab (None: wherever it was)."""
        argv = ["omarchy-shell", "-q", "terminal-wallpaper"]
        argv += ["open"] if k is None else ["openTerminal", str(k)]
        try:
            subprocess.Popen(
                argv,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception as exc:  # noqa: BLE001
            print("term-bg: open-menu failed: %s" % exc, file=sys.stderr)

    def _kill_stale_instances(self):
        """Only one helper may own the desktop's terminal layer. The shell
        spawns this script as a child Process, but when quickshell itself is
        killed/restarted the child is orphaned instead of terminated -- and
        the fresh shell then spawns a second helper, leaving two full-screen
        VTE surfaces stacked (double text). Scan /proc for another helper
        and SIGTERM it before we create our own surfaces. A match is a python
        interpreter running exactly this script, owned by us: an editor or
        pager with a file called term-bg.py open is never touched."""
        me = os.getpid()
        uid = os.getuid()
        killed = []
        for entry in os.listdir("/proc"):
            if not entry.isdigit():
                continue
            pid = int(entry)
            if pid == me:
                continue
            try:
                if os.stat("/proc/%d" % pid).st_uid != uid:
                    continue
                with open("/proc/%d/cmdline" % pid, "rb") as fh:
                    parts = [os.fsdecode(p) for p in fh.read().split(b"\0")]
                cwd = os.readlink("/proc/%d/cwd" % pid)
            except Exception:
                continue  # vanished or not ours to read
            if not is_helper_cmdline(parts, cwd):
                continue
            try:
                os.kill(pid, signal.SIGTERM)
                killed.append(pid)
            except Exception:
                pass
        if killed:
            self._dbg("killed stale helper instances: %s" % killed)
            time.sleep(0.3)  # let them exit before our layer surfaces map

    def run(self):
        self._dbg("run() entry, registering SIGHUP")
        self._kill_stale_instances()
        signal.signal(signal.SIGINT, lambda *a: Gtk.main_quit())
        signal.signal(signal.SIGTERM, lambda *a: Gtk.main_quit())
        # SIGHUP = "re-apply in place" from the plugin (settings change, or a
        # theme switch via the shell's Color singleton). The gi binding's
        # GLib.unix_signal_add is deprecated and, in this pygobject/Python
        # combo, never actually fires the callback -- so every SIGHUP was
        # silently dropped and the helper never repositioned/reloaded after
        # startup. GLibUnix.signal_add is the supported replacement and fires
        # reliably. Returning SOURCE_CONTINUE keeps it armed for every nudge.
        GLibUnix.signal_add(
            GLib.PRIORITY_DEFAULT, signal.SIGHUP, self._on_sighup
        )
        # Lock state from the plugin (see the SIG_IGN guard at the top of the
        # file for why the handlers only exist from here on).
        GLibUnix.signal_add(
            GLib.PRIORITY_DEFAULT, signal.SIGUSR1, self._on_sigusr1
        )
        GLibUnix.signal_add(
            GLib.PRIORITY_DEFAULT, signal.SIGUSR2, self._on_sigusr2
        )
        self._connect_events()
        # Bar position/size changes (e.g. moving the bar from top to left)
        # don't fire any GdkMonitor or shell signal we can hook, so poll
        # `hyprctl layers` at a low frequency and reposition only when the bar
        # geometry actually changed. A single subprocess every 2s; the
        # comparison short-circuits the reposition when nothing moved.
        GLib.timeout_add_seconds(2, self._bar_watchdog_tick)
        try:
            Gtk.main()
        finally:
            # Never leave the wallpaper's children stopped or running behind us.
            self._kill_all_children()

    def _on_sighup(self):
        self._dbg("SIGHUP received")
        GLib.idle_add(self.reload)
        return GLib.SOURCE_CONTINUE

    def _bar_watchdog_tick(self):
        fresh = self._query_bar_layers()
        if fresh != self._bar_cache:
            self._dbg("bar moved: %s -> %s" % (self._bar_cache, fresh))
            self._bar_cache = fresh
            for i in range(len(self.windows)):
                self._reposition(i)
        self._recompute_pause()  # floating-window drags emit no Hyprland event
        return True

    # ------------------------------------------------------ pause when hidden
    def _signal_group(self, terminal, sig):
        """Signal the terminal child's process group (VTE children are session
        leaders, so pgid == pid; read it back anyway and never touch our own
        group). True when the signal was sent."""
        pid = self.child_pids.get(terminal)
        if not pid:
            return False
        try:
            pgid = os.getpgid(pid)
            if pgid == os.getpgrp():
                return False
            os.killpg(pgid, sig)
            return True
        except ProcessLookupError:
            return False
        except OSError as exc:
            self._dbg("signal_group %s failed: %r" % (sig, exc))
            return False

    def _apply_pause(self, slot, reason):
        """Move one terminal to `reason` (None = run). Signals only on a
        paused<->running transition."""
        terminal = slot.terminal
        was = self._paused.get(terminal)
        if reason == was:
            return
        if (reason is None) == (was is None):
            self._paused[terminal] = reason  # still paused, different cause
            return
        where = "%s k=%d" % (slot.monitor.get_model(), slot.k)
        if reason is not None:
            if self._signal_group(terminal, signal.SIGSTOP):
                self._paused[terminal] = reason
                self._dbg("pause %s: %s" % (where, reason))
        else:
            self._signal_group(terminal, signal.SIGCONT)
            self._paused.pop(terminal, None)
            self._dbg("resume %s (was: %s)" % (where, was))
            # A one-shot command frozen mid-print finishes now, after its
            # settle window closed; measure again or the box stays partial
            # (full width, short height: centred across, not down).
            self._center_begin(terminal)

    def _resume_terminal(self, terminal):
        if self._paused.pop(terminal, None) is not None:
            self._signal_group(terminal, signal.SIGCONT)

    def _resume_all(self):
        for terminal in list(self._paused):
            self._resume_terminal(terminal)

    def _pause_reason_for(self, slot, mons, clients):
        model = (slot.monitor.get_model() or "").strip()
        mon = match_hypr_monitor(mons, model)
        if mon is None:
            return None
        if not mon.get("dpmsStatus", True):
            return "monitor DPMS off"
        tx, ty, tw, th = slot.rect
        rect = (int(mon.get("x", 0)) + tx, int(mon.get("y", 0)) + ty, tw, th)
        return cover_reason(mon, clients, rect)

    def _recompute_pause(self):
        slots = [slot for row in self.slots for slot in row]
        n = len(slots)
        if n == 0:
            return
        reasons = None
        if not self.cfg["pauseWhenCovered"]:
            reasons = [None] * n  # the user wants it running even when hidden
        elif self._locked:
            reasons = [LOCKED_REASON] * n
        else:
            try:
                mons = hypr_request("j/monitors")
                clients = hypr_request("j/clients")
                reasons = [self._pause_reason_for(s, mons, clients) for s in slots]
            except Exception as exc:  # IPC down or unexpected JSON shape
                self._dbg("pause recompute failed: %r" % exc)
        if reasons is None:
            # Leave states as they are -- except a lock pause, which must not
            # outlive the unlock just because Hyprland did not answer.
            reasons = []
            for s in slots:
                cur = self._paused.get(s.terminal)
                reasons.append(None if cur == LOCKED_REASON else cur)
        for slot, reason in zip(slots, reasons):
            self._apply_pause(slot, reason)

    def _schedule_pause_recompute(self):
        # Window events arrive in bursts (a workspace switch emits several);
        # coalesce them into one query pass.
        if self._pause_source is None:
            self._pause_source = GLib.timeout_add(PAUSE_DEBOUNCE_MS, self._on_pause_timer)

    def _on_pause_timer(self):
        self._pause_source = None
        self._recompute_pause()
        return GLib.SOURCE_REMOVE

    def _on_sigusr1(self):
        self._dbg("SIGUSR1: session locked")
        self._locked = True
        self._recompute_pause()
        return GLib.SOURCE_CONTINUE

    def _on_sigusr2(self):
        self._dbg("SIGUSR2: session unlocked")
        self._locked = False
        self._recompute_pause()
        return GLib.SOURCE_CONTINUE

    # --------------------------------------------------- Hyprland event socket
    def _connect_events(self):
        self._ev_retry_source = None
        path = _hypr_socket_path(".socket2.sock")
        if path is None:
            self._dbg("no Hyprland instance in the environment; pause/restack events off")
            return GLib.SOURCE_REMOVE
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.connect(path)
            sock.setblocking(False)
        except OSError as exc:
            sock.close()
            self._dbg("event socket connect failed: %r" % exc)
            self._schedule_event_reconnect()
            return GLib.SOURCE_REMOVE
        self._ev_sock = sock
        self._ev_buf = b""
        self._ev_backoff = 1
        GLib.io_add_watch(sock.fileno(), GLib.PRIORITY_DEFAULT,
                          GLib.IO_IN | GLib.IO_ERR | GLib.IO_HUP, self._on_hypr_events)
        # Events were not observed while disconnected.
        self._schedule_pause_recompute()
        return GLib.SOURCE_REMOVE

    def _schedule_event_reconnect(self):
        if self._ev_retry_source is not None:
            return
        delay = self._ev_backoff
        self._ev_backoff = min(30, delay * 2)
        self._ev_retry_source = GLib.timeout_add_seconds(delay, self._connect_events)

    def _on_hypr_events(self, _fd, cond):
        closed = bool(cond & (GLib.IO_ERR | GLib.IO_HUP))
        if cond & GLib.IO_IN:
            try:
                while True:
                    chunk = self._ev_sock.recv(65536)
                    if not chunk:
                        closed = True
                        break
                    self._feed_events(chunk)
            except BlockingIOError:
                pass  # drained
            except OSError:
                closed = True
        if not closed:
            return GLib.SOURCE_CONTINUE
        self._dbg("event socket closed; reconnecting")
        try:
            self._ev_sock.close()
        except OSError:
            pass
        self._ev_sock = None
        self._schedule_event_reconnect()
        return GLib.SOURCE_REMOVE

    def _feed_events(self, chunk):
        """Split the byte stream into `name>>data` lines; a read can end
        mid-line, so the tail stays buffered for the next one."""
        lines = (self._ev_buf + chunk).split(b"\n")
        self._ev_buf = lines.pop()
        if len(self._ev_buf) > 65536:
            self._ev_buf = b""  # no real event is this long; resync on the next newline
        for raw in lines:
            name, _sep, data = raw.decode("utf-8", "replace").partition(">>")
            self._handle_event(name, data)

    def _handle_event(self, name, data):
        if name.startswith(PAUSE_EVENT_PREFIXES):
            self._schedule_pause_recompute()
        elif name == "openlayer" and data == INTRO_COVER_NAMESPACE:
            self._schedule_restack()

    # ------------------------------------------- stay above the theme-intro cover
    # The intro cover maps later on the same BOTTOM layer, so it stacks above
    # us. Hyprland appends a layer surface to the end of the target layer's
    # list when its layer changes (CLayerSurface::onCommit), and later entries
    # render on top. So hop to BACKGROUND and back: the surface is never
    # unmapped (that is the black flash) and re-enters BOTTOM last.
    def _schedule_restack(self):
        # Hop straight away: every millisecond before it is spent under the
        # cover. A burst of events while a hop is under way is one hop.
        if self._restack_source is None:
            self._restack_down()

    def _restack_down(self):
        self._dbg("restack: intro cover mapped, hopping to BACKGROUND")
        for win in self.windows:
            GtkLayerShell.set_layer(win, GtkLayerShell.Layer.BACKGROUND)
        self._restack_source = GLib.timeout_add(RESTACK_STEP_MS, self._restack_up)
        return GLib.SOURCE_REMOVE

    def _restack_up(self):
        for win in self.windows:
            GtkLayerShell.set_layer(win, GtkLayerShell.Layer.BOTTOM)
        self._restack_source = None
        self._dbg("restack: back on BOTTOM")
        return GLib.SOURCE_REMOVE

    def _startup_recheck(self):
        """The helper can start before omarchy-bar has committed its layer
        surface, so the first `hyprctl layers` query sees no bar and the
        terminal lands at y=0 (under the bar). Re-query and reposition a few
        times until the bar shows up, then stop."""
        self._bar_cache = self._query_bar_layers()
        self._reposition_all()
        self._startup_retries = getattr(self, "_startup_retries", 0) + 1
        if not self._bar_cache and self._startup_retries < 6:
            return True  # bar not mapped yet; keep retrying
        return False


def _die_with_parent():
    """Never outlive the shell: the kernel sends us SIGTERM (which runs the
    normal Gtk.main_quit cleanup) when the spawning process dies. If it
    already died before the prctl took effect we were reparented, so exit
    now. PR_SET_PDEATHSIG = 1."""
    parent = os.getppid()
    try:
        import ctypes
        if ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGTERM, 0, 0, 0) != 0:
            raise OSError(ctypes.get_errno(), "prctl(PR_SET_PDEATHSIG) failed")
    except (OSError, AttributeError) as exc:
        print("term-bg: cannot set parent-death signal: %s" % exc, file=sys.stderr)
    if parent == 1 or os.getppid() != parent:
        sys.exit(0)


def main():
    _die_with_parent()
    sys.stderr = _CappedStderr(sys.stderr)  # bound our diagnostics before anything prints
    GLib.log_set_writer_func(_bound_glib_log)  # route C g_log through the cap too

    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="", help="path to JSON config file")
    parser.add_argument("--debug", action="store_true",
                        help="write debug breadcrumbs to ~/.local/state/terminal-wallpaper-debug.log")
    args = parser.parse_args()

    cfg = load_config(args.config)
    app = TerminalWallpaper(cfg, args.config, debug=args.debug)

    display = Gdk.Display.get_default()
    n = display.get_n_monitors()
    for i in range(n):
        monitor = display.get_monitor(i)
        if monitor:
            app.build_monitor(monitor)
    # The bar may not be mapped yet when the helper starts; re-check shortly.
    GLib.timeout_add_seconds(2, app._startup_recheck)
    app.run()


if __name__ == "__main__":
    main()
