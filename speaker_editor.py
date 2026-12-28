#!/usr/bin/env python3
"""Speaker Editor 3.19: interactive editor for WhisperAI HTML transcripts."""

import argparse
import bisect
import curses
import html
import json
import locale
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import textwrap
import time
import urllib.parse

VERSION = "3.19"

# ==============================================================================
# USER SETTINGS
# ==============================================================================
# Directory where your local MP3 audio files are stored.
# The script extracts the filename from the HTML <a href=".../*.mp3#t=..."> link.
DEFAULT_MP3_DIR = "/mnt/oth-mp3"

# Preferred audio player backend: "auto" (prefers mpv, then vlc), "mpv", or "vlc"
DEFAULT_PLAYER = "auto"
# ==============================================================================

# Matches speaker IDs inside [ ... ]: while preserving any inner tags (e.g. <font ...>, <span ...>)
# and ignoring timestamp brackets like [00:08:58 --> 00:08:58]</a> or [<a href="...">00:00:26</a> --> 00:00:30].
SPEAKER_RE = re.compile(
    r'(?P<prefix>\[(?:<[^>]+>)*)'
    r'(?P<speaker>(?![^\]]*--(?:&gt;|>))[^\]<]+)'
    r'(?P<suffix>(?:</[^>]+>)*\](?=\s*:))'
)
# Matches <pre ...> and </pre> tags
PRE_TAG_RE = re.compile(r'<(/?)pre\b[^>]*>', re.IGNORECASE)
# Matches numeric/empty line anchors like <a name="0000"></a> or <a name=""></a>
ANCHOR_NAME_RE = re.compile(
    r'(<a\b[^>]*?\bname\s*=\s*)(?:"(\d*)"|\'(\d*)\')([^>]*>\s*</a>)',
    re.IGNORECASE,
)
# Matches a leading timestamp (supporting optional <pre>, <a name="..."></a>, and inner/outer <a> tags)
TIMESTAMP_PREFIX_RE = re.compile(
    r'^(?P<lead>[ \t]*(?:<pre\b[^>]*>[ \t]*)?(?:<a\b[^>]*>\s*</a>[ \t]*)?)'
    r'(?P<ts>(?:<a\b[^>]*>)?\[(?:<a\b[^>]*>)?[0-9:\.\s]+(?:</a>)?'
    r'(?:[ \t]*--(?:&gt;|>)[ \t]*(?:<a\b[^>]*>)?[0-9:\.\s]+(?:</a>)?)?\](?:</a>)?)'
    r'(?P<ws>[ \t]*)'
)
# Matches audio href links and timestamps for audio playback sync
HREF_ATTR_RE = re.compile(r'<a\b[^>]*?\bhref\s*=\s*(?:"([^"]*)"|\'([^\']*)\')', re.IGNORECASE)
FRAG_TIME_RE = re.compile(r'(?:#|&)t=(\d+(?:\.\d+)?)', re.IGNORECASE)
LINE_TIME_HMS_RE = re.compile(r'\[(?:<a\b[^>]*>)?\s*(\d{1,2}):(\d{2})(?::(\d{2})(?:\.\d+)?)?')

# Splits everything from the ':' onward into colon/spacing, body text, and trailing block/break tags + newlines
TEXT_AFTER_COLON_RE = re.compile(
    r'^(?P<colon>\s*: ?)'
    r'(?P<body>.*?)'
    r'(?P<tail>(?:\s*<(?:br|hr|/p|/div|/li)\b[^>]*>)*[\r\n]*)$',
    re.DOTALL | re.IGNORECASE,
)
# Splits continuation / plain lines into leading whitespace, editable body, and trailing block/break tags + newlines
PLAIN_LINE_RE = re.compile(
    r'^(?P<lead>[ \t]*)'
    r'(?P<body>.*?)'
    r'(?P<tail>(?:\s*<(?:br|hr|/p|/div|/li)\b[^>]*>)*[\r\n]*)$',
    re.DOTALL | re.IGNORECASE,
)
# Splits text after a speakerless timestamp into body + trailing block/break tags + newlines
AFTER_TS_RE = re.compile(
    r'^(?P<body>.*?)'
    r'(?P<tail>(?:\s*<(?:br|hr|/p|/div|/li)\b[^>]*>)*[\r\n]*)$',
    re.DOTALL | re.IGNORECASE,
)
BODY_TOKEN_RE = re.compile(r'(<[^>]+>|&[A-Za-z0-9#]+;|.)', re.DOTALL)
SPELL_WORD_RE = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]+(?:['’][A-Za-z]+)*(?![A-Za-z0-9])")
FONT_COLOR_ATTR_RE = re.compile(
    r'<font\b[^>]*?\bcolor\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s>]+))',
    re.IGNORECASE,
)
STYLE_ATTR_RE = re.compile(r'\bstyle\s*=\s*(?:"([^"]*)"|\'([^\']*)\')', re.IGNORECASE)
PRE_OPEN_TAG_RE = re.compile(r'<pre\b[^>]*>', re.IGNORECASE)
CSS_BG_RE = re.compile(r'(?:^|;)\s*background(?:-color)?\s*:\s*([^;]+)', re.IGNORECASE)
CSS_FG_RE = re.compile(r'(?:^|;)\s*color\s*:\s*([^;]+)', re.IGNORECASE)
BODY_BGCOLOR_RE = re.compile(
    r'<(?:body|html)\b[^>]*?\bbgcolor\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s>]+))',
    re.IGNORECASE,
)
BODY_STYLE_RE = re.compile(
    r'<(?:body|html|pre)\b[^>]*?\bstyle\s*=\s*(?:"([^"]*)"|\'([^\']*)\')',
    re.IGNORECASE,
)
CSS_BODY_BG_RE = re.compile(
    r'\b(?:body|html|pre)\s*\{[^}]*?\bbackground(?:-color)?\s*:\s*([^;}\n]+)',
    re.IGNORECASE,
)
COLOR_WRAPPER_OPEN_RE = re.compile(r'</?(?:font|span)\b[^>]*>', re.IGNORECASE)
TAG_RE = re.compile(r'<[^>]+>')

# Automatically turn bare HTTP(S) URLs and email addresses entered in the
# transcript editor into links.
URL_RE = re.compile(r'https?://[^\s<>"\']+', re.IGNORECASE)
EMAIL_RE = re.compile(
    r"[A-Z0-9.!#$%&'*+/=?^_`{|}~-]+@"
    r"[A-Z0-9](?:[A-Z0-9-]{0,61}[A-Z0-9])?"
    r"(?:\.[A-Z0-9](?:[A-Z0-9-]{0,61}[A-Z0-9])?)+",
    re.IGNORECASE,
)
HTML_TAG_SPLIT_RE = re.compile(r'(<[^>]*>)')
URL_TRAILING_PUNCTUATION = '.,!?;:)]}\u2019\u201d'


def auto_link_urls(text):
    """Wrap bare HTTP(S) URLs and email addresses without nesting existing links."""
    if not text or not re.search(r'https?://|@', text, re.IGNORECASE):
        return text

    parts = HTML_TAG_SPLIT_RE.split(text)
    in_anchor = False
    output = []

    for part in parts:
        if not part:
            continue
        if part.startswith('<') and part.endswith('>'):
            if re.match(r'<\s*a\b', part, re.IGNORECASE):
                in_anchor = True
            elif re.match(r'<\s*/\s*a\b', part, re.IGNORECASE):
                in_anchor = False
            output.append(part)
            continue

        if in_anchor:
            output.append(part)
            continue

        # Link URLs first, then detect email addresses in the remaining text.
        cursor = 0
        url_linked = []
        for match in URL_RE.finditer(part):
            raw_url = match.group(0)
            url = raw_url.rstrip(URL_TRAILING_PUNCTUATION)
            if not url:
                continue
            url_linked.append(part[cursor:match.start()])
            trailing = raw_url[len(url):]
            href = html.escape(html.unescape(url), quote=True)
            visible_url = re.sub(
                r'^https?://', '', html.unescape(url), count=1, flags=re.IGNORECASE
            )
            label = html.escape(visible_url, quote=False)
            url_linked.append(f'<a href="{href}">{label}</a>{trailing}')
            cursor = match.end()
        url_linked.append(part[cursor:])
        url_processed = ''.join(url_linked)

        # The pattern ends at the final domain character, leaving transcript
        # punctuation such as a period or comma outside the generated anchor.
        cursor = 0
        for match in EMAIL_RE.finditer(url_processed):
            address = match.group(0)
            output.append(url_processed[cursor:match.start()])
            href = html.escape('mailto:' + html.unescape(address), quote=True)
            label = html.escape(html.unescape(address), quote=False)
            output.append(f'<a href="{href}">{label}</a>')
            cursor = match.end()
        output.append(url_processed[cursor:])

    return ''.join(output)

CONFIG_LINE_RE = re.compile(r'^(\d+)\s*(?:[=:]\s*|\s+)(.+)$')

HIGHLIGHT_OPEN_TAG = '<font color="#000000" style="background-color:#FFFF00">'
HIGHLIGHT_CLOSE_TAG = '</font>'

_COLOR_TOKEN = r'(?:#?[0-9A-Fa-f]{6}|#?[0-9A-Fa-f]{3}|[A-Za-z]+)'
COLOR_BODY_RE = re.compile(
    rf'^(?P<name>[^:#]+?)'
    rf'(?:\s*:\s*(?P<fg>{_COLOR_TOKEN})?'
    rf'(?:\s*:\s*(?P<bg>{_COLOR_TOKEN}))?)?'
    rf'(?:\s*#(?P<comment>.*))?$'
)

# Quick-entry key order for the 10 remembered speaker IDs
RECENT_KEYS = ["9", "8", "7", "6", "5", "4", "3", "2", "1", "0"]
WRAP_MODES = ["ALIGN", "PRE", "NONE"]
SPEED_STEPS = [0.5, 0.75, 0.9, 1.0, 1.15, 1.25, 1.35, 1.5, 1.75, 2.0, 2.5, 3.0]
TRANSPARENT_KEYWORDS = {"inherit", "initial", "transparent", "none", "unset"}

AUDIO_EXTENSIONS = (".mp3", ".ogg", ".wav", ".flac", ".m4a", ".opus")
SYSTEM_WORDLIST_PATHS = (
    "/usr/share/dict/words",
    "/usr/share/dict/american-english",
    "/usr/share/dict/british-english",
)
COMMON_CONTRACTIONS = {
    "ain't", "aren't", "can't", "couldn't", "didn't", "doesn't", "don't",
    "hadn't", "hasn't", "haven't", "he'd", "he'll", "he's", "here's",
    "how's", "i'd", "i'll", "i'm", "i've", "isn't", "it'd", "it'll", "it's",
    "let's", "ma'am", "mightn't", "mustn't", "o'clock", "shan't", "she'd",
    "she'll", "she's", "shouldn't", "that'd", "that'll", "that's", "there'd",
    "there'll", "there's", "they'd", "they'll", "they're", "they've",
    "wasn't", "we'd", "we'll", "we're", "we've", "weren't", "what'll",
    "what're", "what's", "what've", "where's", "who'd", "who'll", "who's",
    "who've", "won't", "wouldn't", "y'all", "you'd", "you'll", "you're",
    "you've",
}

DEFAULT_CONFIG_TEMPLATE = """# Speaker ID configuration for speaker_editor.py
# Format: <000-999>:<SPEAKER_ID>[:FGCOLOR[:BGCOLOR]] # Optional comment
# Examples:
# 000:EVILCORLEY:FF0000 # Evil Corley (red text)
# 001:ROBVINCENT:0000FF # Rob T. Firefly (blue text)
# 002:BIG_AUD_DY:FFFFFF:333333 # White text on dark gray background

000:SPEAKER_00:FF0000 # Speaker 0
001:SPEAKER_01:0000FF # Speaker 1
002:SPEAKER_02:FFFF00:333333 # Speaker 2
"""

PALETTE_RGB = [
    (10, (0, 200, 0)),     # GREEN
    (11, (200, 0, 200)),   # MAGENTA
    (12, (0, 200, 200)),   # CYAN
    (13, (220, 200, 0)),   # YELLOW
    (14, (60, 100, 255)),  # BLUE
    (15, (230, 40, 40)),   # RED
]
LIGHT_BG_PALETTE_RGB = [
    (10, (0, 110, 0)),     # DARK GREEN
    (11, (135, 0, 135)),   # DARK MAGENTA
    (12, (0, 100, 135)),   # DARK TEAL
    (13, (140, 85, 0)),    # DARK AMBER
    (14, (0, 0, 175)),     # DARK BLUE
    (15, (175, 0, 0)),     # DARK RED
]
CURSES_RGB_8 = [
    (curses.COLOR_BLACK, (0, 0, 0)),
    (curses.COLOR_RED, (220, 40, 40)),
    (curses.COLOR_GREEN, (0, 190, 0)),
    (curses.COLOR_YELLOW, (220, 200, 0)),
    (curses.COLOR_BLUE, (50, 90, 240)),
    (curses.COLOR_MAGENTA, (190, 0, 190)),
    (curses.COLOR_CYAN, (0, 190, 190)),
    (curses.COLOR_WHITE, (240, 240, 240)),
]
XTERM_CUBE_LEVELS = (0, 95, 135, 175, 215, 255)
NAMED_HTML_RGB = {
    "black": (0, 0, 0),
    "white": (255, 255, 255),
    "silver": (192, 192, 192),
    "gray": (128, 128, 128),
    "grey": (128, 128, 128),
    "red": (255, 0, 0),
    "maroon": (128, 0, 0),
    "crimson": (220, 20, 60),
    "orange": (255, 165, 0),
    "gold": (255, 215, 0),
    "yellow": (255, 255, 0),
    "olive": (128, 128, 0),
    "lime": (0, 255, 0),
    "green": (0, 128, 0),
    "teal": (0, 128, 128),
    "aqua": (0, 255, 255),
    "cyan": (0, 255, 255),
    "blue": (0, 0, 255),
    "navy": (0, 0, 128),
    "indigo": (75, 0, 130),
    "purple": (128, 0, 128),
    "magenta": (255, 0, 255),
    "fuchsia": (255, 0, 255),
    "violet": (238, 130, 238),
    "pink": (255, 192, 203),
    "brown": (165, 42, 42),
}


def read_key_safe(win):
    """Read key with get_wch(), safely decoding/absorbing partial escape sequences."""
    ch = win.get_wch()
    if ch != "\x1b":
        return ch

    win.nodelay(True)
    seq = []
    try:
        for _ in range(16):
            try:
                nxt = win.get_wch()
            except curses.error:
                break
            if isinstance(nxt, int):
                return nxt
            seq.append(nxt)
            if nxt == "~" or (len(seq) >= 2 and nxt.isalpha()) or (len(seq) == 2 and seq[0] == "O"):
                break
    finally:
        win.nodelay(False)

    if not seq:
        return "\x1b"

    seq_str = "".join(seq)
    esc_map = {
        "OP": curses.KEY_F1,
        "OQ": curses.KEY_F2,
        "OR": curses.KEY_F3,
        "OS": curses.KEY_F4,
        "[11~": curses.KEY_F1,
        "[12~": curses.KEY_F2,
        "[13~": curses.KEY_F3,
        "[14~": curses.KEY_F4,
        "[15~": curses.KEY_F5,
        "[17~": curses.KEY_F6,
        "[18~": curses.KEY_F7,
        "[19~": curses.KEY_F8,
        "[20~": curses.KEY_F9,
        "[21~": curses.KEY_F10,
        "[2~": curses.KEY_IC,
        "[3~": curses.KEY_DC,
        "[5~": curses.KEY_PPAGE,
        "[6~": curses.KEY_NPAGE,
        "[1~": curses.KEY_HOME,
        "[4~": curses.KEY_END,
        "[H": curses.KEY_HOME,
        "[F": curses.KEY_END,
        "OH": curses.KEY_HOME,
        "OF": curses.KEY_END,
        "[A": curses.KEY_UP,
        "[B": curses.KEY_DOWN,
        "[C": curses.KEY_RIGHT,
        "[D": curses.KEY_LEFT,
    }
    if seq_str in esc_map:
        return esc_map[seq_str]
    return None


def format_hms(seconds):
    sec = max(0, int(seconds))
    h = sec // 3600
    m = (sec % 3600) // 60
    s = sec % 60
    return f"{h:02d}:{m:02d}:{s:02d}"


def format_speed_label(speed):
    return f"{speed:.2f}".rstrip("0").rstrip(".") + "x"


def extract_line_timestamp(raw_line):
    """Extract timestamp in seconds from #t=... href or [HH:MM:SS] on raw_line."""
    for hm in HREF_ATTR_RE.finditer(raw_line):
        href = hm.group(1) if hm.group(1) is not None else (hm.group(2) or "")
        tm = FRAG_TIME_RE.search(href)
        if tm:
            return float(tm.group(1))

    lm = LINE_TIME_HMS_RE.search(raw_line)
    if lm:
        a = int(lm.group(1))
        b = int(lm.group(2))
        c = lm.group(3)
        if c is not None:
            return float(a * 3600 + b * 60 + int(c))
        return float(a * 60 + b)

    return None


def detect_audio_filename_from_lines(file_lines):
    """Find the audio filename referenced in <a href=".../*.mp3#t=..."> links."""
    for line in file_lines:
        for hm in HREF_ATTR_RE.finditer(line):
            href = hm.group(1) if hm.group(1) is not None else (hm.group(2) or "")
            path_part = urllib.parse.urlsplit(href).path
            fname = urllib.parse.unquote(os.path.basename(path_part))
            if fname.lower().endswith(AUDIO_EXTENSIONS):
                return fname
    return None


def resolve_local_audio_path(html_filepath, file_lines, mp3_dir, explicit_audio=None):
    """Return (resolved_path_or_None, status_description)."""
    if explicit_audio:
        if os.path.isfile(explicit_audio):
            return explicit_audio, os.path.basename(explicit_audio)
        return None, f"Audio not found: {explicit_audio}"

    fname = detect_audio_filename_from_lines(file_lines)
    if not fname:
        return None, "No audio link found in HTML"

    candidates = []
    if mp3_dir:
        candidates.append(os.path.join(mp3_dir, fname))
    candidates.append(os.path.join(os.path.dirname(os.path.abspath(html_filepath)), fname))

    for cand in candidates:
        if os.path.isfile(cand):
            return cand, fname

    return None, f"MP3 not found: {candidates[0]}"


class AudioController:
    """Controls a background mpv or vlc instance via UNIX socket for seek & position polling."""

    def __init__(self, preferred="auto"):
        self.preferred = preferred
        self.backend = None
        self.proc = None
        self.sock = None
        self.sock_path = None
        self.audio_path = None
        self.rx_buf = b""
        self.req_id = 0
        self.paused = True
        self.pos_sec = 0.0
        self.speed = 1.0
        self._detect_backend()

    def _detect_backend(self):
        pref = (self.preferred or "auto").lower()
        if pref == "mpv":
            order = ["mpv"]
        elif pref == "vlc":
            order = ["vlc"]
        else:
            order = ["mpv", "vlc"]

        for tool in order:
            if tool == "mpv" and shutil.which("mpv"):
                self.backend = "mpv"
                return
            if tool == "vlc" and (shutil.which("vlc") or shutil.which("cvlc")):
                self.backend = "vlc"
                return

    @property
    def available(self):
        return self.backend is not None

    def is_running(self):
        return self.proc is not None and self.proc.poll() is None

    def start(self, audio_path, start_sec=0.0):
        self.stop()
        if not self.available:
            return False, "No mpv or vlc found in PATH"
        if not audio_path or not os.path.isfile(audio_path):
            return False, "Audio file not found"

        self.audio_path = audio_path
        fd, self.sock_path = tempfile.mkstemp(prefix="sp_audio_", suffix=".sock")
        os.close(fd)
        try:
            os.unlink(self.sock_path)
        except OSError:
            pass

        if self.backend == "mpv":
            cmd = [
                "mpv",
                "--no-video",
                "--really-quiet",
                "--no-terminal",
                "--keep-open=yes",
                f"--input-ipc-server={self.sock_path}",
                f"--start={max(0.0, float(start_sec))}",
                f"--speed={self.speed}",
                audio_path,
            ]
        else:
            vlc_bin = "vlc" if shutil.which("vlc") else "cvlc"
            cmd = [
                vlc_bin,
                "--intf",
                "dummy",
                "--extraintf",
                "rc",
                "--rc-unix",
                self.sock_path,
                "--no-video",
                "--quiet",
                f"--start-time={max(0, int(start_sec))}",
                audio_path,
            ]

        try:
            self.proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError as e:
            self.stop()
            return False, f"Failed to launch {self.backend}: {e}"

        deadline = time.monotonic() + 2.5
        connected = False
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                break
            if os.path.exists(self.sock_path):
                try:
                    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    s.settimeout(0.25)
                    s.connect(self.sock_path)
                    self.sock = s
                    connected = True
                    break
                except OSError:
                    try:
                        s.close()
                    except OSError:
                        pass
            time.sleep(0.04)

        if not connected:
            self.stop()
            return False, f"Timed out connecting to {self.backend} socket"

        self.rx_buf = b""
        self.paused = False
        self.pos_sec = float(start_sec)

        if self.backend == "vlc":
            self._vlc_drain_banner()
            if self.speed != 1.0:
                self._vlc_cmd(f"rate {self.speed}")

        return True, f"Playing ({self.backend} @ {format_speed_label(self.speed)}) at {format_hms(start_sec)}"

    def _vlc_drain_banner(self):
        if not self.sock:
            return
        self.sock.settimeout(0.12)
        try:
            while True:
                chunk = self.sock.recv(4096)
                if not chunk:
                    break
                self.rx_buf += chunk
                if b"> " in self.rx_buf:
                    break
        except (OSError, socket.timeout):
            pass
        self.rx_buf = b""
        self.sock.settimeout(0.2)

    def _vlc_cmd(self, cmd_str, expect_reply=False):
        if not self.is_running() or not self.sock:
            return ""
        try:
            self.sock.settimeout(0.2)
            self.sock.setblocking(False)
            try:
                while self.sock.recv(4096):
                    pass
            except OSError:
                pass
            self.sock.setblocking(True)
            self.sock.settimeout(0.2)

            self.sock.sendall((cmd_str + "\n").encode("utf-8"))
            if not expect_reply:
                return ""

            buf = b""
            deadline = time.monotonic() + 0.25
            while time.monotonic() < deadline:
                try:
                    chunk = self.sock.recv(4096)
                    if not chunk:
                        break
                    buf += chunk
                    if b"> " in buf:
                        break
                except socket.timeout:
                    break
            return buf.decode("utf-8", errors="replace")
        except OSError:
            return ""

    def _mpv_cmd(self, *args):
        if not self.is_running() or not self.sock:
            return None
        self.req_id += 1
        rid = self.req_id
        payload = json.dumps({"command": list(args), "request_id": rid}).encode("utf-8") + b"\n"
        try:
            self.sock.settimeout(0.2)
            self.sock.sendall(payload)
            deadline = time.monotonic() + 0.3
            while time.monotonic() < deadline:
                while b"\n" in self.rx_buf:
                    line_b, self.rx_buf = self.rx_buf.split(b"\n", 1)
                    if not line_b.strip():
                        continue
                    try:
                        obj = json.loads(line_b.decode("utf-8", errors="replace"))
                    except ValueError:
                        continue
                    if obj.get("request_id") == rid:
                        if obj.get("error") == "success":
                            return obj.get("data")
                        return None
                chunk = self.sock.recv(4096)
                if not chunk:
                    break
                self.rx_buf += chunk
        except OSError:
            return None
        return None

    def seek_abs(self, sec):
        sec = max(0.0, float(sec))
        if not self.is_running():
            return False
        if self.backend == "mpv":
            self._mpv_cmd("seek", sec, "absolute")
            if self.paused:
                self._mpv_cmd("set_property", "pause", False)
                self.paused = False
        else:
            if self.paused:
                self._vlc_cmd("pause")
                self.paused = False
            self._vlc_cmd(f"seek {int(round(sec))}")
        self.pos_sec = sec
        return True

    def seek_rel(self, delta):
        if not self.is_running():
            return False
        if self.backend == "mpv":
            self._mpv_cmd("seek", float(delta), "relative")
            pos = self._mpv_cmd("get_property", "time-pos")
            if isinstance(pos, (int, float)):
                self.pos_sec = float(pos)
        else:
            self.poll()
            target = max(0, int(round(self.pos_sec + delta)))
            self._vlc_cmd(f"seek {target}")
            self.pos_sec = float(target)
        return True

    def toggle_pause(self):
        if not self.is_running():
            return False
        if self.backend == "mpv":
            self._mpv_cmd("cycle", "pause")
            p = self._mpv_cmd("get_property", "pause")
            if isinstance(p, bool):
                self.paused = p
            else:
                self.paused = not self.paused
        else:
            self._vlc_cmd("pause")
            self.paused = not self.paused
        return True

    def set_speed(self, speed):
        self.speed = max(0.25, min(4.0, float(speed)))
        if not self.is_running():
            return
        if self.backend == "mpv":
            self._mpv_cmd("set_property", "speed", self.speed)
        else:
            self._vlc_cmd(f"rate {self.speed}")

    def poll(self):
        """Query current position and pause state. Returns True if running."""
        if not self.is_running():
            return False
        if self.backend == "mpv":
            pos = self._mpv_cmd("get_property", "time-pos")
            if isinstance(pos, (int, float)):
                self.pos_sec = float(pos)
            p = self._mpv_cmd("get_property", "pause")
            if isinstance(p, bool):
                self.paused = p
        else:
            out = self._vlc_cmd("get_time", expect_reply=True)
            for raw_ln in out.splitlines():
                cleaned = raw_ln.replace(">", "").strip()
                if cleaned.isdigit():
                    self.pos_sec = float(int(cleaned))
                    break
            st = self._vlc_cmd("status", expect_reply=True).lower()
            if "state paused" in st:
                self.paused = True
            elif "state playing" in st:
                self.paused = False
        return True

    def stop(self):
        if self.is_running():
            try:
                if self.backend == "mpv":
                    self._mpv_cmd("quit")
                else:
                    self._vlc_cmd("quit")
            except Exception:
                pass
        if self.sock:
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None
        if self.proc:
            try:
                if self.proc.poll() is None:
                    self.proc.terminate()
                    self.proc.wait(timeout=0.5)
            except (OSError, subprocess.SubprocessError):
                try:
                    self.proc.kill()
                except OSError:
                    pass
            self.proc = None
        if self.sock_path and os.path.exists(self.sock_path):
            try:
                os.unlink(self.sock_path)
            except OSError:
                pass
        self.sock_path = None
        self.paused = True


class SpellChecker:
    """Fast cached spell checker using hunspell, aspell, or /usr/share/dict/words."""

    def __init__(self, dict_path):
        self.dict_path = dict_path
        self.custom_words = set()
        self.custom_words_lower = set()
        self.backend_name = None
        self.cmd = None
        self.wordlist = set()
        self.wordlist_lower = set()
        self.cache = {}

        self._load_custom_dict()
        self._detect_backend()

    @property
    def available(self):
        return self.backend_name is not None

    def _load_custom_dict(self):
        self.custom_words.clear()
        self.custom_words_lower.clear()
        if not self.dict_path or not os.path.exists(self.dict_path):
            return
        try:
            with open(self.dict_path, "r", encoding="utf-8", errors="replace") as f:
                for raw in f:
                    w = raw.strip()
                    if not w or w.startswith("#"):
                        continue
                    w_norm = w.replace("’", "'")
                    self.custom_words.add(w_norm)
                    self.custom_words_lower.add(w_norm.lower())
        except OSError:
            pass

    def _detect_backend(self):
        for tool, cmd in (("hunspell", ["hunspell", "-l"]), ("aspell", ["aspell", "list"])):
            if shutil.which(tool):
                try:
                    proc = subprocess.run(
                        cmd,
                        input="hello\n",
                        text=True,
                        capture_output=True,
                        timeout=2.0,
                    )
                    if proc.returncode == 0 and "hello" not in proc.stdout.splitlines():
                        self.backend_name = tool
                        self.cmd = cmd
                        return
                except (OSError, subprocess.SubprocessError):
                    pass

        for path in SYSTEM_WORDLIST_PATHS:
            if os.path.isfile(path):
                try:
                    with open(path, "r", encoding="utf-8", errors="replace") as f:
                        for line in f:
                            w = line.strip()
                            if w:
                                self.wordlist.add(w)
                                self.wordlist_lower.add(w.lower())
                    if self.wordlist:
                        self.backend_name = "wordlist"
                        return
                except OSError:
                    pass

    def _is_in_custom(self, norm_w):
        low = norm_w.lower()
        if norm_w in self.custom_words or low in self.custom_words_lower:
            return True
        if low.endswith("'s") and len(norm_w) > 2:
            stem = norm_w[:-2]
            if stem in self.custom_words or stem.lower() in self.custom_words_lower:
                return True
        return False

    def _check_wordlist(self, norm_w):
        low = norm_w.lower()
        if norm_w in self.wordlist or low in self.wordlist_lower or low in COMMON_CONTRACTIONS:
            return True
        if low.endswith("'s") and len(norm_w) > 2:
            stem = norm_w[:-2]
            if stem in self.wordlist or stem.lower() in self.wordlist_lower:
                return True
        if low.endswith("'") and len(norm_w) > 1:
            stem = norm_w[:-1]
            if stem in self.wordlist or stem.lower() in self.wordlist_lower:
                return True
        return False

    def _batch_populate_cache(self, words):
        if not words or not self.available:
            return
        if self.backend_name == "wordlist":
            for w in words:
                self.cache[w] = self._check_wordlist(w)
            return

        try:
            proc = subprocess.run(
                self.cmd,
                input="\n".join(words) + "\n",
                text=True,
                capture_output=True,
                timeout=4.0,
            )
            if proc.returncode == 0:
                bad = {line.strip() for line in proc.stdout.splitlines() if line.strip()}
                for w in words:
                    self.cache[w] = w not in bad
                return
        except (OSError, subprocess.SubprocessError):
            pass

        for w in words:
            self.cache[w] = True

    def warm_cache_for_texts(self, texts):
        if not self.available:
            return
        unseen = []
        seen_batch = set()
        for text in texts:
            for m in SPELL_WORD_RE.finditer(text):
                w = m.group(0)
                if len(w) <= 1:
                    continue
                norm_w = w.replace("’", "'")
                if (
                    norm_w not in seen_batch
                    and norm_w not in self.cache
                    and not self._is_in_custom(norm_w)
                ):
                    seen_batch.add(norm_w)
                    unseen.append(norm_w)
        if unseen:
            self._batch_populate_cache(unseen)

    def is_word_correct(self, norm_w):
        if len(norm_w) <= 1 or self._is_in_custom(norm_w):
            return True
        return self.cache.get(norm_w, True)

    def get_misspelled_spans(self, text):
        if not self.available or not text:
            return []
        matches = []
        to_check = []
        seen_batch = set()
        for m in SPELL_WORD_RE.finditer(text):
            w = m.group(0)
            if len(w) <= 1:
                continue
            matches.append((m.start(), m.end(), w))
            norm_w = w.replace("’", "'")
            if (
                norm_w not in seen_batch
                and norm_w not in self.cache
                and not self._is_in_custom(norm_w)
            ):
                seen_batch.add(norm_w)
                to_check.append(norm_w)

        if to_check:
            self._batch_populate_cache(to_check)

        return [
            (s, e, w)
            for s, e, w in matches
            if not self.is_word_correct(w.replace("’", "'"))
        ]

    def get_suggestions(self, word, limit=20):
        """Return spelling suggestions from Aspell's pipe interface."""
        aspell = shutil.which("aspell")
        if not aspell or not word:
            return []
        try:
            proc = subprocess.run(
                [aspell, "-a"], input=f"^{word}\n", text=True,
                capture_output=True, timeout=3.0,
            )
            if proc.returncode not in (0, 1):
                return []
            for line in proc.stdout.splitlines():
                if line.startswith("& ") or line.startswith("# "):
                    if line.startswith("& "):
                        payload = line.split(":", 1)[1].strip() if ":" in line else ""
                        suggestions = [x.strip() for x in payload.split(",") if x.strip()]
                        return suggestions[:limit]
                    return []
                if line.startswith("*") or line.startswith("+") or line.startswith("-"):
                    return []
        except (OSError, subprocess.SubprocessError):
            return []
        return []

    def add_word(self, word):
        w_norm = word.strip().replace("’", "'")
        if not w_norm:
            return False
        already = w_norm in self.custom_words or w_norm.lower() in self.custom_words_lower
        self.custom_words.add(w_norm)
        self.custom_words_lower.add(w_norm.lower())

        low = w_norm.lower()
        for k in list(self.cache.keys()):
            kl = k.lower()
            if kl == low or kl == f"{low}'s":
                self.cache[k] = True

        if already:
            return False

        needs_nl = False
        if os.path.exists(self.dict_path):
            with open(self.dict_path, "r", encoding="utf-8", errors="replace") as f:
                content = f.read()
            if content and not content.endswith(("\n", "\r")):
                needs_nl = True
        else:
            dict_dir = os.path.dirname(self.dict_path)
            if dict_dir:
                os.makedirs(dict_dir, exist_ok=True)

        with open(self.dict_path, "a", encoding="utf-8") as f:
            if needs_nl:
                f.write("\n")
            f.write(w_norm + "\n")
        return True


def maybe_widen_terminal(target_cols=205, auto_widen=False, no_widen=False):
    """Prompt (or automatically attempt) to widen terminal window to target_cols."""
    if no_widen or target_cols <= 0 or not (sys.stdin.isatty() and sys.stdout.isatty()):
        return None

    size = shutil.get_terminal_size(fallback=(80, 24))
    orig_cols = size.columns
    rows = size.lines
    if orig_cols >= target_cols:
        return None

    if not auto_widen:
        try:
            ans = input(
                f"Current terminal width is {orig_cols} columns. "
                f"Widen to {target_cols} columns? [Y/n]: "
            ).strip().lower()
        except (KeyboardInterrupt, EOFError):
            print()
            sys.exit(0)
        if ans not in ("", "y", "yes"):
            return None

    sys.stdout.write(f"\x1b[8;{rows};{target_cols}t")
    sys.stdout.flush()

    deadline = time.monotonic() + 0.35
    new_cols = orig_cols
    while time.monotonic() < deadline:
        time.sleep(0.03)
        new_cols = shutil.get_terminal_size(fallback=(orig_cols, rows)).columns
        if new_cols >= target_cols or new_cols != orig_cols:
            break

    if new_cols == orig_cols:
        return f"Resize ignored by terminal (still {orig_cols} cols)"
    return f"Widened terminal {orig_cols} -> {new_cols} cols"


def detect_html_bgcolor(filepath):
    """Inspect top of HTML file for <body bgcolor=...> or background-color CSS."""
    try:
        with open(filepath, "r", encoding="utf-8", errors="replace") as f:
            head_chunk = "".join(f.readline() for _ in range(150))
    except OSError:
        return ""

    m = BODY_BGCOLOR_RE.search(head_chunk)
    if m:
        val = m.group(1) or m.group(2) or m.group(3) or ""
        norm = normalize_color(val)
        if norm:
            return norm

    for sm in BODY_STYLE_RE.finditer(head_chunk):
        style_txt = sm.group(1) if sm.group(1) is not None else (sm.group(2) or "")
        bm = CSS_BG_RE.search(style_txt)
        if bm:
            norm = normalize_color(bm.group(1))
            if norm:
                return norm

    cm = CSS_BODY_BG_RE.search(head_chunk)
    if cm:
        norm = normalize_color(cm.group(1))
        if norm:
            return norm

    return ""


def prompt_html_bgcolor(html_bgcolor, cli_mode=None):
    """Ask user whether to match the HTML bgcolor or keep black/default terminal background."""
    if not html_bgcolor:
        return False
    if cli_mode == "html":
        return True
    if cli_mode == "black":
        return False
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return False

    lbl = format_html_color_attr(html_bgcolor)
    try:
        ans = input(
            f"HTML file uses background color {lbl}. "
            f"Use [H]TML background ({lbl}) or [B]lack/default? [H/b]: "
        ).strip().lower()
    except (KeyboardInterrupt, EOFError):
        print()
        sys.exit(0)
    return ans in ("", "h", "html", "y", "yes")


def get_config_dir():
    return os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config"))


def find_or_create_config(explicit_path):
    if explicit_path:
        if not os.path.exists(explicit_path):
            raise FileNotFoundError(f"Config file not found: {explicit_path}")
        return explicit_path

    for filename in ("my_speakers.conf", "speakers.conf"):
        local_cfg = os.path.join(os.getcwd(), filename)
        if os.path.exists(local_cfg):
            return local_cfg

    user_cfg = os.path.join(get_config_dir(), "speaker_editor.conf")
    if not os.path.exists(user_cfg):
        os.makedirs(os.path.dirname(user_cfg), exist_ok=True)
        with open(user_cfg, "w", encoding="utf-8") as f:
            f.write(DEFAULT_CONFIG_TEMPLATE)
    return user_cfg


def get_default_dict_path():
    return os.path.join(get_config_dir(), "speaker_editor_dict.txt")


def normalize_color(raw):
    c = (raw or "").strip()
    if not c or c.lower() in TRANSPARENT_KEYWORDS:
        return ""
    c_no_hash = c[1:] if c.startswith("#") else c
    if re.fullmatch(r"[0-9A-Fa-f]{6}", c_no_hash):
        return c_no_hash.upper()
    if re.fullmatch(r"[0-9A-Fa-f]{3}", c_no_hash):
        return "".join(ch * 2 for ch in c_no_hash.upper())
    if re.fullmatch(r"[A-Za-z]+", c):
        return c.lower()
    return ""


def format_html_color_attr(norm_color):
    if not norm_color:
        return ""
    if re.fullmatch(r"[0-9A-Fa-f]{6}", norm_color):
        return f"#{norm_color}"
    return norm_color


def color_to_rgb(norm_color):
    if not norm_color:
        return None
    if re.fullmatch(r"[0-9A-Fa-f]{6}", norm_color):
        return (
            int(norm_color[0:2], 16),
            int(norm_color[2:4], 16),
            int(norm_color[4:6], 16),
        )
    return NAMED_HTML_RGB.get(norm_color.lower())


def rgb_luminance(rgb):
    return 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]


def rgb_to_xterm256(r, g, b):
    """Map 24-bit RGB to closest slot in xterm's 256-color palette (16..255)."""
    def nearest_cube_idx(v):
        best_i = 0
        best_d = abs(v - XTERM_CUBE_LEVELS[0])
        for idx, lvl in enumerate(XTERM_CUBE_LEVELS[1:], start=1):
            d = abs(v - lvl)
            if d < best_d:
                best_d = d
                best_i = idx
        return best_i

    ri = nearest_cube_idx(r)
    gi = nearest_cube_idx(g)
    bi = nearest_cube_idx(b)
    cr, cg, cb = XTERM_CUBE_LEVELS[ri], XTERM_CUBE_LEVELS[gi], XTERM_CUBE_LEVELS[bi]
    cube_slot = 16 + 36 * ri + 6 * gi + bi
    d_cube = (r - cr) ** 2 + (g - cg) ** 2 + (b - cb) ** 2

    avg = (r + g + b) / 3.0
    gray_idx = max(0, min(23, round((avg - 8.0) / 10.0)))
    gv = 8 + 10 * gray_idx
    gray_slot = 232 + gray_idx
    d_gray = (r - gv) ** 2 + (g - gv) ** 2 + (b - gv) ** 2

    return gray_slot if d_gray < d_cube else cube_slot


def parse_config_rest(rest):
    """Parse '<NAME>[:FG[:BG]] [# comment]' into (name, fg_color, bg_color, comment)."""
    cm = COLOR_BODY_RE.match(rest)
    if cm:
        name = cm.group("name").strip()
        fg = normalize_color(cm.group("fg"))
        bg = normalize_color(cm.group("bg"))
        comment = (cm.group("comment") or "").strip()
        return name, fg, bg, comment

    name_part, _, comment_part = rest.partition("#")
    name = name_part.rstrip(":").strip()
    comment = comment_part.strip()
    return name, "", "", comment


def load_config(config_path):
    """Return ordered list of (code_str, speaker_name, fg_color, bg_color, comment) tuples."""
    entries = {}
    if config_path and os.path.exists(config_path):
        with open(config_path, "r", encoding="utf-8") as f:
            for raw in f:
                line = raw.strip()
                if not line or line.startswith("#"):
                    continue
                m = CONFIG_LINE_RE.match(line)
                if m:
                    code = m.group(1).strip()
                    rest = m.group(2).strip()
                    name, fg, bg, comment = parse_config_rest(rest)
                    if name:
                        entries[code] = (name, fg, bg, comment)

    if not entries:
        return [("000", "SPEAKER_00", "", "", ""), ("001", "SPEAKER_01", "", "", "")]

    return [
        (code, name, fg, bg, comment)
        for code, (name, fg, bg, comment) in sorted(
            entries.items(), key=lambda item: (int(item[0]), item[0])
        )
    ]


def append_speaker_to_config(config_path, speaker_id, fg_color="", bg_color="", comment=""):
    """Append a new speaker ID (and optional fg/bg colors & comment) to config_path.
    Returns the new code string, or None if speaker_id already exists in the file.
    """
    existing_codes = []
    existing_names = set()
    sep = ":"
    needs_newline = False

    if os.path.exists(config_path):
        with open(config_path, "r", encoding="utf-8") as f:
            content = f.read()
        if content and not content.endswith(("\n", "\r")):
            needs_newline = True
        for raw in content.splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            m = CONFIG_LINE_RE.match(line)
            if m:
                code = m.group(1).strip()
                rest = m.group(2).strip()
                name, _, _, _ = parse_config_rest(rest)
                existing_codes.append(int(code))
                if name:
                    existing_names.add(name)

                after_digits = line[len(code):].lstrip()
                if after_digits.startswith("="):
                    sep = " = "
                elif after_digits.startswith(":"):
                    sep = ":"
                else:
                    sep = " "

    if speaker_id in existing_names:
        return None

    next_num = (max(existing_codes) + 1) if existing_codes else 0
    next_code = f"{next_num:03d}"
    norm_fg = normalize_color(fg_color)
    norm_bg = normalize_color(bg_color)
    comment_clean = comment.replace("\r", "").replace("\n", "").strip()

    entry_line = f"{next_code}{sep}{speaker_id}"
    if norm_fg and norm_bg:
        entry_line += f":{norm_fg}:{norm_bg}"
    elif norm_fg:
        entry_line += f":{norm_fg}"
    elif norm_bg:
        entry_line += f"::{norm_bg}"
    if comment_clean:
        entry_line += f" # {comment_clean}"

    with open(config_path, "a", encoding="utf-8") as f:
        if needs_newline:
            f.write("\n")
        f.write(entry_line + "\n")

    return next_code


def strip_html(text):
    return html.unescape(TAG_RE.sub("", text))


def is_highlight_open_tag(tag_str):
    if not re.match(r'^<(?:font|span)\b', tag_str, re.IGNORECASE):
        return False
    sm = STYLE_ATTR_RE.search(tag_str)
    if not sm:
        return False
    style_txt = sm.group(1) if sm.group(1) is not None else (sm.group(2) or "")
    bm = CSS_BG_RE.search(style_txt)
    if not bm:
        return False
    return bool(normalize_color(bm.group(1)))


def split_editable_html_line(raw_line):
    """Split raw_line into (fixed_prefix, raw_body, tail_part).
    fixed_prefix includes everything up to and including '[SPEAKER]: ', timestamp+spaces, or indent.
    """
    m = SPEAKER_RE.search(raw_line)
    if m:
        after_bracket = raw_line[m.end("suffix") :]
        tm = TEXT_AFTER_COLON_RE.match(after_bracket)
        if tm:
            fixed_prefix = raw_line[: m.end("suffix")] + tm.group("colon")
            return fixed_prefix, tm.group("body"), tm.group("tail")

    m_ts = TIMESTAMP_PREFIX_RE.match(raw_line)
    if m_ts:
        fixed_prefix = raw_line[: m_ts.end()]
        rest = raw_line[m_ts.end() :]
        am = AFTER_TS_RE.match(rest)
        if am:
            return fixed_prefix, am.group("body"), am.group("tail")
        return fixed_prefix, rest.rstrip("\r\n"), ""

    pm = PLAIN_LINE_RE.match(raw_line)
    if pm:
        return pm.group("lead"), pm.group("body"), pm.group("tail")

    return "", raw_line.rstrip("\r\n"), ""


def balance_highlight_split_html(raw_part1, raw_part2):
    """If splitting raw HTML inside an open <font>/<span> highlight tag, close it on part1 and reopen on part2."""
    stack = []
    for m in re.finditer(r'</?(?:font|span)\b[^>]*>', raw_part1, re.IGNORECASE):
        tag = m.group(0)
        if tag.startswith("</"):
            if stack:
                stack.pop()
        else:
            stack.append(tag)
    if not stack:
        return raw_part1, raw_part2
    closers = "".join(
        "</font>" if t.lower().startswith("<font") else "</span>"
        for t in reversed(stack)
    )
    openers = "".join(stack)
    return raw_part1 + closers, openers + raw_part2


def tokenize_body_with_highlights(raw_body):
    """Tokenize body and return plain text plus highlight and hyperlink spans."""
    tokens = []
    tag_stack = []
    pending_tags = []
    link_depth = 0

    for m in BODY_TOKEN_RE.finditer(raw_body):
        tok = m.group(1)
        if tok.startswith("<") and tok.endswith(">"): 
            if re.match(r'^</a\s*>', tok, re.IGNORECASE):
                link_depth = max(0, link_depth - 1)
                pending_tags.append(tok)
            elif re.match(r'^<a\b', tok, re.IGNORECASE):
                link_depth += 1
                pending_tags.append(tok)
            elif re.match(r'^</(?:font|span)\b', tok, re.IGNORECASE):
                if tag_stack:
                    was_hl = tag_stack.pop()
                    if not was_hl:
                        pending_tags.append(tok)
                else:
                    pending_tags.append(tok)
            elif re.match(r'^<(?:font|span)\b', tok, re.IGNORECASE):
                is_hl = is_highlight_open_tag(tok)
                tag_stack.append(is_hl)
                if not is_hl:
                    pending_tags.append(tok)
            else:
                pending_tags.append(tok)
        else:
            disp = html.unescape(tok).expandtabs(8)
            cur_hl = any(tag_stack)
            pre_str = "".join(pending_tags)
            pending_tags = []
            for idx, ch in enumerate(disp):
                tokens.append([pre_str if idx == 0 else "", tok if idx == 0 else "", ch, cur_hl, bool(link_depth)])

    trailing_tags = "".join(pending_tags)
    plain_str = "".join(item[2] for item in tokens)

    def collect_spans(flag_index):
        spans = []
        span_start = None
        for idx, item in enumerate(tokens):
            if item[flag_index] and span_start is None:
                span_start = idx
            elif not item[flag_index] and span_start is not None:
                spans.append((span_start, idx))
                span_start = None
        if span_start is not None:
            spans.append((span_start, len(tokens)))
        return spans

    return tokens, trailing_tags, plain_str, collect_spans(3), collect_spans(4)


def rebuild_body_from_tokens(tokens, trailing_tags):
    out = []
    in_hl = False
    # Tokens now carry a fifth field (is_link); preserve compatibility with
    # the hyperlink-aware tokenizer while rebuilding highlight markup.
    for token in tokens:
        pre_tags, raw_tok, _, is_hl = token[:4]
        if pre_tags:
            out.append(pre_tags)
        if is_hl and not in_hl:
            out.append(HIGHLIGHT_OPEN_TAG)
            in_hl = True
        elif not is_hl and in_hl:
            out.append(HIGHLIGHT_CLOSE_TAG)
            in_hl = False
        out.append(raw_tok)
    if in_hl:
        out.append(HIGHLIGHT_CLOSE_TAG)
    if trailing_tags:
        out.append(trailing_tags)
    return "".join(out)


def apply_span_overlay(spans, ov_start, ov_end, ov_attr):
    """Overlay ov_attr onto [ov_start, ov_end) across existing non-overlapping spans."""
    if ov_start >= ov_end:
        return spans
    new_spans = []
    for s, e, attr in spans:
        if e <= ov_start or s >= ov_end:
            new_spans.append((s, e, attr))
        else:
            if s < ov_start:
                new_spans.append((s, ov_start, attr))
            new_spans.append((max(s, ov_start), min(e, ov_end), ov_attr))
            if e > ov_end:
                new_spans.append((ov_end, e, attr))
    return new_spans


def compute_pre_mask(file_lines):
    """Return a boolean list indicating which lines have content inside <pre>...</pre>.
    If the file has no <pre> tags at all, all lines are treated as eligible.
    """
    if not any(PRE_TAG_RE.search(line) for line in file_lines):
        return [True] * len(file_lines)

    mask = [False] * len(file_lines)
    in_pre = False
    for idx, line in enumerate(file_lines):
        pos = 0
        inside_parts = []
        for m in PRE_TAG_RE.finditer(line):
            if in_pre and m.start() > pos:
                inside_parts.append(line[pos : m.start()])
            is_close = bool(m.group(1))
            in_pre = not is_close
            pos = m.end()
        if in_pre and pos < len(line):
            inside_parts.append(line[pos:])

        if inside_parts:
            joined = "".join(inside_parts)
            if SPEAKER_RE.search(joined) or strip_html(joined).strip():
                mask[idx] = True
    return mask


def add_browser_word_wrap(file_lines):
    """Return saved HTML lines with native browser wrapping enabled on <pre> tags.

    This is an inline style only: it adds no external CSS, JavaScript, or dependencies.
    The editor's in-memory transcript lines are left untouched.
    """
    def update_pre(match):
        tag = match.group(0)
        style_match = STYLE_ATTR_RE.search(tag)
        additions = {
            "white-space": "pre-wrap",
            "overflow-wrap": "anywhere",
        }
        if style_match:
            quote = '"' if style_match.group(1) is not None else "'"
            style = style_match.group(1) if style_match.group(1) is not None else style_match.group(2)
            declarations = []
            for declaration in style.split(';'):
                if ':' not in declaration:
                    if declaration.strip():
                        declarations.append(declaration.strip())
                    continue
                key, value = declaration.split(':', 1)
                key = key.strip().lower()
                if key not in additions:
                    declarations.append(f"{key}: {value.strip()}")
            declarations.extend(f"{key}: {value}" for key, value in additions.items())
            new_style = '; '.join(declarations)
            start, end = style_match.span()
            replacement = f"style={quote}{new_style}{quote}"
            return tag[:start] + replacement + tag[end:]
        return tag[:-1] + ' style="white-space: pre-wrap; overflow-wrap: anywhere">'

    return [PRE_OPEN_TAG_RE.sub(update_pre, line) for line in file_lines]


def wrap_html_fragment_permanently(raw_body, max_cols):
    """Split a transcript body at whitespace without modifying any HTML tags.

    Existing tags are copied byte-for-byte and in their original order. In
    particular, this routine never normalizes void tags (for example, <br>),
    or closes/reopens inline tags at a wrap point. A physical newline is
    inserted in place of the wrapping whitespace; any open HTML element simply
    continues across that newline.
    """
    max_cols = max(20, int(max_cols))
    tokens = [m.group(1) for m in BODY_TOKEN_RE.finditer(raw_body)]
    if not tokens:
        return [raw_body]

    chunks = []
    current = ""
    col = 0

    def is_tag(tok):
        return tok.startswith("<") and tok.endswith(">")

    def visible_width(tok):
        if is_tag(tok):
            return 0
        return len(html.unescape(tok).expandtabs(8))

    def next_word_width(start):
        width = 0
        j = start
        while j < len(tokens):
            tok = tokens[j]
            # Only literal whitespace is a legal wrap point. Entities such as
            # &nbsp; are kept intact and are not treated as break opportunities.
            if not is_tag(tok) and not tok.startswith("&") and html.unescape(tok).isspace():
                break
            width += visible_width(tok)
            j += 1
        return width

    for i, tok in enumerate(tokens):
        is_space = (
            not is_tag(tok)
            and not tok.startswith("&")
            and html.unescape(tok).isspace()
        )
        if is_space:
            word_width = next_word_width(i + 1)
            if word_width > 0 and col > 0 and col + visible_width(tok) + word_width > max_cols:
                # The outer routine adds the original line ending and hanging
                # indentation between chunks. The whitespace is replaced by
                # that newline, but no HTML tag is changed or duplicated.
                chunks.append(current)
                current = ""
                col = 0
                continue

        current += tok
        col += visible_width(tok)

    if current or not chunks:
        chunks.append(current)
    return chunks


def permanently_wrap_pre_lines(file_lines, terminal_width=200):
    """Insert real newline characters in long transcript lines inside <pre> blocks.

    Continuation lines are indented to the first character of the dialogue body,
    directly after the timestamp/speaker prefix.
    """
    mask = compute_pre_mask(file_lines)
    out = []
    wrap_width = max(40, int(terminal_width))
    for idx, raw_line in enumerate(file_lines):
        if idx >= len(mask) or not mask[idx]:
            out.append(raw_line)
            continue
        visible_line_width = len(strip_html(raw_line.rstrip("\r\n")).rstrip().expandtabs(8))
        if visible_line_width <= wrap_width:
            out.append(raw_line)
            continue
        prefix, body, tail = split_editable_html_line(raw_line)
        if not body:
            out.append(raw_line)
            continue
        prefix_cols = len(strip_html(prefix).expandtabs(8))
        body_width = max(20, wrap_width - prefix_cols)
        wrapped = wrap_html_fragment_permanently(body, body_width)
        if len(wrapped) <= 1:
            out.append(raw_line)
            continue

        # Keep the original line ending and trailing HTML break/block tags only
        # on the final physical line.
        line_ending = "\r\n" if raw_line.endswith("\r\n") else ("\n" if raw_line.endswith("\n") else "")
        indent = " " * prefix_cols
        for part_i, part in enumerate(wrapped):
            lead = prefix if part_i == 0 else indent
            ending = tail if part_i == len(wrapped) - 1 else line_ending
            if part_i == len(wrapped) - 1 and not ending and line_ending:
                ending = line_ending
            out.append(lead + part + ending)
    return out


def renumber_line_anchors(file_lines, pre_mask=None, min_width=4):
    """Renumber all <a name="0000"></a> line anchors inside <pre>...</pre> starting at 0.
    Returns the number of lines whose anchor was updated.
    """
    if pre_mask is None:
        pre_mask = compute_pre_mask(file_lines)

    widths = []
    matches = []
    for idx, line in enumerate(file_lines):
        if not pre_mask[idx]:
            continue
        m = ANCHOR_NAME_RE.search(line)
        if m:
            val = m.group(2) if m.group(2) is not None else (m.group(3) or "")
            if val:
                widths.append(len(val))
            matches.append((idx, m))

    if not matches:
        return 0

    pad_w = max(min_width, max(widths, default=min_width), len(str(len(matches) - 1)))
    updated_count = 0
    for seq_num, (idx, m) in enumerate(matches):
        new_num_str = f"{seq_num:0{pad_w}d}"
        old_line = file_lines[idx]
        new_line = (
            old_line[: m.start(1)]
            + f'{m.group(1)}"{new_num_str}"{m.group(4)}'
            + old_line[m.end(4) :]
        )
        if new_line != old_line:
            file_lines[idx] = new_line
            updated_count += 1

    return updated_count


def get_recent_path():
    return os.path.join(get_config_dir(), "speaker_editor_recent.json")


def load_recent(recent_path):
    """Return the persistent Recent scratchpad (up to 100 speaker IDs)."""
    try:
        with open(recent_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            cleaned = []
            seen = set()
            for item in data:
                if isinstance(item, dict):
                    raw_name = item.get("name", "")
                    raw_fg = item.get("fg", item.get("color", ""))
                    raw_bg = item.get("bg", "")
                elif isinstance(item, str):
                    raw_name = item
                    raw_fg = ""
                    raw_bg = ""
                else:
                    continue
                s = sanitize_speaker(str(raw_name).split("#", 1)[0])
                fg = normalize_color(str(raw_fg))
                bg = normalize_color(str(raw_bg))
                if s and s not in seen:
                    seen.add(s)
                    cleaned.append({"name": s, "fg": fg, "bg": bg})
            return cleaned[:100]
    except (OSError, ValueError):
        pass
    return []


def save_recent(recent_path, recent_list):
    try:
        os.makedirs(os.path.dirname(recent_path), exist_ok=True)
        with open(recent_path, "w", encoding="utf-8") as f:
            json.dump(recent_list[:100], f, indent=2)
    except OSError:
        pass


def get_positions_path():
    return os.path.join(get_config_dir(), "speaker_editor_positions.json")


def load_positions(positions_path):
    try:
        with open(positions_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    return {}


def save_position(positions_path, filepath, cursor, top_view_idx):
    try:
        positions = load_positions(positions_path)
        key = os.path.realpath(filepath)
        positions.pop(key, None)
        positions[key] = {"cursor": int(cursor), "top": int(top_view_idx)}
        if len(positions) > 500:
            excess = len(positions) - 500
            for old_key in list(positions.keys())[:excess]:
                del positions[old_key]
        os.makedirs(os.path.dirname(positions_path), exist_ok=True)
        with open(positions_path, "w", encoding="utf-8") as f:
            json.dump(positions, f, indent=2)
    except (OSError, ValueError):
        pass


def sanitize_speaker(name):
    for bad in "<>[]\r\n":
        name = name.replace(bad, "")
    return name.strip()


def format_speaker_id_10(name):
    """Sanitize speaker ID, uppercase it, and enforce 10-character length (pad with '_', or truncate)."""
    name = sanitize_speaker(name)
    if not name:
        return ""
    name = name[:10].strip().upper()
    if not name:
        return ""
    return name.ljust(10, "_")


def extract_speaker_colors(prefix_html):
    """Extract (fg_norm, bg_norm) from <font> / <span> / style attributes in prefix_html."""
    fg = ""
    bg = ""

    fm = FONT_COLOR_ATTR_RE.search(prefix_html)
    if fm:
        val = fm.group(1) or fm.group(2) or fm.group(3) or ""
        fg = normalize_color(val)

    for sm in STYLE_ATTR_RE.finditer(prefix_html):
        style_txt = sm.group(1) if sm.group(1) is not None else (sm.group(2) or "")
        bm = CSS_BG_RE.search(style_txt)
        if bm:
            c = normalize_color(bm.group(1))
            if c:
                bg = c
        cm = CSS_FG_RE.search(style_txt)
        if cm and not fg:
            c = normalize_color(cm.group(1))
            if c:
                fg = c

    return fg, bg


def build_colored_speaker_bracket(prefix, suffix, new_speaker, new_fg="", new_bg=""):
    """Build '[...]' speaker bracket with optional HTML foreground and background colors.
    When a foreground color is set without a background color, emits
    style="background-color:inherit" (same 7-char width as #RRGGBB) to keep raw HTML aligned.
    """
    html_fg = format_html_color_attr(new_fg)
    html_bg = format_html_color_attr(new_bg)

    if not html_fg and not html_bg:
        return prefix + new_speaker + suffix

    clean_prefix = COLOR_WRAPPER_OPEN_RE.sub("", prefix)
    clean_suffix = COLOR_WRAPPER_OPEN_RE.sub("", suffix)

    bg_val = html_bg if html_bg else "inherit"
    if html_fg:
        inner = (
            f'<font color="{html_fg}" style="background-color:{bg_val}">'
            f"{new_speaker}</font>"
        )
    else:
        inner = f'<span style="background-color:{bg_val}">{new_speaker}</span>'

    return f"{clean_prefix}{inner}{clean_suffix}"


def speaker_color_pair(speaker_name):
    h = sum(ord(c) for c in speaker_name)
    return 10 + (h % 6)


def fallback_8_fg_pair(rgb, fallback_name):
    if rgb is None:
        return speaker_color_pair(fallback_name)
    r, g, b = rgb
    if max(r, g, b) - min(r, g, b) < 20:
        return speaker_color_pair(fallback_name)
    best_pair = 10
    best_dist = None
    for pair_id, (pr, pg, pb) in PALETTE_RGB:
        d = (r - pr) ** 2 + (g - pg) ** 2 + (b - pb) ** 2
        if best_dist is None or d < best_dist:
            best_dist = d
            best_pair = pair_id
    return best_pair


def nearest_curses_8(rgb):
    if rgb is None:
        return None
    r, g, b = rgb
    best_c = curses.COLOR_BLACK
    best_dist = None
    for cid, (cr, cg, cb) in CURSES_RGB_8:
        d = (r - cr) ** 2 + (g - cg) ** 2 + (b - cb) ** 2
        if best_dist is None or d < best_dist:
            best_dist = d
            best_c = cid
    return best_c


def format_color_note(fg_color, bg_color):
    fg_lbl = format_html_color_attr(fg_color)
    bg_lbl = format_html_color_attr(bg_color)
    if fg_lbl and bg_lbl:
        return f" ({fg_lbl} on {bg_lbl})"
    if fg_lbl:
        return f" ({fg_lbl})"
    if bg_lbl:
        return f" (bg {bg_lbl})"
    return ""


def wrap_pre_line(full_text, usable_w, align_col, mode, h_scroll=0):
    """Wrap (or horizontally slice) full_text while preserving exact <pre> whitespace.
    Returns list of (indent_cols, start_idx, end_idx) tuples referencing full_text.
    """
    usable_w = max(10, usable_w)
    n = len(full_text)

    if mode == "NONE":
        s = min(h_scroll, n)
        e = min(n, s + usable_w)
        return [(0, s, e)]

    if mode == "PRE" or align_col <= 0 or usable_w - align_col < 15:
        eff_align = 0
    else:
        eff_align = align_col

    if n <= usable_w:
        return [(0, 0, n)]

    rows = []
    lead_end = n - len(full_text.lstrip(" "))
    cut = full_text.rfind(" ", lead_end, usable_w + 1)
    if cut <= lead_end:
        cut = usable_w
        next_i = cut
    else:
        next_i = cut + 1
    rows.append((0, 0, cut))

    chunk_w = max(10, usable_w - eff_align)
    i = next_i
    while i < n:
        if n - i <= chunk_w:
            rows.append((eff_align, i, n))
            break
        cut = full_text.rfind(" ", i, i + chunk_w + 1)
        if cut <= i:
            cut = i + chunk_w
            next_i = cut
        else:
            next_i = cut + 1
        rows.append((eff_align, i, cut))
        i = next_i

    return rows


def wrap_for_editor(text, width):
    """Word-wrap one editable string without losing spaces or source indices.

    Every character remains represented by exactly one returned range. This is
    important because cursor positions are offsets into the original string.
    Long unbroken words are hard-wrapped at the available width.
    """
    width = max(1, width)
    n = len(text)
    if n == 0:
        return [(0, 0, "")]

    lines = []
    start = 0
    while start < n:
        end = min(start + width, n)
        if end < n:
            # Prefer a whitespace boundary, but include the whitespace in the
            # preceding range so neither the display nor cursor map drops it.
            space = text.rfind(" ", start + 1, end + 1)
            if space >= start + 1:
                end = space + 1
        if end <= start:  # defensive progress guarantee
            end = min(start + width, n)
        lines.append((start, end, text[start:end]))
        start = end

    # Provide an empty visual row when the cursor is immediately after a full
    # width final row, allowing the insertion point to remain visible.
    if lines[-1][1] == n and len(lines[-1][2]) >= width:
        lines.append((n, n, ""))
    return lines


def pos_to_row_col(lines, pos):
    for r, (start, end, _) in enumerate(lines):
        is_last = r == len(lines) - 1
        if (start <= pos < end) or (is_last and start <= pos <= end):
            return r, pos - start
    last_start = lines[-1][0]
    return len(lines) - 1, max(0, pos - last_start)


class SpeakerEditor:
    def __init__(
        self,
        filepath,
        config_path,
        dict_path,
        mp3_dir,
        explicit_audio=None,
        preferred_player="auto",
        make_backup=True,
        resize_note=None,
        html_bgcolor="",
        use_html_bg=False,
        spell_enabled=True,
        auto_play=False,
    ):
        self.filepath = filepath
        self.config_path = config_path
        self.make_backup = make_backup
        self.backup_done = False

        self.speakers = load_config(config_path)  # [(code, name, fg, bg, comment), ...]
        self.recent_path = get_recent_path()
        self.recent_speakers = load_recent(self.recent_path)  # persistent picker scratchpad
        self.session_recent_speakers = []  # resets each time the editor starts
        self.positions_path = get_positions_path()
        self.spell_checker = SpellChecker(dict_path)
        self.spell_enabled = bool(spell_enabled and self.spell_checker.available)

        with open(filepath, "r", encoding="utf-8", errors="replace", newline="") as f:
            self.file_lines = f.readlines()

        self.pre_mask = []
        self.view_indices = []
        self.ts_times = []
        self.ts_view_map = []
        self._rebuild_view_indices()

        self.audio_path, self.audio_note = resolve_local_audio_path(
            filepath, self.file_lines, mp3_dir, explicit_audio
        )
        self.audio = AudioController(preferred=preferred_player)
        self.follow_audio = True
        self.auto_play = auto_play
        self.last_followed_view = None
        self.last_drawn_audio_sec = -1

        first_speaker_view = 0
        for v_i, f_i in enumerate(self.view_indices):
            if SPEAKER_RE.search(self.file_lines[f_i]):
                first_speaker_view = v_i
                break

        saved_positions = load_positions(self.positions_path)
        file_key = os.path.realpath(filepath)
        resumed = False

        if file_key in saved_positions and self.view_indices:
            entry = saved_positions[file_key]
            saved_cursor = entry.get("cursor", first_speaker_view) if isinstance(entry, dict) else first_speaker_view
            saved_top = entry.get("top", max(0, saved_cursor - 3)) if isinstance(entry, dict) else 0
            max_idx = len(self.view_indices) - 1
            self.cursor = max(0, min(int(saved_cursor), max_idx))
            self.top_view_idx = max(0, min(int(saved_top), self.cursor))
            resumed = True
        else:
            self.cursor = first_speaker_view
            self.top_view_idx = max(0, self.cursor - 3)

        self.undo_stack = []
        self.saved_undo_depth = 0
        self.dirty = False
        self.apply_all = False
        self.auto_advance = False
        self.wrap_mode = "ALIGN"
        self.h_scroll = 0
        self.last_term_width = 200
        self.last_assigned = None  # (name, fg, bg)
        self.copied_speaker = None  # session-only (name, fg, bg); never written to config
        self.last_search = ""
        self.highlight_preview = None  # (anchor, cur) during 'h' highlight mode

        # Bring transcript speaker-bracket colors into line with my_speakers.conf.
        self.config_color_sync_count = self.sync_speaker_colors_from_config()

        self.html_bgcolor = html_bgcolor
        self.use_html_bg = bool(use_html_bg and html_bgcolor)
        self.screen_bg_slot = -1
        self.is_light_bg = False

        self.max_colors = 8
        self.max_pairs = 64
        self.can_init_color = False
        self.custom_rgb_slots = {}
        self.next_color_slot = 16
        self.dynamic_pairs = {}
        self.next_pair_id = 20

        resume_note = f" | Resumed at line {self.cursor + 1}" if resumed else ""
        r_note = f" | {resize_note}" if resize_note else ""
        sp_note = f" | Spell:{self.spell_checker.backend_name}" if self.spell_checker.available else ""
        mp3_note = f" | Audio:{self.audio_note}" if self.audio_path else f" | {self.audio_note}"
        color_sync_note = (
            f" | Config colors updated on {self.config_color_sync_count} line(s)"
            if self.config_color_sync_count else ""
        )
        self.status_msg = (
            f"Loaded {os.path.basename(filepath)}{resume_note}{r_note}{sp_note}{mp3_note}"
            f"{color_sync_note} | F1/?:Help"
        )

    def cleanup_audio(self):
        self.audio.stop()

    def _get_256_slot(self, rgb):
        if self.can_init_color:
            if rgb in self.custom_rgb_slots:
                return self.custom_rgb_slots[rgb]
            max_slot = min(255, self.max_colors - 1)
            if self.next_color_slot <= max_slot:
                slot = self.next_color_slot
                r1000 = round(rgb[0] * 1000 / 255)
                g1000 = round(rgb[1] * 1000 / 255)
                b1000 = round(rgb[2] * 1000 / 255)
                try:
                    curses.init_color(slot, r1000, g1000, b1000)
                    self.custom_rgb_slots[rgb] = slot
                    self.next_color_slot += 1
                    return slot
                except curses.error:
                    self.can_init_color = False
        return rgb_to_xterm256(*rgb)

    def _setup_theme(self, stdscr):
        """Initialize fixed and dynamic curses colors for either HTML bgcolor or terminal default."""
        self.custom_rgb_slots = {}
        self.next_color_slot = 16
        self.dynamic_pairs = {}
        self.next_pair_id = 20

        if self.use_html_bg and self.html_bgcolor:
            bg_rgb = color_to_rgb(self.html_bgcolor)
        else:
            bg_rgb = None

        if bg_rgb is None:
            self.screen_bg_slot = -1
            self.is_light_bg = False
            curses.init_pair(1, curses.COLOR_CYAN, -1)
            curses.init_pair(2, curses.COLOR_BLACK, curses.COLOR_WHITE)
            curses.init_pair(3, curses.COLOR_YELLOW, -1)
            curses.init_pair(4, -1, -1)
            palette = [
                curses.COLOR_GREEN,    # 10
                curses.COLOR_MAGENTA,  # 11
                curses.COLOR_CYAN,     # 12
                curses.COLOR_YELLOW,   # 13
                curses.COLOR_BLUE,     # 14
                curses.COLOR_RED,      # 15
            ]
            for idx, c in enumerate(palette):
                curses.init_pair(10 + idx, c, -1)
            stdscr.bkgd(" ", curses.color_pair(4))
            return

        self.is_light_bg = rgb_luminance(bg_rgb) > 140
        if self.max_colors >= 256:
            bg_slot = self._get_256_slot(bg_rgb)
            self.screen_bg_slot = bg_slot
            if self.is_light_bg:
                base_fg = self._get_256_slot((0, 0, 0))
                link_fg = self._get_256_slot((0, 0, 200))
                hi_fg = self._get_256_slot((150, 0, 0))
                bar_fg = self._get_256_slot((255, 255, 255))
                bar_bg = self._get_256_slot((40, 40, 40))
                fb_palette = LIGHT_BG_PALETTE_RGB
            else:
                base_fg = self._get_256_slot((240, 240, 240))
                link_fg = self._get_256_slot((0, 215, 215))
                hi_fg = self._get_256_slot((255, 220, 0))
                bar_fg = self._get_256_slot((0, 0, 0))
                bar_bg = self._get_256_slot((230, 230, 230))
                fb_palette = PALETTE_RGB

            curses.init_pair(1, link_fg, bg_slot)
            curses.init_pair(2, bar_fg, bar_bg)
            curses.init_pair(3, hi_fg, bg_slot)
            curses.init_pair(4, base_fg, bg_slot)
            for pair_id, rgb in fb_palette:
                curses.init_pair(pair_id, self._get_256_slot(rgb), bg_slot)
        else:
            bg_slot = nearest_curses_8(bg_rgb)
            self.screen_bg_slot = bg_slot
            if self.is_light_bg:
                curses.init_pair(1, curses.COLOR_BLUE, bg_slot)
                curses.init_pair(2, curses.COLOR_WHITE, curses.COLOR_BLACK)
                curses.init_pair(3, curses.COLOR_RED, bg_slot)
                curses.init_pair(4, curses.COLOR_BLACK, bg_slot)
                fb_8 = [
                    curses.COLOR_GREEN,
                    curses.COLOR_MAGENTA,
                    curses.COLOR_BLUE,
                    curses.COLOR_RED,
                    curses.COLOR_BLUE,
                    curses.COLOR_RED,
                ]
            else:
                curses.init_pair(1, curses.COLOR_CYAN, bg_slot)
                curses.init_pair(2, curses.COLOR_BLACK, curses.COLOR_WHITE)
                curses.init_pair(3, curses.COLOR_YELLOW, bg_slot)
                curses.init_pair(4, curses.COLOR_WHITE, bg_slot)
                fb_8 = [
                    curses.COLOR_GREEN,
                    curses.COLOR_MAGENTA,
                    curses.COLOR_CYAN,
                    curses.COLOR_YELLOW,
                    curses.COLOR_BLUE,
                    curses.COLOR_RED,
                ]
            for idx, c in enumerate(fb_8):
                curses.init_pair(10 + idx, c, bg_slot)

        stdscr.bkgd(" ", curses.color_pair(4))

    def _get_or_alloc_pair(self, fg_slot, bg_slot, fallback_pair):
        key = (fg_slot, bg_slot)
        if key in self.dynamic_pairs:
            return self.dynamic_pairs[key]
        if self.next_pair_id < self.max_pairs:
            try:
                curses.init_pair(self.next_pair_id, fg_slot, bg_slot)
                self.dynamic_pairs[key] = self.next_pair_id
                self.next_pair_id += 1
                return self.dynamic_pairs[key]
            except curses.error:
                pass
        return fallback_pair

    def resolve_curses_pair(self, fg_norm, bg_norm, fallback_name):
        fg_rgb = color_to_rgb(fg_norm)
        bg_rgb = color_to_rgb(bg_norm)
        fb_pair = fallback_8_fg_pair(fg_rgb, fallback_name)

        if self.max_colors >= 256:
            if bg_rgb is None:
                if self.use_html_bg and self.screen_bg_slot != -1:
                    if fg_rgb is None:
                        return 4
                    fg_slot = self._get_256_slot(fg_rgb)
                    if fg_slot == self.screen_bg_slot:
                        fg_slot = self._get_256_slot(
                            (0, 0, 0) if self.is_light_bg else (255, 255, 255)
                        )
                    return self._get_or_alloc_pair(fg_slot, self.screen_bg_slot, fb_pair)

                if fg_rgb is None or (max(fg_rgb) - min(fg_rgb) < 20):
                    return speaker_color_pair(fallback_name)
                fg_slot = self._get_256_slot(fg_rgb)
                return self._get_or_alloc_pair(fg_slot, -1, fb_pair)

            bg_slot = self._get_256_slot(bg_rgb)
            if fg_rgb is None:
                fg_rgb = (0, 0, 0) if rgb_luminance(bg_rgb) > 140 else (255, 255, 255)
            fg_slot = self._get_256_slot(fg_rgb)
            if fg_slot == bg_slot:
                fg_slot = self._get_256_slot(
                    (0, 0, 0) if rgb_luminance(bg_rgb) > 140 else (255, 255, 255)
                )
            return self._get_or_alloc_pair(fg_slot, bg_slot, fb_pair)

        if bg_rgb is None:
            if self.use_html_bg and self.screen_bg_slot != -1:
                if fg_rgb is None:
                    return 4
                fg_c = nearest_curses_8(fg_rgb)
                if fg_c == self.screen_bg_slot:
                    fg_c = curses.COLOR_BLACK if self.is_light_bg else curses.COLOR_WHITE
                return self._get_or_alloc_pair(fg_c, self.screen_bg_slot, fb_pair)
            return fb_pair

        bg_c = nearest_curses_8(bg_rgb)
        fg_c = nearest_curses_8(fg_rgb)
        if fg_c is None or fg_c == bg_c:
            if bg_c in (curses.COLOR_WHITE, curses.COLOR_YELLOW, curses.COLOR_CYAN, curses.COLOR_GREEN):
                fg_c = curses.COLOR_BLACK
            else:
                fg_c = curses.COLOR_WHITE
        return self._get_or_alloc_pair(fg_c, bg_c, fb_pair)

    def _save_cursor_position(self):
        save_position(self.positions_path, self.filepath, self.cursor, self.top_view_idx)

    def _rebuild_view_indices(self):
        self.pre_mask = compute_pre_mask(self.file_lines)
        self.view_indices = [
            i
            for i, line in enumerate(self.file_lines)
            if self.pre_mask[i] and (SPEAKER_RE.search(line) or strip_html(line).strip())
        ]
        self._rebuild_timestamp_index()

    def _rebuild_timestamp_index(self):
        self.ts_times = []
        self.ts_view_map = []
        for v_i, f_i in enumerate(self.view_indices):
            t = extract_line_timestamp(self.file_lines[f_i])
            if t is not None:
                if not self.ts_times or t >= self.ts_times[-1]:
                    self.ts_times.append(t)
                    self.ts_view_map.append(v_i)

    def _timestamp_for_view(self, view_idx):
        if not self.view_indices:
            return 0.0
        for v in range(view_idx, -1, -1):
            t = extract_line_timestamp(self.file_lines[self.view_indices[v]])
            if t is not None:
                return t
        return 0.0

    def _view_for_playback_time(self, t_sec):
        if not self.ts_times:
            return None
        idx = bisect.bisect_right(self.ts_times, t_sec + 0.15) - 1
        if idx < 0:
            idx = 0
        return self.ts_view_map[idx]

    def play_current_line(self):
        if not self.audio.available:
            self.status_msg = "Install 'mpv' or 'vlc' to enable audio playback."
            return
        if not self.audio_path:
            self.status_msg = self.audio_note
            return

        target_sec = self._timestamp_for_view(self.cursor)
        if not self.audio.is_running():
            ok, msg = self.audio.start(self.audio_path, start_sec=target_sec)
            self.last_followed_view = self.cursor
            self.status_msg = msg
        else:
            self.audio.seek_abs(target_sec)
            self.last_followed_view = self.cursor
            self.status_msg = f"Seeked to {format_hms(target_sec)} (line {self.cursor + 1})."

    def toggle_audio_pause(self):
        if not self.audio.available:
            self.status_msg = "Install 'mpv' or 'vlc' to enable audio playback."
            return
        if not self.audio.is_running():
            self.play_current_line()
            return
        self.audio.toggle_pause()
        if not self.audio.paused:
            # Re-sync Follow immediately after F2/P resumes playback.
            self.last_followed_view = None
        state = "Paused" if self.audio.paused else "Playing"
        self.status_msg = f"Audio {state} at {format_hms(self.audio.pos_sec)}."

    def seek_audio_relative(self, delta):
        if not self.audio.is_running():
            self.status_msg = "Audio not running. Press Enter to play from current line."
            return
        self.audio.seek_rel(delta)
        self.status_msg = f"Audio at {format_hms(self.audio.pos_sec)}."

    def pick_speed_popup(self, stdscr):
        height, width = stdscr.getmaxyx()
        if height < 10 or width < 32:
            raw = self.prompt_input(
                stdscr,
                f"Playback speed (current {format_speed_label(self.audio.speed)}, 0.25-4.0): ",
            )
            if raw is None or not raw.strip():
                return
            try:
                spd = float(raw.strip().rstrip("xX"))
                if 0.25 <= spd <= 4.0:
                    self.audio.set_speed(spd)
                    self.status_msg = f"Playback speed: {format_speed_label(self.audio.speed)}"
                else:
                    self.status_msg = "Speed must be between 0.25 and 4.0."
            except ValueError:
                self.status_msg = "Invalid speed value."
            return

        items = list(SPEED_STEPS) + ["__CUSTOM__"]
        box_h = min(height - 4, len(items) + 4)
        box_w = min(width - 4, 42)
        top = (height - box_h) // 2
        left = (width - box_w) // 2

        win = curses.newwin(box_h, box_w, top, left)
        win.bkgd(" ", curses.color_pair(4))
        win.keypad(True)

        def redraw_after_move():
            """Redraw the base transcript where the popup used to be, then the popup."""
            try:
                # Moving a curses window does not automatically repaint the
                # screen area it previously occupied. Refresh the underlying
                # stdscr first, then paint the popup at its new coordinates.
                stdscr.touchwin()
                stdscr.noutrefresh()
                win.touchwin()
                win.noutrefresh()
                curses.doupdate()
            except curses.error:
                # The normal editor loop will redraw on its next iteration.
                pass

        sel_idx = min(
            range(len(SPEED_STEPS)),
            key=lambda idx: abs(SPEED_STEPS[idx] - self.audio.speed),
        )
        scroll_top = 0
        list_rows = box_h - 3

        chosen = None
        while True:
            if sel_idx < scroll_top:
                scroll_top = sel_idx
            elif sel_idx >= scroll_top + list_rows:
                scroll_top = sel_idx - list_rows + 1

            win.erase()
            win.box()
            cur_lbl = format_speed_label(self.audio.speed)
            try:
                win.addnstr(
                    0, 2, f" Playback Speed ({cur_lbl}) ", box_w - 4,
                    curses.color_pair(3) | curses.A_BOLD,
                )
                inner_w = box_w - 2
                for r_i in range(list_rows):
                    item_i = scroll_top + r_i
                    if item_i >= len(items):
                        break
                    val = items[item_i]
                    if val == "__CUSTOM__":
                        label = "  [Custom speed...]".ljust(inner_w)
                        attr = curses.color_pair(4) | curses.A_BOLD
                    else:
                        is_cur = abs(val - self.audio.speed) < 0.01
                        mark = "*" if is_cur else " "
                        note = " (Normal)" if abs(val - 1.0) < 0.01 else ""
                        label = f" {mark} {format_speed_label(val)}{note}".ljust(inner_w)
                        attr = (
                            (curses.color_pair(1) | curses.A_BOLD)
                            if is_cur
                            else curses.color_pair(4)
                        )
                    if item_i == sel_idx:
                        attr |= curses.A_REVERSE
                    win.addnstr(1 + r_i, 1, label, inner_w, attr)
                win.addnstr(
                    box_h - 1, 2, " ↑/↓:Move  Enter:Set  Esc:Cancel ", box_w - 4,
                    curses.color_pair(4) | curses.A_DIM,
                )
            except curses.error:
                pass
            win.refresh()

            ch = read_key_safe(win)
            if ch is None:
                continue
            if ch in ("\n", "\r", curses.KEY_ENTER):
                chosen = items[sel_idx]
                break
            elif ch in ("\x1b", "q", "Q", "x", "X", curses.KEY_F4):
                chosen = None
                break
            elif ch in (curses.KEY_UP, "k"):
                if sel_idx > 0:
                    sel_idx -= 1
            elif ch in (curses.KEY_DOWN, "j"):
                if sel_idx < len(items) - 1:
                    sel_idx += 1
            elif ch == curses.KEY_PPAGE:
                sel_idx = max(0, sel_idx - list_rows)
            elif ch == curses.KEY_NPAGE:
                sel_idx = min(len(items) - 1, sel_idx + list_rows)
            elif ch == curses.KEY_HOME:
                sel_idx = 0
            elif ch == curses.KEY_END:
                sel_idx = len(items) - 1

        del win
        stdscr.touchwin()

        if chosen is None:
            self.status_msg = "Speed selection cancelled."
            return

        if chosen == "__CUSTOM__":
            raw = self.prompt_input(
                stdscr,
                f"Custom speed (0.25-4.0, current {cur_lbl}, Esc=Cancel): ",
            )
            if raw is None or not raw.strip():
                self.status_msg = "Speed selection cancelled."
                return
            try:
                spd = float(raw.strip().rstrip("xX"))
            except ValueError:
                self.status_msg = f"Invalid speed '{raw.strip()}'."
                return
            if not (0.25 <= spd <= 4.0):
                self.status_msg = "Speed must be between 0.25 and 4.0."
                return
        else:
            spd = float(chosen)

        self.audio.set_speed(spd)
        self.status_msg = f"Playback speed set to {format_speed_label(self.audio.speed)}."

    def _poll_audio(self):
        if not self.audio.is_running():
            if self.last_drawn_audio_sec != -1:
                self.last_drawn_audio_sec = -1
                return True
            return False

        was_paused = self.audio.paused
        self.audio.poll()
        changed = False

        # Force a fresh timestamp-to-line lookup on resume. Without this,
        # Follow can remain stale if playback resumes within the same mapped
        # transcript line (or the cursor was moved while audio was paused).
        if was_paused and not self.audio.paused:
            self.last_followed_view = None
            changed = True

        cur_sec_int = int(self.audio.pos_sec)
        if cur_sec_int != self.last_drawn_audio_sec or self.audio.paused != was_paused:
            self.last_drawn_audio_sec = cur_sec_int
            changed = True

        if self.follow_audio and not self.audio.paused:
            matched_v = self._view_for_playback_time(self.audio.pos_sec)
            if matched_v is not None and matched_v != self.last_followed_view:
                self.last_followed_view = matched_v
                if matched_v != self.cursor:
                    self.cursor = matched_v
                    changed = True

        return changed

    def _current_file_idx(self):
        if not self.view_indices:
            return None
        return self.view_indices[self.cursor]

    def current_line_html_colors(self):
        file_idx = self._current_file_idx()
        if file_idx is None:
            return "", ""
        m = SPEAKER_RE.search(self.file_lines[file_idx])
        if not m:
            return "", ""
        return extract_speaker_colors(m.group("prefix"))

    def colors_for_speaker(self, speaker_name):
        for _, name, fg, bg, _ in self.speakers:
            if name == speaker_name and (fg or bg):
                return fg, bg
        for item in self.recent_speakers:
            if item["name"] == speaker_name:
                return item.get("fg", ""), item.get("bg", "")
        return "", ""

    def record_recent(self, speaker_name, fg_color="", bg_color=""):
        """Keep session quick-key slots stable; append each newly used ID once."""
        norm_fg = normalize_color(fg_color)
        norm_bg = normalize_color(bg_color)
        updated_item = {"name": speaker_name, "fg": norm_fg, "bg": norm_bg}

        # Session slots are assigned in first-use order and never move during
        # this run. Re-selecting an existing ID refreshes its colors in place.
        session_idx = next(
            (i for i, item in enumerate(self.session_recent_speakers)
             if item["name"] == speaker_name),
            None,
        )
        if session_idx is not None:
            self.session_recent_speakers[session_idx] = updated_item.copy()
        elif len(self.session_recent_speakers) < 10:
            self.session_recent_speakers.append(updated_item.copy())

        # Keep the larger scrollable scratchpad persistent across launches.
        existing_idx = next(
            (i for i, item in enumerate(self.recent_speakers)
             if item["name"] == speaker_name),
            None,
        )
        if existing_idx is not None:
            self.recent_speakers[existing_idx] = updated_item
        else:
            self.recent_speakers.insert(0, updated_item)
        self.recent_speakers = self.recent_speakers[:100]
        save_recent(self.recent_path, self.recent_speakers)

    def sync_speaker_colors_from_config(self):
        """Apply configured HTML colors to every matching speaker bracket."""
        color_map = {}
        for _code, name, fg, bg, _comment in self.speakers:
            if fg or bg:
                color_map[name.strip().upper()] = (fg, bg)

        if not color_map:
            return 0

        changes = []
        for idx, line in enumerate(self.file_lines):
            def replace_match(match):
                speaker_key = match.group("speaker").strip().upper().rstrip("_")
                configured = color_map.get(speaker_key)
                if not configured:
                    return match.group(0)
                fg, bg = configured
                return build_colored_speaker_bracket(
                    match.group("prefix"), match.group("suffix"),
                    match.group("speaker"), fg, bg,
                )

            updated = SPEAKER_RE.sub(replace_match, line)
            if updated != line:
                changes.append((idx, line))
                self.file_lines[idx] = updated

        if changes:
            self.undo_stack.append(("edit", self.cursor, changes))
            self.dirty = len(self.undo_stack) != self.saved_undo_depth
        return len(changes)

    def lookup_by_code(self, code_input):
        raw = code_input.strip()
        if not raw.isdigit():
            return None
        for code, name, fg, bg, _ in self.speakers:
            if code == raw:
                return name, fg, bg
        target = int(raw)
        for code, name, fg, bg, _ in self.speakers:
            if int(code) == target:
                return name, fg, bg
        return None

    def copy_current_speaker(self):
        """Copy the highlighted line's speaker ID and HTML colors in memory only."""
        file_idx = self._current_file_idx()
        if file_idx is None:
            self.status_msg = "No transcript line is selected."
            return
        match = SPEAKER_RE.search(self.file_lines[file_idx])
        if not match:
            self.status_msg = "Highlighted line has no speaker ID to copy."
            return
        name = format_speaker_id_10(html.unescape(strip_html(match.group("speaker"))))
        if not name:
            self.status_msg = "Highlighted line has an empty speaker ID."
            return
        fg, bg = extract_speaker_colors(match.group("prefix"))
        self.copied_speaker = (name, normalize_color(fg), normalize_color(bg))
        color_note = format_color_note(fg, bg)
        self.status_msg = f"Copied {name}{color_note} for this session only (not saved to config)."

    def apply_copied_speaker(self):
        """Apply the session-only copied speaker ID and colors to the current line."""
        if not self.copied_speaker:
            self.status_msg = "Nothing copied yet. Press y on a line with a speaker ID."
            return
        name, fg, bg = self.copied_speaker
        # from_quick_slot=True prevents this temporary clipboard action from
        # modifying the persistent recent-speaker list or speaker config.
        self.assign_speaker(name, new_fg=fg, new_bg=bg, from_quick_slot=True)

    def assign_speaker(self, new_speaker, new_fg="", new_bg="", from_quick_slot=False):
        if not self.view_indices:
            return
        new_speaker = format_speaker_id_10(new_speaker)
        if not new_speaker:
            self.status_msg = "Cancelled / empty speaker ID."
            return

        norm_fg = normalize_color(new_fg)
        norm_bg = normalize_color(new_bg)
        file_idx = self._current_file_idx()
        old_line = self.file_lines[file_idx]
        m = SPEAKER_RE.search(old_line)
        col_note = format_color_note(norm_fg, norm_bg)

        # Case 1: Timestamped line that doesn't have a speaker ID yet -> insert inline
        if not m:
            m_ts = TIMESTAMP_PREFIX_RE.match(old_line)
            if not m_ts:
                self.status_msg = "No speaker ID or timestamp found on this line."
                return

            if not from_quick_slot:
                self.record_recent(new_speaker, norm_fg, norm_bg)

            lead = m_ts.group("lead")
            ts = m_ts.group("ts")
            ws = m_ts.group("ws")
            sep_ws = ws if len(ws) >= 2 else "  "
            bracket = build_colored_speaker_bracket("[", "]", new_speaker, norm_fg, norm_bg)
            rest = old_line[m_ts.end() :]
            updated = f"{lead}{ts}{sep_ws}{bracket}: {rest}"

            self.undo_stack.append(("edit", self.cursor, [(file_idx, old_line)]))
            self.file_lines[file_idx] = updated
            self.dirty = len(self.undo_stack) != self.saved_undo_depth
            self.last_assigned = (new_speaker, norm_fg, norm_bg)
            self.status_msg = f"Inserted {new_speaker}{col_note} on line {self.cursor + 1}."

            if self.auto_advance and self.cursor < len(self.view_indices) - 1:
                self.cursor += 1
            return

        # Case 2: Line already has a speaker ID -> update ID and/or colors
        if not from_quick_slot:
            self.record_recent(new_speaker, norm_fg, norm_bg)

        old_speaker = m.group("speaker")
        changes = []

        if self.apply_all:
            def replacer(match):
                if match.group("speaker") == old_speaker:
                    return build_colored_speaker_bracket(
                        match.group("prefix"),
                        match.group("suffix"),
                        new_speaker,
                        norm_fg,
                        norm_bg,
                    )
                return match.group(0)

            for idx, line in enumerate(self.file_lines):
                if self.pre_mask[idx] and SPEAKER_RE.search(line):
                    updated = SPEAKER_RE.sub(replacer, line)
                    if updated != line:
                        changes.append((idx, line))
                        self.file_lines[idx] = updated
        else:
            replacement = build_colored_speaker_bracket(
                m.group("prefix"),
                m.group("suffix"),
                new_speaker,
                norm_fg,
                norm_bg,
            )
            updated = old_line[: m.start("prefix")] + replacement + old_line[m.end("suffix") :]
            if updated != old_line:
                changes.append((file_idx, old_line))
                self.file_lines[file_idx] = updated

        self.last_assigned = (new_speaker, norm_fg, norm_bg)

        if not changes:
            self.status_msg = f"Already set to '{new_speaker}'."
        else:
            self.undo_stack.append(("edit", self.cursor, changes))
            self.dirty = len(self.undo_stack) != self.saved_undo_depth
            count = len(changes)
            noun = "line" if count == 1 else "lines"
            self.status_msg = f"{old_speaker} -> {new_speaker}{col_note} ({count} {noun} updated)"

        if self.auto_advance and self.cursor < len(self.view_indices) - 1:
            self.cursor += 1

    def _editable_plain_text(self, view_idx):
        file_idx = self.view_indices[view_idx]
        _, raw_body, _ = split_editable_html_line(self.file_lines[file_idx])
        _, _, plain_str, _, _ = tokenize_body_with_highlights(raw_body)
        return plain_str

    def replace_plain_span_in_html_body(self, raw_body, start, end, replacement):
        """Replace a plain-text span while retaining surrounding HTML markup."""
        char_map = []
        for match in BODY_TOKEN_RE.finditer(raw_body):
            tok = match.group(1)
            if tok.startswith("<") and tok.endswith(">"):
                continue
            decoded = html.unescape(tok).expandtabs(8)
            is_entity = tok.startswith("&") and tok.endswith(";")
            if is_entity or len(decoded) != len(tok):
                char_map.extend([(match.start(), match.end())] * len(decoded))
            else:
                for j, _ch in enumerate(decoded):
                    char_map.append((match.start() + j, match.start() + j + 1))
        if start < 0 or end > len(char_map) or start >= end:
            return raw_body
        raw_start = char_map[start][0]
        raw_end = char_map[end - 1][1]
        return raw_body[:raw_start] + html.escape(replacement, quote=False) + raw_body[raw_end:]

    def spelling_suggestions_ui(self, stdscr):
        """Choose an Aspell correction for a misspelled word on the current line."""
        if not self.view_indices:
            return
        if not self.spell_checker.available:
            self.status_msg = "No spelling dictionary is available."
            return
        view_idx = self.cursor
        file_idx = self.view_indices[view_idx]
        old_line = self.file_lines[file_idx]
        fixed_prefix, raw_body, tail_part = split_editable_html_line(old_line)
        _, _, plain_text, _, _ = tokenize_body_with_highlights(raw_body)
        bad = self.spell_checker.get_misspelled_spans(plain_text)
        if not bad:
            self.status_msg = "No spelling errors on this line."
            return
        if not shutil.which("aspell"):
            self.status_msg = "Aspell is needed for spelling suggestions (aspell -a)."
            return

        bad_idx = 0
        while True:
            start, end, word = bad[bad_idx]
            suggestions = self.spell_checker.get_suggestions(word)
            if not suggestions:
                self.status_msg = f'No Aspell suggestions for "{word}".'
                return
            height, width = stdscr.getmaxyx()
            if height < 8 or width < 30:
                self.status_msg = "Terminal too small for spelling suggestions."
                return
            box_h = min(height - 4, max(8, min(len(suggestions), 12) + 5))
            box_w = min(width - 4, max(36, min(64, max(len(word) + 18, max(map(len, suggestions)) + 6))))
            top, left = (height - box_h) // 2, (width - box_w) // 2
            win = curses.newwin(box_h, box_w, top, left)
            win.keypad(True)
            win.bkgd(" ", curses.color_pair(4))
            sel = 0
            scroll = 0
            rows = box_h - 4
            chosen = None
            while True:
                if sel < scroll:
                    scroll = sel
                elif sel >= scroll + rows:
                    scroll = sel - rows + 1
                win.erase()
                win.box()
                try:
                    win.addnstr(0, 2, f' Correct "{word}" ', box_w - 4, curses.color_pair(3) | curses.A_BOLD)
                    for r in range(rows):
                        i = scroll + r
                        if i >= len(suggestions):
                            break
                        label = " " + suggestions[i]
                        attr = curses.color_pair(4)
                        if i == sel:
                            attr |= curses.A_REVERSE | curses.A_BOLD
                        win.addnstr(1 + r, 1, label.ljust(box_w - 2), box_w - 2, attr)
                    hint = " ↑/↓ Select  Enter:Replace  n:Next error  Esc:Cancel "
                    win.addnstr(box_h - 2, 1, hint, box_w - 2, curses.color_pair(4) | curses.A_DIM)
                except curses.error:
                    pass
                win.refresh()
                key = read_key_safe(win)
                if key is None:
                    continue
                if key in ("\n", "\r", curses.KEY_ENTER):
                    chosen = suggestions[sel]
                    break
                if key == "\x1b":
                    break
                if key in (curses.KEY_UP, "k"):
                    sel = max(0, sel - 1)
                elif key in (curses.KEY_DOWN, "j"):
                    sel = min(len(suggestions) - 1, sel + 1)
                elif key in ("n", "N"):
                    bad_idx = (bad_idx + 1) % len(bad)
                    break
            del win
            stdscr.touchwin()
            if chosen is not None:
                # Match the original word's capitalization style.
                if word.isupper():
                    chosen = chosen.upper()
                elif word[:1].isupper():
                    chosen = chosen[:1].upper() + chosen[1:]
                new_body = self.replace_plain_span_in_html_body(raw_body, start, end, chosen)
                new_line = fixed_prefix + new_body + tail_part
                if new_line != old_line:
                    self.undo_stack.append(("edit", view_idx, [(file_idx, old_line)]))
                    self.file_lines[file_idx] = new_line
                    self.dirty = len(self.undo_stack) != self.saved_undo_depth
                    self.status_msg = f'Replaced "{word}" with "{chosen}".'
                else:
                    self.status_msg = "Transcript unchanged."
                return
            # n advances to the next misspelling on this line; Esc cancels.
            if key == "\x1b":
                self.status_msg = "Spelling correction cancelled."
                return

    def add_word_to_dictionary_ui(self, stdscr):
        if not self.spell_checker.available:
            self.status_msg = (
                "No spell dictionary found (install 'aspell', 'hunspell', or 'wamerican')."
            )
            return
        if not self.view_indices:
            return

        plain_str = self._editable_plain_text(self.cursor)
        bad_spans = self.spell_checker.get_misspelled_spans(plain_str)
        bad_words = list(dict.fromkeys(w for _, _, w in bad_spans))

        word_to_add = None
        if len(bad_words) == 1:
            w0 = bad_words[0]
            height, width = stdscr.getmaxyx()
            msg = f' Add "{w0}" to dictionary? [Y/n/c=custom]: '
            stdscr.move(height - 1, 0)
            stdscr.clrtoeol()
            try:
                stdscr.addnstr(height - 1, 0, msg, width - 1, curses.color_pair(3) | curses.A_BOLD)
            except curses.error:
                pass
            stdscr.refresh()
            while True:
                ch = read_key_safe(stdscr)
                if ch is None:
                    continue
                if ch in ("\n", "\r", curses.KEY_ENTER, "y", "Y"):
                    word_to_add = w0
                    break
                elif ch in ("c", "C"):
                    word_to_add = self.prompt_input(stdscr, "Word to add (Esc=Cancel): ")
                    break
                elif ch in ("n", "N", "\x1b"):
                    self.status_msg = "Add to dictionary cancelled."
                    return
        elif len(bad_words) > 1:
            word_to_add = self.pick_dict_word_popup(stdscr, bad_words)
            if word_to_add == "__CUSTOM__":
                word_to_add = self.prompt_input(stdscr, "Word to add (Esc=Cancel): ")
        else:
            word_to_add = self.prompt_input(stdscr, "Add word to dictionary (Esc=Cancel): ")

        if word_to_add is None:
            self.status_msg = "Add to dictionary cancelled."
            return

        cleaned = word_to_add.strip()
        if not cleaned:
            self.status_msg = "Empty word; nothing added."
            return

        added = self.spell_checker.add_word(cleaned)
        dict_name = os.path.basename(self.spell_checker.dict_path)
        if added:
            self.status_msg = f'Added "{cleaned}" to {dict_name}.'
        else:
            self.status_msg = f'"{cleaned}" is already in {dict_name}.'

    def pick_dict_word_popup(self, stdscr, bad_words):
        height, width = stdscr.getmaxyx()
        if height < 10 or width < 32:
            return bad_words[0]

        items = bad_words + ["__CUSTOM__"]
        box_h = min(height - 4, max(8, len(items) + 4))
        box_w = min(width - 4, 48)
        top = (height - box_h) // 2
        left = (width - box_w) // 2

        win = curses.newwin(box_h, box_w, top, left)
        win.bkgd(" ", curses.color_pair(4))
        win.keypad(True)

        sel_idx = 0
        scroll_top = 0
        list_rows = box_h - 3
        err_pair = self.resolve_curses_pair("FFFFFF", "CC0000", "ERR")

        while True:
            if sel_idx < scroll_top:
                scroll_top = sel_idx
            elif sel_idx >= scroll_top + list_rows:
                scroll_top = sel_idx - list_rows + 1

            win.erase()
            win.box()
            try:
                win.addnstr(0, 2, " Add Word to Dictionary ", box_w - 4, curses.color_pair(3) | curses.A_BOLD)
                inner_w = box_w - 2
                for r_i in range(list_rows):
                    item_i = scroll_top + r_i
                    if item_i >= len(items):
                        break
                    val = items[item_i]
                    if val == "__CUSTOM__":
                        label = " [Type custom word...]".ljust(inner_w)
                        attr = curses.color_pair(4) | curses.A_BOLD
                    else:
                        label = f" {val}".ljust(inner_w)
                        attr = curses.color_pair(err_pair) | curses.A_BOLD
                    if item_i == sel_idx:
                        attr |= curses.A_REVERSE
                    win.addnstr(1 + r_i, 1, label, inner_w, attr)
                win.addnstr(
                    box_h - 1, 2, " ↑/↓:Move  Enter:Add  Esc:Cancel ", box_w - 4,
                    curses.color_pair(4) | curses.A_DIM,
                )
            except curses.error:
                pass
            win.refresh()

            ch = read_key_safe(win)
            if ch is None:
                continue
            if ch in ("\n", "\r", curses.KEY_ENTER):
                result = items[sel_idx]
                break
            elif ch == "\x1b":
                result = None
                break
            elif ch in (curses.KEY_UP, "k"):
                if sel_idx > 0:
                    sel_idx -= 1
            elif ch in (curses.KEY_DOWN, "j"):
                if sel_idx < len(items) - 1:
                    sel_idx += 1

        del win
        stdscr.touchwin()
        return result

    def jump_to_spell_error(self, direction=1):
        if not self.spell_checker.available:
            self.status_msg = (
                "No spell dictionary found (install 'aspell', 'hunspell', or 'wamerican')."
            )
            return
        if not self.view_indices:
            return
        if not self.spell_enabled:
            self.spell_enabled = True

        all_texts = [self._editable_plain_text(v_i) for v_i in range(len(self.view_indices))]
        self.spell_checker.warm_cache_for_texts(all_texts)

        n = len(self.view_indices)
        for step in range(1, n + 1):
            idx = (self.cursor + direction * step) % n
            bad = self.spell_checker.get_misspelled_spans(all_texts[idx])
            if bad:
                self.cursor = idx
                words_preview = ", ".join(dict.fromkeys(w for _, _, w in bad[:4]))
                self.status_msg = f"Spelling (line {idx + 1}): {words_preview}"
                return
        self.status_msg = "No spelling errors found in transcript!"

    def highlight_mode(self, stdscr):
        if not self.view_indices:
            return

        orig_cursor = self.cursor
        anchor = (self.cursor, 0)
        cur = (self.cursor, 0)
        self.status_msg = "Highlight mode: drag with arrows, Space=set start, Enter=apply, Esc=cancel"

        while True:
            self.cursor = cur[0]
            self.highlight_preview = (anchor, cur)
            self.draw(stdscr)
            ch = read_key_safe(stdscr)
            if ch is None:
                continue

            cur_v, cur_c = cur
            line_txt = self._editable_plain_text(cur_v)
            line_len = len(line_txt)

            if ch in ("\x1b", "q", "Q", "h", "H"):
                self.highlight_preview = None
                self.cursor = orig_cursor
                self.status_msg = "Highlight cancelled."
                return
            elif ch == " ":
                anchor = cur
                self.status_msg = f"Highlight start anchored at line {cur_v + 1}, col {cur_c}."
            elif ch == curses.KEY_LEFT:
                if cur_c > 0:
                    cur = (cur_v, cur_c - 1)
                elif cur_v > 0:
                    prev_len = len(self._editable_plain_text(cur_v - 1))
                    cur = (cur_v - 1, prev_len)
            elif ch == curses.KEY_RIGHT:
                if cur_c < line_len:
                    cur = (cur_v, cur_c + 1)
                elif cur_v < len(self.view_indices) - 1:
                    cur = (cur_v + 1, 0)
            elif ch in (curses.KEY_UP, "k"):
                if cur_v > 0:
                    prev_len = len(self._editable_plain_text(cur_v - 1))
                    cur = (cur_v - 1, min(cur_c, prev_len))
            elif ch in (curses.KEY_DOWN, "j"):
                if cur_v < len(self.view_indices) - 1:
                    next_len = len(self._editable_plain_text(cur_v + 1))
                    cur = (cur_v + 1, min(cur_c, next_len))
            elif ch == curses.KEY_HOME:
                cur = (cur_v, 0)
            elif ch == curses.KEY_END:
                cur = (cur_v, line_len)
            elif ch == "w":
                i = cur_c
                while i < line_len and not line_txt[i].isspace():
                    i += 1
                while i < line_len and line_txt[i].isspace():
                    i += 1
                if i == cur_c and cur_c == line_len and cur_v < len(self.view_indices) - 1:
                    cur = (cur_v + 1, 0)
                else:
                    cur = (cur_v, i)
            elif ch == "b":
                if cur_c == 0 and cur_v > 0:
                    prev_len = len(self._editable_plain_text(cur_v - 1))
                    cur = (cur_v - 1, prev_len)
                else:
                    i = cur_c
                    while i > 0 and line_txt[i - 1].isspace():
                        i -= 1
                    while i > 0 and not line_txt[i - 1].isspace():
                        i -= 1
                    cur = (cur_v, i)
            elif ch in ("c", "C", "\n", "\r", curses.KEY_ENTER):
                clear_mode = ch in ("c", "C")
                sel_start, sel_end = sorted([anchor, cur])

                if sel_start == sel_end and not clear_mode:
                    self.highlight_preview = None
                    self.status_msg = "No text selected to highlight (drag with arrows first)."
                    return

                changes = []
                if clear_mode and sel_start == sel_end:
                    v_range = [cur_v]
                    start_v = end_v = cur_v
                    start_c = 0
                    end_c = line_len
                else:
                    start_v, start_c = sel_start
                    end_v, end_c = sel_end
                    v_range = range(start_v, end_v + 1)

                for v_i in v_range:
                    f_i = self.view_indices[v_i]
                    old_line = self.file_lines[f_i]
                    fixed_prefix, raw_body, tail_part = split_editable_html_line(old_line)
                    tokens, trailing_tags, _, _, _ = tokenize_body_with_highlights(raw_body)
                    n_tok = len(tokens)
                    if n_tok == 0:
                        continue

                    s_idx = start_c if v_i == start_v else 0
                    e_idx = end_c if v_i == end_v else n_tok
                    s_idx = max(0, min(s_idx, n_tok))
                    e_idx = max(0, min(e_idx, n_tok))
                    if s_idx >= e_idx:
                        continue

                    val = False if clear_mode else True
                    for t_i in range(s_idx, e_idx):
                        tokens[t_i][3] = val

                    new_body = rebuild_body_from_tokens(tokens, trailing_tags)
                    new_line = fixed_prefix + new_body + tail_part
                    if new_line != old_line:
                        changes.append((f_i, old_line))
                        self.file_lines[f_i] = new_line

                self.highlight_preview = None
                if changes:
                    self.undo_stack.append(("edit", orig_cursor, changes))
                    self.dirty = len(self.undo_stack) != self.saved_undo_depth
                    noun = "line" if len(changes) == 1 else "lines"
                    action = "Cleared highlight on" if clear_mode else "Highlighted"
                    self.status_msg = f"{action} {len(changes)} {noun}."
                else:
                    self.status_msg = "No highlight changes made."
                return

    def _find_nearest_template_line(self, file_idx):
        """Find nearest line inside <pre> with a speaker ID or timestamp."""
        if not self.file_lines:
            return None
        # Check current line, then search backward, then forward
        candidates = [file_idx]
        for dist in range(1, len(self.file_lines)):
            if file_idx - dist >= 0:
                candidates.append(file_idx - dist)
            if file_idx + dist < len(self.file_lines):
                candidates.append(file_idx + dist)

        for idx in candidates:
            if not self.pre_mask[idx]:
                continue
            line = self.file_lines[idx]
            if SPEAKER_RE.search(line):
                return line
        for idx in candidates:
            if not self.pre_mask[idx]:
                continue
            line = self.file_lines[idx]
            if TIMESTAMP_PREFIX_RE.match(line):
                return line
        return None

    def insert_new_line(self, stdscr, above=False):
        """Insert a brand-new line (above or below cursor) copying nearest timestamp & speaker ID."""
        orig_cursor = self.cursor
        if self.view_indices:
            cur_file_idx = self._current_file_idx()
            tpl_line = self._find_nearest_template_line(cur_file_idx)
            insert_idx = cur_file_idx if above else cur_file_idx + 1
        else:
            tpl_line = None
            insert_idx = 0
            for idx, ln in enumerate(self.file_lines):
                if PRE_TAG_RE.search(ln) and "</pre" in ln.lower():
                    insert_idx = idx
                    break
                insert_idx = idx + 1

        has_anchors = any(
            self.pre_mask[i] and ANCHOR_NAME_RE.search(ln)
            for i, ln in enumerate(self.file_lines)
        )

        if tpl_line:
            m = SPEAKER_RE.search(tpl_line)
            if m:
                before_sp = tpl_line[: m.start("prefix")]
                bracket = tpl_line[m.start("prefix") : m.end("suffix")]
                tm = TEXT_AFTER_COLON_RE.match(tpl_line[m.end("suffix") :])
                colon_part = tm.group("colon") if tm else ": "
                tail_part = tm.group("tail") if tm else "\n"
                if not tail_part.endswith(("\n", "\r")):
                    tail_part += "\n"
                sp_label = m.group("speaker")
            else:
                m_ts = TIMESTAMP_PREFIX_RE.match(tpl_line)
                ws = m_ts.group("ws")
                sep_ws = ws if len(ws) >= 2 else "  "
                before_sp = m_ts.group("lead") + m_ts.group("ts") + sep_ws
                bracket = "[SPEAKER_00]"
                colon_part = ": "
                tail_part = "\n"
                sp_label = "SPEAKER_00"
        else:
            anchor_str = '<a name="0000"></a>' if has_anchors else ""
            cur_t = format_hms(self.audio.pos_sec) if self.audio.is_running() else "00:00:00"
            before_sp = f"{anchor_str}[{cur_t} --&gt; {cur_t}]  "
            bracket = "[SPEAKER_00]"
            colon_part = ": "
            tail_part = "\n"
            sp_label = "SPEAKER_00"

        pos_word = "above" if above else "after"
        ctx = f"New line {pos_word} line {orig_cursor + 1} ({sp_label}):"
        res = self.edit_text_popup(stdscr, ctx, "", allow_split=False)
        if res is None:
            self.status_msg = "Insert line cancelled."
            return

        new_text = res[1]
        if not new_text.strip():
            self.status_msg = "Empty text; no line inserted."
            return

        enc_body = html.escape(new_text, quote=False)
        new_line = before_sp + bracket + colon_part + enc_body + tail_part

        if insert_idx > 0 and not self.file_lines[insert_idx - 1].endswith(("\n", "\r")):
            self.file_lines[insert_idx - 1] += "\n"

        self.file_lines.insert(insert_idx, new_line)
        renum_count = renumber_line_anchors(self.file_lines)
        self._rebuild_view_indices()

        try:
            new_view_idx = self.view_indices.index(insert_idx)
        except ValueError:
            new_view_idx = min(orig_cursor, max(0, len(self.view_indices) - 1))

        self.undo_stack.append(("insert", orig_cursor, insert_idx))
        self.dirty = len(self.undo_stack) != self.saved_undo_depth
        self.cursor = new_view_idx
        renum_note = f"; renumbered {renum_count}" if renum_count else ""
        self.status_msg = (
            f"Inserted line {new_view_idx + 1} (copied {sp_label} — 1-0/Space to change, 'u' to undo{renum_note})."
        )

    def delete_current_line(self):
        if not self.view_indices:
            self.status_msg = "Nothing to delete."
            return

        view_idx = self.cursor
        file_idx = self.view_indices[view_idx]
        deleted_line = self.file_lines.pop(file_idx)

        renum_count = renumber_line_anchors(self.file_lines)
        self._rebuild_view_indices()
        if not self.view_indices:
            self.cursor = 0
            self.top_view_idx = 0
        else:
            if self.cursor >= len(self.view_indices):
                self.cursor = len(self.view_indices) - 1
            self.top_view_idx = min(self.top_view_idx, self.cursor)

        self.undo_stack.append(("delete", view_idx, file_idx, deleted_line))
        self.dirty = len(self.undo_stack) != self.saved_undo_depth
        renum_note = f"; renumbered {renum_count}" if renum_count else ""
        self.status_msg = f"Deleted line {view_idx + 1} (press 'u' to undo{renum_note})."

    def _find_preceding_speaker(self, file_idx):
        for i in range(file_idx - 1, max(-1, file_idx - 50), -1):
            if not self.pre_mask[i]:
                break
            m = SPEAKER_RE.search(self.file_lines[i])
            if m:
                return m.group("speaker")
        return None

    def _find_preceding_ts_prefix(self, file_idx):
        for i in range(file_idx - 1, max(-1, file_idx - 50), -1):
            if not self.pre_mask[i]:
                break
            line = self.file_lines[i]
            m = SPEAKER_RE.search(line)
            if m:
                return line[: m.start("prefix")]
            m_ts = TIMESTAMP_PREFIX_RE.match(line)
            if m_ts:
                ws = m_ts.group("ws")
                sep_ws = ws if len(ws) >= 2 else "  "
                return m_ts.group("lead") + m_ts.group("ts") + sep_ws
        return ""

    def edit_transcript_text(self, stdscr):
        if not self.view_indices:
            return
        orig_cursor = self.cursor
        file_idx = self._current_file_idx()
        old_line = self.file_lines[file_idx]
        fixed_prefix, raw_body, tail_part = split_editable_html_line(old_line)
        m = SPEAKER_RE.search(old_line)

        if m:
            before_txt, speaker, _, _, _, _, _ = self.format_line_parts(file_idx)
            b_clean = before_txt.strip()
            header_label = f"{b_clean}  [{speaker}]:" if b_clean else f"[{speaker}]:"
        else:
            prev_sp = self._find_preceding_speaker(file_idx)
            indent_len = len(strip_html(fixed_prefix).expandtabs(8))
            if prev_sp and indent_len > 0:
                header_label = f"Continuation of [{prev_sp}] (indent {indent_len} cols):"
            elif indent_len > 0:
                header_label = f"Wrapped line (indent {indent_len} cols):"
            elif prev_sp:
                header_label = f"Continuation of [{prev_sp}]:"
            else:
                header_label = "Transcript / text line:"

        has_inline_tags = bool(TAG_RE.search(raw_body))
        initial_text = raw_body if has_inline_tags else html.unescape(raw_body)

        res = self.edit_text_popup(stdscr, header_label, initial_text, allow_split=True)
        if res is None:
            self.status_msg = "Transcript edit cancelled."
            return

        action, payload = res[0], res[1:]
        if action == "SAVE":
            new_text = payload[0]
            if has_inline_tags:
                # Preserve existing formatting and avoid nesting URLs already inside <a> tags.
                encoded_body = auto_link_urls(new_text)
            else:
                # Escape transcript text first, then add only the generated anchor markup.
                encoded_body = auto_link_urls(html.escape(new_text, quote=False))
            new_line = fixed_prefix + encoded_body + tail_part

            if new_line == old_line:
                self.status_msg = "Transcript text unchanged."
                return

            self.undo_stack.append(("edit", orig_cursor, [(file_idx, old_line)]))
            self.file_lines[file_idx] = new_line
            self.dirty = len(self.undo_stack) != self.saved_undo_depth
            self.status_msg = f"Updated transcript text (line {orig_cursor + 1})."
            return

        # --- SPLIT action (^B or F6) ---
        split_pos, edited_text = payload
        raw_p1 = edited_text[:split_pos].rstrip()
        raw_p2 = edited_text[split_pos:].lstrip()

        if has_inline_tags:
            raw_p1, raw_p2 = balance_highlight_split_html(raw_p1, raw_p2)
            enc1 = raw_p1
            enc2 = raw_p2
        else:
            enc1 = html.escape(raw_p1, quote=False)
            enc2 = html.escape(raw_p2, quote=False)

        line1 = fixed_prefix + enc1 + tail_part

        if m:
            before_sp = old_line[: m.start("prefix")]
            old_bracket = old_line[m.start("prefix") : m.end("suffix")]
            tm = TEXT_AFTER_COLON_RE.match(old_line[m.end("suffix") :])
            colon_part = tm.group("colon") if tm else ": "
            line2_default_bracket = old_bracket
        else:
            m_ts = TIMESTAMP_PREFIX_RE.match(old_line)
            if m_ts:
                ws = m_ts.group("ws")
                sep_ws = ws if len(ws) >= 2 else "  "
                before_sp = m_ts.group("lead") + m_ts.group("ts") + sep_ws
            else:
                before_sp = self._find_preceding_ts_prefix(file_idx) or fixed_prefix
            colon_part = ": "
            line2_default_bracket = "[SPEAKER_00]"

        picked = self.pick_speaker_popup(stdscr, title_override=" Choose Speaker for Split Line ")
        if picked is not None:
            sp_name, sp_fg, sp_bg = picked
            sp_name = format_speaker_id_10(sp_name)
            norm_fg = normalize_color(sp_fg)
            norm_bg = normalize_color(sp_bg)
            self.record_recent(sp_name, norm_fg, norm_bg)
            self.last_assigned = (sp_name, norm_fg, norm_bg)
            new_bracket = build_colored_speaker_bracket("[", "]", sp_name, norm_fg, norm_bg)
            sp_note = f" -> {sp_name}{format_color_note(norm_fg, norm_bg)}"
        else:
            new_bracket = line2_default_bracket
            sp_note = " (kept ID; press 1-0/i to set or 'u' to undo)"

        line2 = before_sp + new_bracket + colon_part + enc2 + tail_part

        self.file_lines[file_idx] = line1
        self.file_lines.insert(file_idx + 1, line2)
        renum_count = renumber_line_anchors(self.file_lines)
        self._rebuild_view_indices()

        self.undo_stack.append(("split", orig_cursor, file_idx, old_line))
        self.dirty = len(self.undo_stack) != self.saved_undo_depth
        self.cursor = min(orig_cursor + 1, max(0, len(self.view_indices) - 1))
        renum_note = f"; renumbered {renum_count}" if renum_count else ""
        self.status_msg = f"Split line {orig_cursor + 1}{sp_note}{renum_note}."

    def edit_text_popup(self, stdscr, context_label, initial_text, allow_split=False):
        height, width = stdscr.getmaxyx()
        if height < 9 or width < 30:
            res = self.prompt_input(stdscr, "Edit text: ", initial=initial_text)
            return ("SAVE", res) if res is not None else None

        text = initial_text
        pos = len(text)
        scroll_top = 0

        box_w = min(width - 4, 88)
        inner_w = max(10, box_w - 4)
        text_rows = min(max(3, height - 10), 8)
        box_h = text_rows + 5
        top = (height - box_h) // 2
        left = (width - box_w) // 2

        win = curses.newwin(box_h, box_w, top, left)
        win.bkgd(" ", curses.color_pair(4))
        win.keypad(True)

        def redraw_after_move():
            """Restore the underlying screen, then redraw the popup in place."""
            try:
                # Repaint stdscr first so the popup's former location is cleared.
                stdscr.touchwin()
                stdscr.noutrefresh()
                # Then repaint the moved popup above the transcript.
                win.touchwin()
                win.noutrefresh()
                curses.doupdate()
            except curses.error:
                pass

        # Do not enable ncurses mouse reporting here. Leaving mouse events
        # to the terminal preserves normal text selection and copy/paste.
        move_mode = False
        move_step = 2
        shift_up = getattr(curses, "KEY_SR", -10001)
        shift_down = getattr(curses, "KEY_SF", -10002)
        shift_left = getattr(curses, "KEY_SLEFT", -10003)
        shift_right = getattr(curses, "KEY_SRIGHT", -10004)
        move_keys = {
            curses.KEY_UP: ( -move_step, 0),
            curses.KEY_DOWN: ( move_step, 0),
            curses.KEY_LEFT: (0, -move_step),
            curses.KEY_RIGHT: (0, move_step),
        }
        shift_move_keys = {
            shift_up: (-move_step, 0),
            shift_down: (move_step, 0),
            shift_left: (0, -move_step),
            shift_right: (0, move_step),
        }
        try:
            curses.curs_set(1)
        except curses.error:
            pass

        result = None
        split_warn = ""
        live_bad_spans = []
        live_bad_words = []
        live_spell_enabled = bool(self.spell_enabled and self.spell_checker.available)
        live_spell_attr = curses.color_pair(
            self.resolve_curses_pair("FFFFFF", "CC0000", "ERR")
        ) | curses.A_BOLD
        while True:
            # Check completed words while typing. The word currently under the
            # insertion cursor is held back until a delimiter is entered.
            live_bad_spans = []
            live_bad_words = []
            if live_spell_enabled and not TAG_RE.search(text):
                check_text = text
                active = re.search(r"[A-Za-z][A-Za-z'’_-]*", text[max(0, pos-80):min(len(text), pos+80)])
                if active:
                    a0 = max(0, pos-80) + active.start()
                    a1 = max(0, pos-80) + active.end()
                    if a0 <= pos <= a1:
                        check_text = text[:a0] + (" " * (a1-a0)) + text[a1:]
                live_bad_spans = self.spell_checker.get_misspelled_spans(check_text)
                live_bad_words = [check_text[a:b] for a, b, _ in live_bad_spans]
            wrapped = wrap_for_editor(text, inner_w)
            cur_row, cur_col = pos_to_row_col(wrapped, pos)

            if cur_row < scroll_top:
                scroll_top = cur_row
            elif cur_row >= scroll_top + text_rows:
                scroll_top = cur_row - text_rows + 1

            win.erase()
            win.box()
            title = f" Edit Transcript Text (Line {self.cursor + 1}) - F8/Shift+Arrows move "
            if move_mode:
                hint = " MOVE WINDOW: Arrows reposition  F8:Finish moving "
            elif split_warn:
                hint = f" {split_warn} "
            elif live_bad_words:
                if shutil.which("aspell"):
                    hint = f" Misspelled: {', '.join(live_bad_words[:3])}  (Ctrl+G: suggestions) "
                else:
                    hint = f" Misspelled: {', '.join(live_bad_words[:3])} "
            elif allow_split:
                hint = " F8:Move  Shift+Arrows:Move  Enter:Save  ^B/F6:Split  Esc:Cancel "
            else:
                hint = " F8:Move  Shift+Arrows:Move  Enter/Tab:Save  ^U:Clear  Esc:Cancel "

            try:
                win.addnstr(0, 2, title, box_w - 4, curses.color_pair(3) | curses.A_BOLD)
                win.addnstr(1, 2, context_label, box_w - 4, curses.color_pair(1) | curses.A_BOLD)
                win.addnstr(2, 1, "─" * (box_w - 2), box_w - 2, curses.color_pair(4) | curses.A_DIM)
                for r_i in range(text_rows):
                    line_idx = scroll_top + r_i
                    if line_idx < len(wrapped):
                        row_start, row_end, row_text = wrapped[line_idx]
                        # Draw the row in runs so completed misspellings are
                        # highlighted without changing the text being edited.
                        row_bad = []
                        for bad_start, bad_end, _word in live_bad_spans:
                            a = max(row_start, bad_start)
                            b = min(row_end, bad_end)
                            if a < b:
                                row_bad.append((a-row_start, b-row_start))
                        x = 2
                        offset = 0
                        for a, b in row_bad:
                            if a > offset:
                                part = row_text[offset:a]
                                win.addnstr(3 + r_i, x, part, inner_w - (x-2), curses.color_pair(4))
                                x += len(part)
                            part = row_text[a:b]
                            win.addnstr(3 + r_i, x, part, inner_w - (x-2), live_spell_attr)
                            x += len(part)
                            offset = b
                        if offset < len(row_text):
                            win.addnstr(3 + r_i, x, row_text[offset:], inner_w - (x-2), curses.color_pair(4))
                hint_attr = (
                    (curses.color_pair(3) | curses.A_BOLD)
                    if split_warn
                    else (curses.color_pair(4) | curses.A_DIM)
                )
                win.addnstr(box_h - 1, 2, hint, box_w - 4, hint_attr)
                win.move(3 + (cur_row - scroll_top), min(box_w - 2, 2 + cur_col))
            except curses.error:
                pass
            win.refresh()

            ch = read_key_safe(win)
            if ch is None:
                continue

            # Mouse reporting is intentionally left disabled so the terminal
            # can handle text selection and clipboard copy/paste normally.

            # Keyboard window positioning is the reliable alternative to
            # terminal mouse-drag reporting. Shift+Arrow works where ncurses
            # exposes modified-arrow key codes; F8 enables an arrow-key mode
            # that works even in terminals that do not report Shift+Arrow.
            # Python curses exposes function-key constants as KEY_F1..KEY_F12;
            # it does not provide a KEY_F(n) helper.
            f8_key = getattr(curses, "KEY_F8", curses.KEY_F0 + 8)
            if ch == f8_key:
                move_mode = not move_mode
                split_warn = ""
                continue

            delta = shift_move_keys.get(ch)
            if delta is None and move_mode:
                delta = move_keys.get(ch)
            if delta is not None:
                dy, dx = delta
                new_top = max(0, min(height - box_h, top + dy))
                new_left = max(0, min(width - box_w, left + dx))
                if (new_top, new_left) != (top, left):
                    top, left = new_top, new_left
                    win.mvwin(top, left)
                    redraw_after_move()
                continue

            split_warn = ""
            if ch == "\x07" and live_bad_spans and shutil.which("aspell"):
                # Offer Aspell suggestions for the first live error. The
                # correction is applied to the in-memory edit buffer only.
                bad_start, bad_end, bad_word = live_bad_spans[0]
                suggestions = self.spell_checker.get_suggestions(bad_word)
                if suggestions:
                    menu_h = min(len(suggestions) + 2, max(4, height - 4))
                    menu_w = min(max(len(x) for x in suggestions) + 6, width - 4)
                    menu_top = max(0, (height - menu_h) // 2)
                    menu_left = max(0, (width - menu_w) // 2)
                    menu = curses.newwin(menu_h, menu_w, menu_top, menu_left)
                    menu.keypad(True)
                    selected = 0
                    while True:
                        menu.erase(); menu.box()
                        menu.addnstr(0, 2, f" Suggestions: {bad_word} ", menu_w - 4, curses.color_pair(3) | curses.A_BOLD)
                        visible = max(1, menu_h - 2)
                        first = max(0, min(selected - visible + 1, len(suggestions) - visible))
                        for j, suggestion in enumerate(suggestions[first:first+visible]):
                            attr = curses.color_pair(3) | curses.A_REVERSE if first+j == selected else curses.color_pair(4)
                            menu.addnstr(1+j, 2, suggestion, menu_w - 4, attr)
                        menu.refresh()
                        key = read_key_safe(menu)
                        if key in ("\n", "\r", curses.KEY_ENTER):
                            replacement = suggestions[selected]
                            text = text[:bad_start] + replacement + text[bad_end:]
                            pos = bad_start + len(replacement)
                            break
                        if key == "\x1b":
                            break
                        if key == curses.KEY_UP:
                            selected = (selected - 1) % len(suggestions)
                        elif key == curses.KEY_DOWN:
                            selected = (selected + 1) % len(suggestions)
                    del menu
                    win.touchwin()
                else:
                    split_warn = f"No Aspell suggestions for {bad_word}"
            elif ch in ("\n", "\r", curses.KEY_ENTER, "\t"):
                result = ("SAVE", text)
                break
            elif allow_split and ch in ("\x02", curses.KEY_F6):  # Ctrl+B or F6
                p1 = text[:pos].rstrip()
                p2 = text[pos:].lstrip()
                if not p1 or not p2:
                    split_warn = "Move cursor inside text to split!"
                elif text[:pos].count("<") > text[:pos].count(">"):
                    split_warn = "Move cursor outside HTML <...> tag!"
                else:
                    result = ("SPLIT", pos, text)
                    break
            elif ch == "\x1b":  # Esc
                result = None
                break
            elif ch == "\x15":  # Ctrl+U
                text = ""
                pos = 0
            elif ch == "\x01" or ch == curses.KEY_HOME:  # Ctrl+A / Home
                pos = 0
            elif ch == "\x05" or ch == curses.KEY_END:  # Ctrl+E / End
                pos = len(text)
            elif ch == curses.KEY_LEFT:
                if pos > 0:
                    pos -= 1
            elif ch == curses.KEY_RIGHT:
                if pos < len(text):
                    pos += 1
            elif ch == curses.KEY_UP:
                if cur_row > 0:
                    start, _, chunk = wrapped[cur_row - 1]
                    max_off = len(chunk) - 1 if len(chunk) > 0 else 0
                    pos = min(start + cur_col, start + max_off)
            elif ch == curses.KEY_DOWN:
                if cur_row < len(wrapped) - 1:
                    r_next = cur_row + 1
                    start, _, chunk = wrapped[r_next]
                    is_last = r_next == len(wrapped) - 1
                    max_off = len(chunk) if is_last else max(0, len(chunk) - 1)
                    pos = min(start + cur_col, start + max_off)
            elif ch in (curses.KEY_BACKSPACE, "\b", "\x7f"):
                if pos > 0:
                    text = text[: pos - 1] + text[pos:]
                    pos -= 1
            elif ch == curses.KEY_DC:
                if pos < len(text):
                    text = text[:pos] + text[pos + 1 :]
            elif isinstance(ch, str) and ch.isprintable():
                text = text[:pos] + ch + text[pos:]
                pos += 1

        try:
            curses.curs_set(0)
        except curses.error:
            pass
        del win
        stdscr.touchwin()
        return result

    def show_help_popup(self, stdscr):
        height, width = stdscr.getmaxyx()
        if height < 10 or width < 36:
            self.status_msg = (
                "Enter:Play P/F2:Pause f/F3:Follow F4/x:Speed ,/.:±5s w:Wrap b:Bg "
                "h:HL Tab:Text(^B/F6:Split) o/Ins:NewLn d:Del v:Spell m:Fix +:Dict g:All a:Adv u:Undo s:Save q:Quit"
            )
            return

        sections = [
            ("SECTION", "Audio Playback & Timestamp Sync"),
            ("KEY", "Enter", "Play / seek audio to the highlighted line's timestamp"),
            ("KEY", "P  or  F2", "Pause / resume audio playback"),
            ("KEY", "f  or  F3", "Toggle Follow-Audio (cursor follows playback)"),
            ("KEY", ",  /  .", "Seek audio backward / forward by 5 seconds"),
            ("KEY", "F4  or  x", "Open playback speed pop-up menu (0.5x - 3x or custom)"),
            ("KEY", "F5", "Stop audio player"),
            ("BLANK", "", ""),
            ("SECTION", "Navigation, View & Search"),
            ("KEY", "↑ / ↓  or  k / j", "Move up or down one transcript line"),
            ("KEY", "PgUp / PgDn", "Jump up or down one screen page"),
            ("KEY", "Home / End", "Jump to first or last transcript line"),
            ("KEY", "w", "Cycle <pre> wrap mode: ALIGN (col) / PRE / NONE"),
            ("KEY", "← / →", "Scroll horizontally when Wrap is NONE (<pre>)"),
            ("KEY", "b", "Toggle HTML bgcolor vs black/default background"),
            ("KEY", "/", "Search transcript text or speaker IDs"),
            ("KEY", "n", "Jump to next search match"),
            ("BLANK", "", ""),
            ("SECTION", "Speaker ID & HTML Color Editing"),
            ("KEY", "1 - 9, 0", "Assign (or insert) from your 10 most recent speaker IDs"),
            ("KEY", "Space  or  p", "Open pop-up menu to assign or insert a speaker ID"),
            ("KEY", "#", "Assign/insert speaker by config code (e.g. 000, 042)"),
            ("KEY", "i", "Create new 10-char ALL-CAPS ID (+ fg/bg HTML colors)"),
            ("KEY", "r", "Repeat the last assigned speaker ID & colors"),
            ("KEY", "y", "Copy highlighted line's speaker ID + HTML colors (session only; no config write)"),
            ("KEY", "Y", "Apply the temporarily copied speaker ID + colors to the highlighted line"),
            ("KEY", "g", "Toggle update scope: current line ONLY vs ALL matching IDs"),
            ("KEY", "a", "Toggle Auto-Advance (move down 1 line after assigning)"),
            ("BLANK", "", ""),
            ("SECTION", "Transcript, Highlight & Spell Check"),
            ("KEY", "Tab", "Edit text right of ':' (live spellcheck; Ctrl+G suggests corrections)"),
            ("KEY", "  ^B  or  F6", "Inside Tab edit mode: split line at cursor & pick speaker"),
            ("KEY", "o  or  Insert", "Insert new line below (copies nearest timestamp & speaker)"),
            ("KEY", "O", "Insert new line above (copies nearest timestamp & speaker)"),
            ("KEY", "h", "Highlight text (arrows drag, w/b word, Space=anchor, Enter=OK, c=clear)"),
            ("KEY", "d  or  Del", "Delete line & auto-renumber <a name> anchors ('u' undoes)"),
            ("KEY", "v  or  F7", "Toggle spell checker ON / OFF (errors shown in red box)"),
            ("KEY", "m", "Show Aspell spelling suggestions for the current line"),
            ("KEY", "+  or  =", "Add word from current line (or custom) to dictionary"),
            ("KEY", "]  /  [", "Jump to next / previous line with a spelling error"),
            ("BLANK", "", ""),
            ("SECTION", "File, Config & Session"),
            ("KEY", "u", "Undo last speaker, insert, split, highlight, text, or delete"),
            ("KEY", "c", "Reload speaker config file (my_speakers.conf)"),
            ("KEY", "s", "Save & renumber <a name> anchors; remember cursor line"),
            ("KEY", "F1  or  ?", "Show this Help menu"),
            ("KEY", "q", "Quit (remembers last line; prompts if modified)"),
        ]

        box_w = min(width - 2, 78)
        key_w = min(18, max(12, box_w // 4))
        desc_w = max(12, box_w - 4 - key_w - 2)

        rendered_rows = []
        for kind, col1, col2 in (
            (item[0], item[1], item[2] if len(item) > 2 else "")
            for item in sections
        ):
            if kind == "SECTION":
                rendered_rows.append(("SECTION", col1, ""))
            elif kind == "BLANK":
                rendered_rows.append(("BLANK", "", ""))
            else:
                wrapped_desc = textwrap.wrap(col2, width=desc_w) or [""]
                for idx, d_line in enumerate(wrapped_desc):
                    k_label = col1 if idx == 0 else ""
                    rendered_rows.append(("KEY", k_label, d_line))

        box_h = min(height - 2, len(rendered_rows) + 4)
        list_rows = max(1, box_h - 4)
        top = (height - box_h) // 2
        left = (width - box_w) // 2

        win = curses.newwin(box_h, box_w, top, left)
        win.bkgd(" ", curses.color_pair(4))
        win.keypad(True)

        scroll_top = 0
        max_scroll = max(0, len(rendered_rows) - list_rows)

        while True:
            win.erase()
            win.box()
            title = " Help — Keyboard Shortcuts "
            if max_scroll > 0:
                hint = " ↑/↓/PgUp/PgDn:Scroll  Esc/Enter/F1/q:Close "
            else:
                hint = " Press Esc, Enter, F1, Space, or q to Close "

            try:
                win.addnstr(0, 2, title, box_w - 4, curses.color_pair(3) | curses.A_BOLD)
                win.addnstr(1, 2, "─" * (box_w - 4), box_w - 4, curses.color_pair(4) | curses.A_DIM)
            except curses.error:
                pass

            for r_i in range(list_rows):
                item_i = scroll_top + r_i
                if item_i >= len(rendered_rows):
                    break
                kind, k_txt, d_txt = rendered_rows[item_i]
                row_y = 2 + r_i
                try:
                    if kind == "SECTION":
                        win.addnstr(
                            row_y, 2, k_txt, box_w - 4, curses.color_pair(1) | curses.A_BOLD
                        )
                    elif kind == "KEY":
                        if k_txt:
                            win.addnstr(
                                row_y,
                                2,
                                k_txt.ljust(key_w),
                                key_w,
                                curses.color_pair(3) | curses.A_BOLD,
                            )
                        win.addnstr(row_y, 2 + key_w + 2, d_txt, desc_w, curses.color_pair(4))
                except curses.error:
                    pass

            try:
                win.addnstr(box_h - 1, 2, hint, box_w - 4, curses.color_pair(4) | curses.A_DIM)
            except curses.error:
                pass
            win.refresh()

            ch = read_key_safe(win)
            if ch is None:
                continue
            if ch in (
                "\x1b",
                "\n",
                "\r",
                curses.KEY_ENTER,
                "q",
                "Q",
                "?",
                " ",
                curses.KEY_F1,
            ):
                break
            elif ch in (curses.KEY_UP, "k"):
                if scroll_top > 0:
                    scroll_top -= 1
            elif ch in (curses.KEY_DOWN, "j"):
                if scroll_top < max_scroll:
                    scroll_top += 1
            elif ch == curses.KEY_PPAGE:
                scroll_top = max(0, scroll_top - list_rows)
            elif ch == curses.KEY_NPAGE:
                scroll_top = min(max_scroll, scroll_top + list_rows)
            elif ch == curses.KEY_HOME:
                scroll_top = 0
            elif ch == curses.KEY_END:
                scroll_top = max_scroll

        del win
        stdscr.touchwin()

    def undo(self):
        if not self.undo_stack:
            self.status_msg = "Nothing to undo."
            return

        entry = self.undo_stack.pop()
        if entry[0] == "delete":
            _, view_idx, file_idx, deleted_line = entry
            self.file_lines.insert(file_idx, deleted_line)
            renumber_line_anchors(self.file_lines)
            self._rebuild_view_indices()
            self.cursor = min(view_idx, max(0, len(self.view_indices) - 1))
            self.status_msg = f"Restored deleted line {self.cursor + 1}."
        elif entry[0] == "insert":
            _, orig_cursor, insert_idx = entry
            if 0 <= insert_idx < len(self.file_lines):
                self.file_lines.pop(insert_idx)
            renumber_line_anchors(self.file_lines)
            self._rebuild_view_indices()
            self.cursor = min(orig_cursor, max(0, len(self.view_indices) - 1))
            self.status_msg = f"Undid line insert (returned to line {self.cursor + 1})."
        elif entry[0] == "split":
            _, orig_cursor, file_idx, old_line = entry
            if 0 <= file_idx + 1 < len(self.file_lines):
                self.file_lines.pop(file_idx + 1)
            self.file_lines[file_idx] = old_line
            renumber_line_anchors(self.file_lines)
            self._rebuild_view_indices()
            self.cursor = min(orig_cursor, max(0, len(self.view_indices) - 1))
            self.status_msg = f"Undid line split (restored line {self.cursor + 1})."
        else:
            _, view_idx, changes = entry
            for file_idx, old_line in changes:
                self.file_lines[file_idx] = old_line
            self.cursor = min(view_idx, max(0, len(self.view_indices) - 1))
            count = len(changes)
            noun = "line" if count == 1 else "lines"
            self.status_msg = f"Undid last change ({count} {noun} restored)."

        if len(self.undo_stack) < self.saved_undo_depth:
            self.saved_undo_depth = -1
        self.dirty = len(self.undo_stack) != self.saved_undo_depth

    def save(self):
        if self.make_backup and not self.backup_done:
            bak_path = self.filepath + ".bak"
            shutil.copy2(self.filepath, bak_path)
            self.backup_done = True

        # Renumber anchors in the editor's source lines, then write a separately
        # wrapped copy. Keeping the in-memory line structure unchanged preserves
        # undo history and prevents save-time wrapping from disturbing the cursor.
        renum_count = renumber_line_anchors(self.file_lines, self.pre_mask)
        output_lines = permanently_wrap_pre_lines(self.file_lines, self.last_term_width)
        with open(self.filepath, "w", encoding="utf-8", newline="") as f:
            f.writelines(output_lines)

        self.saved_undo_depth = len(self.undo_stack)
        self.dirty = False
        self._save_cursor_position()
        bak_note = f" (backup: {os.path.basename(self.filepath)}.bak)" if self.make_backup else ""
        renum_note = f" | renumbered {renum_count} anchors" if renum_count else ""
        self.status_msg = f"Saved {os.path.basename(self.filepath)}{bak_note}{renum_note}"

    def format_line_parts(self, file_idx):
        raw = self.file_lines[file_idx]
        m = SPEAKER_RE.search(raw)
        if m:
            before = strip_html(raw[: m.start("prefix")]).expandtabs(8)
            speaker = m.group("speaker")
            fg_color, bg_color = extract_speaker_colors(m.group("prefix"))
            after_raw = raw[m.end("suffix") :]
            tm = TEXT_AFTER_COLON_RE.match(after_raw)
            if tm:
                colon_disp = strip_html(tm.group("colon")).expandtabs(8)
                _, _, body_plain, body_hl, body_links = tokenize_body_with_highlights(tm.group("body"))
                after = colon_disp + body_plain
                offset_in_after = len(colon_disp)
                hl_spans = [(s + offset_in_after, e + offset_in_after) for s, e in body_hl]
                link_spans = [(s + offset_in_after, e + offset_in_after) for s, e in body_links]
            else:
                after = strip_html(after_raw).rstrip("\r\n").expandtabs(8)
                hl_spans = []
                link_spans = []
            return before, speaker, after, fg_color, bg_color, hl_spans, link_spans

        m_ts = TIMESTAMP_PREFIX_RE.match(raw)
        if m_ts:
            before = strip_html(raw[: m_ts.end()]).expandtabs(8)
            rest_raw = raw[m_ts.end() :]
            am = AFTER_TS_RE.match(rest_raw)
            raw_body = am.group("body") if am else rest_raw.rstrip("\r\n")
            _, _, after, hl_spans, link_spans = tokenize_body_with_highlights(raw_body)
            return before, None, after, "", "", hl_spans, link_spans

        pm = PLAIN_LINE_RE.match(raw)
        if pm:
            before = pm.group("lead").expandtabs(8)
            _, _, after, hl_spans, link_spans = tokenize_body_with_highlights(pm.group("body"))
            return before, None, after, "", "", hl_spans, link_spans

        txt = strip_html(raw).rstrip("\r\n").expandtabs(8)
        return "", None, txt, "", "", [], []

    def wrap_view_line(self, view_idx, width):
        file_idx = self.view_indices[view_idx]
        before, speaker, after, fg_color, bg_color, raw_hl_spans, raw_link_spans = self.format_line_parts(file_idx)
        usable_w = max(10, width - 3)

        if speaker is not None:
            speaker_tag = f"[{speaker}]"
            full_text = f"{before}{speaker_tag}{after}"
            after_start = len(before) + len(speaker_tag)
            if after.startswith(":"):
                after_colon_spaces = len(after) - 1 - len(after[1:].lstrip(" "))
                colon_prefix_len = 1 + after_colon_spaces
            else:
                colon_prefix_len = 0
            text_start_col = after_start + colon_prefix_len
            align_col = text_start_col
            hl_spans = [(after_start + s, after_start + e) for s, e in raw_hl_spans]
            link_spans = [(after_start + s, after_start + e) for s, e in raw_link_spans]
        elif before:
            speaker_tag = ""
            full_text = f"{before}{after}"
            text_start_col = len(before)
            align_col = text_start_col
            hl_spans = [(text_start_col + s, text_start_col + e) for s, e in raw_hl_spans]
            link_spans = [(text_start_col + s, text_start_col + e) for s, e in raw_link_spans]
        else:
            speaker_tag = ""
            full_text = after
            text_start_col = 0
            align_col = len(full_text) - len(full_text.lstrip(" "))
            hl_spans = list(raw_hl_spans)
            link_spans = list(raw_link_spans)

        rows = wrap_pre_line(
            full_text,
            usable_w=usable_w,
            align_col=align_col,
            mode=self.wrap_mode,
            h_scroll=self.h_scroll,
        )
        return rows, full_text, before, speaker, speaker_tag, fg_color, bg_color, text_start_col, hl_spans, link_spans

    def ensure_cursor_visible(self, list_height, width):
        if not self.view_indices or list_height <= 0:
            return

        # During active Follow-Audio playback, keep the current transcript line
        # around the vertical center of the viewport instead of letting it ride
        # down to the bottom edge. Count wrapped display rows, not just source
        # lines, so this also behaves sensibly when word wrapping is enabled.
        if self.follow_audio and self.audio.is_running() and not self.audio.paused:
            target_rows_above = max(0, list_height // 2)
            rows_above = 0
            candidate = self.cursor
            while candidate > 0 and rows_above < target_rows_above:
                candidate -= 1
                rows, _, _, _, _, _, _, _, _, _ = self.wrap_view_line(candidate, width)
                rows_above += max(1, len(rows))
            self.top_view_idx = max(0, candidate)
            return

        # Normal manual-navigation behavior: scroll only enough to make the
        # selected line visible, preserving the user's existing viewport.
        if self.cursor < self.top_view_idx:
            self.top_view_idx = self.cursor
            return

        while self.top_view_idx < self.cursor:
            rows_count = 0
            for idx in range(self.top_view_idx, self.cursor + 1):
                rows, _, _, _, _, _, _, _, _, _ = self.wrap_view_line(idx, width)
                rows_count += len(rows)
            if rows_count <= list_height:
                break
            self.top_view_idx += 1

    def search(self, query, start_offset=1):
        if not query or not self.view_indices:
            return
        q = query.lower()
        n = len(self.view_indices)
        for step in range(start_offset, n + 1):
            idx = (self.cursor + step) % n
            plain = strip_html(self.file_lines[self.view_indices[idx]]).lower()
            if q in plain:
                self.cursor = idx
                self.status_msg = f"Match for '{query}' (line {idx + 1})"
                return
        self.status_msg = f"No match for '{query}'"

    def prompt_input(self, stdscr, prompt_text, initial=""):
        height, width = stdscr.getmaxyx()
        buf = list(initial)
        pos = len(buf)
        try:
            curses.curs_set(1)
        except curses.error:
            pass

        while True:
            stdscr.move(height - 1, 0)
            stdscr.clrtoeol()
            prefix = f" {prompt_text}"
            text = "".join(buf)
            max_len = max(1, width - 1)

            if len(prefix) < max_len - 4:
                avail = max_len - len(prefix)
                scroll = max(0, pos - avail + 1)
                vis_text = text[scroll : scroll + avail]
                display = prefix + vis_text
                cursor_x = min(max_len - 1, len(prefix) + (pos - scroll))
            else:
                display = (prefix + text)[-max_len:]
                cursor_x = min(max_len - 1, len(display))

            try:
                stdscr.addnstr(height - 1, 0, display, max_len, curses.color_pair(3) | curses.A_BOLD)
                stdscr.move(height - 1, cursor_x)
            except curses.error:
                pass
            stdscr.refresh()

            ch = read_key_safe(stdscr)
            if ch is None:
                continue
            if ch in ("\n", "\r", curses.KEY_ENTER):
                result = "".join(buf)
                break
            elif ch == "\x1b":  # Esc
                result = None
                break
            elif ch == "\x15":  # Ctrl+U
                buf.clear()
                pos = 0
            elif ch == curses.KEY_LEFT:
                if pos > 0:
                    pos -= 1
            elif ch == curses.KEY_RIGHT:
                if pos < len(buf):
                    pos += 1
            elif ch == curses.KEY_HOME:
                pos = 0
            elif ch == curses.KEY_END:
                pos = len(buf)
            elif ch in (curses.KEY_BACKSPACE, "\b", "\x7f"):
                if pos > 0:
                    del buf[pos - 1]
                    pos -= 1
            elif ch == curses.KEY_DC:
                if pos < len(buf):
                    del buf[pos]
            elif isinstance(ch, str) and ch.isprintable():
                buf.insert(pos, ch)
                pos += 1

        try:
            curses.curs_set(0)
        except curses.error:
            pass
        return result

    def pick_speaker_popup(self, stdscr, title_override=None):
        height, width = stdscr.getmaxyx()
        if height < 10 or width < 36:
            self.status_msg = "Terminal too small for picker popup (use '#' + code)."
            return None

        # Put this-session MRU speakers first, followed by the persistent
        # Recent scratchpad, then the remaining configured speakers.
        configured_by_name = {item[1]: item for item in self.speakers}
        recent_items = []
        recent_names = set()
        picker_recents = self.session_recent_speakers + self.recent_speakers
        for recent in picker_recents:
            name = recent.get("name", "")
            if not name or name in recent_names:
                continue
            recent_names.add(name)
            configured = configured_by_name.get(name)
            if configured:
                code, _name, fg, bg, comment = configured
                recent_items.append(
                    (code, name, fg or recent.get("fg", ""),
                     bg or recent.get("bg", ""),
                     f"Recent · {comment}" if comment else "Recent scratchpad")
                )
            else:
                recent_items.append(
                    ("REC", name, recent.get("fg", ""), recent.get("bg", ""),
                     "Recent scratchpad")
                )
        remaining_items = [
            item for item in self.speakers if item[1] not in recent_names
        ]
        all_items = recent_items + remaining_items
        code_w = max(3, max((len(c) for c, _, _, _, _ in all_items), default=3))
        box_h = min(height - 4, max(10, len(all_items) + 5))
        box_w = min(width - 4, 82)
        top = (height - box_h) // 2
        left = (width - box_w) // 2

        win = curses.newwin(box_h, box_w, top, left)
        win.bkgd(" ", curses.color_pair(4))
        win.keypad(True)

        query = ""
        sel_idx = 0
        scroll_top = 0
        list_rows = box_h - 4

        while True:
            q_low = query.lower()
            filtered = [
                (code, name, fg, bg, comment)
                for code, name, fg, bg, comment in all_items
                if not q_low or q_low in f"{code} {name} {fg} {bg} {comment}".lower()
            ]
            if sel_idx >= len(filtered):
                sel_idx = max(0, len(filtered) - 1)
            if sel_idx < scroll_top:
                scroll_top = sel_idx
            elif sel_idx >= scroll_top + list_rows:
                scroll_top = sel_idx - list_rows + 1

            win.erase()
            win.box()
            base_title = title_override or " Choose Speaker (Recent first) "
            title = f"{base_title}({len(filtered)}/{len(all_items)}) "
            try:
                win.addnstr(0, 2, title, box_w - 4, curses.color_pair(3) | curses.A_BOLD)
                win.addnstr(1, 2, f"Filter: {query}_", box_w - 4, curses.color_pair(4) | curses.A_BOLD)
                win.addnstr(2, 1, "─" * (box_w - 2), box_w - 2, curses.color_pair(4) | curses.A_DIM)
            except curses.error:
                pass

            if not filtered:
                try:
                    win.addnstr(
                        3, 2, "(no matches - Backspace or Esc)", box_w - 4,
                        curses.color_pair(4) | curses.A_DIM,
                    )
                except curses.error:
                    pass
            else:
                inner_w = box_w - 2
                for row_i in range(list_rows):
                    item_i = scroll_top + row_i
                    if item_i >= len(filtered):
                        break
                    code, name, fg, bg, comment = filtered[item_i]
                    if fg and bg:
                        color_tag = f":{fg}:{bg}"
                    elif fg:
                        color_tag = f":{fg}"
                    elif bg:
                        color_tag = f"::{bg}"
                    else:
                        color_tag = ""

                    prefix_str = f" {code:>{code_w}}  {name}{color_tag}"
                    comment_str = f"  # {comment}" if comment else ""
                    full_row = (prefix_str + comment_str).ljust(inner_w)

                    pair_id = self.resolve_curses_pair(fg, bg, name)
                    attr = curses.color_pair(pair_id) | curses.A_BOLD
                    if item_i == sel_idx:
                        attr |= curses.A_REVERSE
                    try:
                        win.addnstr(3 + row_i, 1, full_row, inner_w, attr)
                        if comment_str and len(prefix_str) < inner_w and item_i != sel_idx:
                            win.addnstr(
                                3 + row_i,
                                1 + len(prefix_str),
                                comment_str,
                                inner_w - len(prefix_str),
                                curses.color_pair(4) | curses.A_DIM,
                            )
                    except curses.error:
                        pass

            hint = " Recent first; ↑/↓/PgUp/PgDn:Scroll  Enter:Select  ^U:Clear  Esc:Cancel "
            try:
                win.addnstr(box_h - 1, 2, hint, box_w - 4, curses.color_pair(4) | curses.A_DIM)
            except curses.error:
                pass
            win.refresh()

            ch = read_key_safe(win)
            if ch is None:
                continue
            if ch in ("\n", "\r", curses.KEY_ENTER):
                if filtered:
                    result = (filtered[sel_idx][1], filtered[sel_idx][2], filtered[sel_idx][3])
                    break
            elif ch == "\x1b":
                result = None
                break
            elif ch == curses.KEY_UP:
                if sel_idx > 0:
                    sel_idx -= 1
            elif ch == curses.KEY_DOWN:
                if sel_idx < len(filtered) - 1:
                    sel_idx += 1
            elif ch == curses.KEY_PPAGE:
                sel_idx = max(0, sel_idx - list_rows)
            elif ch == curses.KEY_NPAGE:
                sel_idx = min(max(0, len(filtered) - 1), sel_idx + list_rows)
            elif ch == curses.KEY_HOME:
                sel_idx = 0
            elif ch == curses.KEY_END:
                sel_idx = max(0, len(filtered) - 1)
            elif ch == "\x15":  # Ctrl+U
                query = ""
                sel_idx = 0
                scroll_top = 0
            elif ch in (curses.KEY_BACKSPACE, "\b", "\x7f"):
                if query:
                    query = query[:-1]
                    sel_idx = 0
                    scroll_top = 0
            elif isinstance(ch, str) and ch.isprintable():
                query += ch
                sel_idx = 0
                scroll_top = 0

        del win
        stdscr.touchwin()
        return result

    def confirm_quit(self, stdscr):
        if not self.dirty:
            self._save_cursor_position()
            return True
        height, width = stdscr.getmaxyx()
        msg = " Unsaved changes! [s]ave & quit, [d]iscard & quit, [c]ancel: "
        stdscr.move(height - 1, 0)
        stdscr.clrtoeol()
        try:
            stdscr.addnstr(height - 1, 0, msg, width - 1, curses.color_pair(3) | curses.A_BOLD)
        except curses.error:
            pass
        stdscr.refresh()

        while True:
            ch = read_key_safe(stdscr)
            if isinstance(ch, str):
                c = ch.lower()
                if c == "s":
                    self.save()
                    return True
                if c == "d":
                    return True
                if c in ("c", "\x1b"):
                    self.status_msg = "Quit cancelled."
                    return False

    def draw(self, stdscr):
        stdscr.erase()
        height, width = stdscr.getmaxyx()
        self.last_term_width = width
        if height < 8 or width < 30:
            try:
                stdscr.addnstr(0, 0, "Terminal too small.", width - 1, curses.color_pair(4))
            except curses.error:
                pass
            stdscr.refresh()
            return

        # --- Header bar (row 0) ---
        mod_flag = " [MODIFIED]" if self.dirty else ""
        total_v = len(self.view_indices)
        pos_str = f"{self.cursor + 1}/{total_v}" if total_v else "0/0"
        h_note = f" | H+{self.h_scroll}" if (self.wrap_mode == "NONE" and self.h_scroll > 0) else ""
        mode_tag = " [HIGHLIGHT MODE]" if self.highlight_preview else ""

        audio_tag = ""
        if self.audio.is_running():
            st = "PAUSE" if self.audio.paused else "PLAY"
            spd = (
                f" {format_speed_label(self.audio.speed)}"
                if abs(self.audio.speed - 1.0) > 0.01
                else ""
            )
            audio_tag = f" | {st} {format_hms(self.audio.pos_sec)}{spd}"
        elif abs(self.audio.speed - 1.0) > 0.01:
            audio_tag = f" | Spd:{format_speed_label(self.audio.speed)}"

        header = f" {os.path.basename(self.filepath)} | Line {pos_str}{h_note}{audio_tag}{mod_flag}{mode_tag} "
        right_hint = f"[{width}w] F1/?:Help "
        if width >= 55:
            avail_left = max(1, (width - 1) - len(right_hint))
            header_line = header[:avail_left].ljust(avail_left) + right_hint
        else:
            header_line = header.ljust(width - 1)
        try:
            stdscr.addnstr(0, 0, header_line, width - 1, curses.color_pair(2) | curses.A_BOLD)
        except curses.error:
            pass

        # --- Quick-entry legend for last 10 speakers (keys 9-1, 0) ---
        if self.session_recent_speakers:
            recent_items = [
                f"{RECENT_KEYS[idx]}:{item['name']}"
                for idx, item in enumerate(self.session_recent_speakers[:10])
            ]
            legend_str = " Recent(9-1,0): " + "  ".join(recent_items)
        else:
            legend_str = (
                f" Recent(9-1,0): [empty]  "
                f"Press Space or 'p' to pick from {len(self.speakers)} speakers  (i:New ID)"
            )

        max_legend_rows = 3 if height >= 18 else 2
        legend_lines = textwrap.wrap(
            legend_str, width=max(20, width - 1), subsequent_indent=" "
        )[:max_legend_rows]
        for r_idx, l_text in enumerate(legend_lines, start=1):
            try:
                stdscr.addnstr(r_idx, 0, l_text, width - 1, curses.color_pair(4) | curses.A_DIM)
            except curses.error:
                pass

        top_rows = 1 + len(legend_lines)
        try:
            stdscr.addnstr(top_rows, 0, "─" * (width - 1), width - 1, curses.color_pair(4) | curses.A_DIM)
        except curses.error:
            pass
        list_start_row = top_rows + 1
        # Two compact help rows plus one status row.
        footer_rows = 3
        list_height = max(1, height - list_start_row - footer_rows)

        # --- Highlight & spellcheck attributes ---
        hl_pair = self.resolve_curses_pair("000000", "FFFF00", "HL")
        hl_attr = curses.color_pair(hl_pair) | curses.A_BOLD
        link_pair = self.resolve_curses_pair("00FFFF", "000000", "LINK")
        link_attr = curses.color_pair(link_pair) | curses.A_UNDERLINE | curses.A_BOLD
        spell_pair = self.resolve_curses_pair("FFFFFF", "CC0000", "ERR")
        spell_attr = curses.color_pair(spell_pair) | curses.A_BOLD
        # Playback line uses a distinct full-line treatment, independent of
        # the editing cursor and speaker colors.
        play_pair = self.resolve_curses_pair("FFFF00", "000000", "PLAY")
        play_attr = curses.color_pair(play_pair) | curses.A_BOLD
        playing_view = None
        if self.audio.is_running():
            playing_view = self._view_for_playback_time(self.audio.pos_sec)

        preview_bounds = None
        preview_cur = None
        if self.highlight_preview:
            anchor, preview_cur = self.highlight_preview
            preview_bounds = sorted([anchor, preview_cur])

        # --- Transcript lines ---
        self.ensure_cursor_visible(list_height, width)

        cur_row = list_start_row
        v_idx = self.top_view_idx
        while cur_row < list_start_row + list_height and v_idx < total_v:
            (
                rows,
                full_text,
                before,
                speaker,
                speaker_tag,
                fg_color,
                bg_color,
                text_start_col,
                hl_spans,
                link_spans,
            ) = self.wrap_view_line(v_idx, width)
            is_selected = v_idx == self.cursor
            base_attr = curses.A_BOLD if is_selected else curses.A_NORMAL
            rest_attr = (
                (curses.color_pair(3) | curses.A_BOLD)
                if (is_selected and not preview_bounds)
                else curses.color_pair(4)
            )

            if speaker is not None:
                ts_end = len(before)
                sp_end = ts_end + len(speaker_tag)
                sp_pair = self.resolve_curses_pair(fg_color, bg_color, speaker)
                sp_attr = curses.color_pair(sp_pair) | curses.A_BOLD
                if is_selected and not preview_bounds:
                    sp_attr |= curses.A_REVERSE
                spans = [
                    (0, ts_end, curses.color_pair(1) | base_attr),
                    (ts_end, sp_end, sp_attr),
                    (sp_end, len(full_text), rest_attr),
                ]
            elif before:
                ts_end = len(before)
                spans = [
                    (0, ts_end, curses.color_pair(1) | base_attr),
                    (ts_end, len(full_text), rest_attr),
                ]
            else:
                spans = [(0, len(full_text), rest_attr)]

            # Apply spellcheck first, then links so hyperlink styling always wins
            # when a linked word is also flagged as misspelled.
            for hs, he in hl_spans:
                spans = apply_span_overlay(spans, hs, he, hl_attr)

            if self.spell_enabled and self.spell_checker.available and not preview_bounds:
                dialogue_part = full_text[text_start_col:]
                for ws, we, _ in self.spell_checker.get_misspelled_spans(dialogue_part):
                    spans = apply_span_overlay(
                        spans, text_start_col + ws, text_start_col + we, spell_attr
                    )

            for ls, le in link_spans:
                spans = apply_span_overlay(spans, ls, le, link_attr)

            # Playback highlighting uses yellow-on-black for the timestamp and
            # dialogue, while preserving the speaker ID's assigned HTML colors.
            if playing_view == v_idx:
                if speaker is not None:
                    # Keep the speaker label (between ts_end and sp_end) untouched.
                    spans = apply_span_overlay(spans, 0, ts_end, play_attr)
                    spans = apply_span_overlay(spans, sp_end, len(full_text), play_attr)
                else:
                    spans = apply_span_overlay(spans, 0, len(full_text), play_attr)

            cur_marker_col = None
            if preview_bounds:
                p_start, p_end = preview_bounds
                if p_start[0] <= v_idx <= p_end[0]:
                    s_c = p_start[1] if v_idx == p_start[0] else 0
                    e_c = p_end[1] if v_idx == p_end[0] else (len(full_text) - text_start_col)
                    ov_s = min(len(full_text), text_start_col + s_c)
                    ov_e = min(len(full_text), text_start_col + e_c)
                    if ov_s < ov_e:
                        spans = apply_span_overlay(spans, ov_s, ov_e, hl_attr)
                if preview_cur and preview_cur[0] == v_idx:
                    cur_marker_col = min(len(full_text), text_start_col + preview_cur[1])
                    if cur_marker_col < len(full_text):
                        spans = apply_span_overlay(
                            spans, cur_marker_col, cur_marker_col + 1, hl_attr | curses.A_REVERSE
                        )

            for w_i, (indent_cols, s_idx, e_idx) in enumerate(rows):
                if cur_row >= list_start_row + list_height:
                    break

                marker = "> " if (is_selected and w_i == 0) else "  "
                try:
                    stdscr.addnstr(
                        cur_row,
                        0,
                        marker,
                        2,
                        (play_attr if playing_view == v_idx else
                         (curses.color_pair(3) | curses.A_BOLD))
                        if is_selected
                        else (play_attr if playing_view == v_idx else curses.color_pair(4)),
                    )
                except curses.error:
                    pass

                col = 2 + indent_cols
                for seg_s, seg_e, seg_attr in spans:
                    ov_s = max(s_idx, seg_s)
                    ov_e = min(e_idx, seg_e)
                    if ov_s < ov_e and col < width - 1:
                        piece = full_text[ov_s:ov_e]
                        try:
                            stdscr.addnstr(cur_row, col, piece, width - 1 - col, seg_attr)
                        except curses.error:
                            pass
                        col += len(piece)

                if (
                    cur_marker_col is not None
                    and cur_marker_col == len(full_text)
                    and w_i == len(rows) - 1
                    and col < width - 1
                ):
                    try:
                        stdscr.addnstr(cur_row, col, " ", 1, hl_attr | curses.A_REVERSE)
                    except curses.error:
                        pass

                cur_row += 1
            v_idx += 1

        # --- Two-row footer help plus status ---
        if preview_bounds:
            help_row_1 = (
                " HIGHLIGHT: ←/→/↑/↓:Drag  w/b:Word  Home/End:Line  Space:Set Start"
            )
            help_row_2 = " c:Clear HL  Enter:Accept  Esc:Cancel"
        else:
            all_state = "ON" if self.apply_all else "OFF"
            adv_state = "ON" if self.auto_advance else "OFF"
            sp_state = "ON" if self.spell_enabled else "OFF"
            fol_state = "ON" if self.follow_audio else "OFF"
            spd_lbl = format_speed_label(self.audio.speed)
            wrap_note = f" w:Wrap[{self.wrap_mode}]"
            if self.html_bgcolor:
                wrap_note += f" b:BG[{format_html_color_attr(self.html_bgcolor) if self.use_html_bg else 'Black'}]"
            help_row_1 = (
                f" ↑↓:Move  Enter:Play  P/F2:Pause  f:Follow[{fol_state}]  "
                f"F4/x:Speed[{spd_lbl}]  ,/.:Seek  {wrap_note}  h:HL  /:Find  n:Next"
            )
            copy_label = f" Y:Apply[{self.copied_speaker[0]}]" if self.copied_speaker else " Y:Apply[--]"
            help_row_2 = (
                f" Tab:Edit  o/O:Ins  d:Del  Space/p:Pick  1-0:Recent  #:Code  y:Copy{copy_label}  "
                f"r:Repeat  i:New  v:Spell[{sp_state}]  m:Fix  +:Dict  ]/[:Err  g:All[{all_state}]  "
                f"a:Adv[{adv_state}]  u:Undo  s:Save  F1:?  q:Quit"
            )
        try:
            stdscr.addnstr(height - 3, 0, help_row_1.ljust(width - 1), width - 1, curses.color_pair(2))
            stdscr.addnstr(height - 2, 0, help_row_2.ljust(width - 1), width - 1, curses.color_pair(2))
            stdscr.addnstr(height - 1, 0, f" {self.status_msg}".ljust(width - 1), width - 1, curses.color_pair(4))
        except curses.error:
            pass

        stdscr.refresh()

    def startup_splash(self, stdscr):
        """Show a full-color DOS/BBS startup screen with the supplied Unicode shaded artwork."""
        # These are Unicode equivalents of the IBM PC CP437 box, shade, and
        # block characters.  They render as single character cells in modern
        # UTF-8 Linux terminals; curses supplies the classic 16-color look.
        hacker = r"""⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⢀⣀⣤⣄⣀⡀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀
⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⢀⣠⠶⠛⠉⠀⠀⠀⠀⠉⠙⠶⠦⣀⡀⠀⠀⠀⣀⣠⠴⠶⠞⠛⠛⠶⠤⡄⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀
⠀⠀⠀⠀⠀⠀⠀⠀⠀⡴⠛⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠈⠙⠲⣞⠋⠁⠀⠀⠀⠀⠀⠀⠀⠀⠈⢳⡄⠀⠀⠀⠀⠀⠀⠀⠀
⠀⠀⠀⠀⠀⠀⠀⣀⠞⠁⠀⠀⠀⠀⠀⣀⣠⡤⠤⠤⠤⣤⣄⡀⠀⠀⠹⣆⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⢳⠀⠀⠀⠀⠀⠀⠀⠀
⠀⠀⠀⠀⠀⠀⣴⠃⠀⠀⠀⠀⢠⠶⠛⠉⠁⠀⠀⠀⠀⠀⠈⠙⠓⠦⢤⣿⠤⠖⠒⠒⠒⠒⠒⠚⠒⠓⠲⠾⢧⡀⠀⠀⠀⠀⠀⠀
⠀⠀⠀⠀⠀⣰⠃⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⣀⣀⣤⡤⠤⠤⠤⠤⣭⣳⣤⡀⠀⠀⠀⢀⣀⣀⣠⣤⣤⣤⣬⣙⣳⣦⣄⠀⠀
⠀⠀⢀⣀⣿⣷⣦⣤⣄⣀⡀⠀⣀⣀⣤⣤⣤⣶⣯⣭⣥⣶⣶⣯⣭⣽⣶⣶⣬⣭⣙⣴⢖⣫⣭⣿⣿⣶⣶⣶⣶⣶⣾⣿⣿⣿⣷⣤
⠀⠀⠀⣤⠛⢹⡇⠈⠉⠙⠻⠿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⡿⣿⡿⣿⣿⣿⣿
⠀⢀⡞⠁⠀⠸⠇⠀⠀⠀⠀⠀⠘⣿⣿⣿⣿⣿⣿⣽⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⡣⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⡿⣿⣿⣿
⢀⡾⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⢻⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⡁⢹⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿
⡞⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠹⢿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⡿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿
⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠉⠻⠿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⡿⠿
⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠈⠉⠉⣉⣩⡭⠿⠛⠉⠁⠀⠀⠀⠀⠀⠙⠛⢿⡒⠛⠛⠛⠋⠻⡭⡉⠁⠀⠀⠀
⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⣀⣀⣀⠀⠀⠀⠀⠀⠉⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠁⠀⠀⠀⠀⠀⠀⠹⣦⠀⠀⠀
⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⢠⡾⠛⠉⠉⠉⠳⣦⣄⡀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠘⡄⠀⠀
⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⣿⠀⠀⢀⣀⠀⠀⠀⠉⠙⠳⠦⣤⣀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⢀⣠⣇⡀⠀
⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⢷⡄⠀⠈⠉⠛⠢⢤⣤⣀⠀⠀⠈⠉⠉⠑⠒⠒⠒⠢⠤⢤⣤⣤⣤⣤⣄⣠⣤⣤⡤⠔⠚⠋⠁⢀⡇⠀
⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠛⢦⣄⡀⠀⠀⠀⠈⠉⠙⠓⠒⠦⠦⣤⣤⣄⣀⣀⣀⣀⣀⣀⠀⠀⠈⠁⠀⢀⣀⣀⣠⣤⠖⠉⠀⠀
⠛⣻⣶⣦⣤⣄⣀⡀⠀⠀⠀⠀⠀⠀⠀⠀⠈⠛⠲⢤⣤⣀⣀⠀⠀⠀⠀⠀⠀⠁⠀⠈⠀⠉⠀⠉⠉⠉⠉⠉⣉⣉⣤⣥⣷⠾⠓⢲⣚⡟
⠈⣞⣷⣴⣌⣽⣫⣿⠷⣤⣄⣀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠉⠙⠛⠛⠛⠛⠛⠷⠶⠶⠶⠶⢶⢦⣤⣤⣴⢿⣯⡉⠉⣁⣞⠗⢂⠹⡝⠅
⠀⣻⣿⣷⢪⣿⣋⠀⠀⢀⡈⣽⡛⣿⡄⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⣼⡟⣛⣍⣿⢷⡆⣈⣻⣮⠀⣻⣧⢿⣷⣶⠾
⠿⣿⣿⠾⠿⣿⡿⣵⣿⡏⣿⠹⣿⣞⢷⣄⣀⡀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⣀⣀⣴⠟⡾⣿⣹⣿⣿⢷⡽⣏⠛⠓⠒⠛⠛⠛⠛⠛
⡼⢭⠥⣴⠬⣿⠿⢯⡿⢥⡿⢧⡿⢿⡿⢯⠭⢭⡿⢿⡿⢿⡿⢶⡶⢶⡾⢾⡿⢿⡭⢿⣿⠼⣧⠍⣭⠭⣥⠬⣷⢻⣆⣀⣦⣀⣴⣀⣀⠀
⢱⡿⠶⠿⠶⠾⠶⠾⠶⠾⠷⠾⠶⠾⠷⠾⠶⠾⠷⠾⠷⠾⠷⠾⠷⠾⠟⠛⠻⠞⠛⠛⠛⠛⠛⠛⠛⠋⠉⠉⠉⠉⠉⠉⠉⠉⠉⠉⢹⡀
⢸⡇⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀  100% AI SLOP⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⢸⡇""".splitlines()
        terminal = [
            "       ╔══════════════════════════════╗",
            "       ║ root@2600:~# ./speaker.py    ║",
            "       ║                              ║",
            "       ║  [ ACCESS GRANTED ]          ║",
            "       ║  _   _   _   _   _   _   _   ║",
            "       ║ | |_| |_| |_| |_| |_| |_| |  ║",
            "       ║ |  2600 / OFF THE HOOK     | ║",
            "       ║ |__________________________| ║",
            "       ║  LISTEN. TRANSCRIBE. REPEAT. ║",
            "       ╚══════════════════════════════╝",
        ]
        height, width = stdscr.getmaxyx()
        stdscr.erase()
        stdscr.bkgd(" ", curses.color_pair(4))

        def put(y, x, value, attr, max_len=None):
            if 0 <= y < height and 0 <= x < width:
                room = max(0, width - x - 1)
                if max_len is not None:
                    room = min(room, max_len)
                if room:
                    try:
                        stdscr.addnstr(y, max(0, x), value, room, attr)
                    except curses.error:
                        pass

        # Traditional ANSI-art framing: double-line CP437-style borders.
        if height >= 18 and width >= 60:
            border = "═" * max(0, width - 6)
            put(1, 2, "╔" + border + "╗", curses.color_pair(1) | curses.A_BOLD)
            put(height - 2, 2, "╚" + border + "╝", curses.color_pair(1) | curses.A_BOLD)
            for y in range(2, height - 2):
                put(y, 2, "║", curses.color_pair(1) | curses.A_BOLD)
                put(y, width - 3, "║", curses.color_pair(1) | curses.A_BOLD)

        title = f"2600 - OFF THE HOOK TRANSCRIPT EDITOR - {VERSION}"
        subtitle = "[ THE TELEPHONE KEEPS RINGING ]"
        put(3, max(3, (width - len(title)) // 2), title,
            curses.color_pair(3) | curses.A_BOLD)
        put(4, max(3, (width - len(subtitle)) // 2), subtitle,
            curses.color_pair(10) | curses.A_BOLD)

        # At normal 80x25 DOS dimensions, stack the art and terminal panel.
        # Wider terminals get a side-by-side composition with more breathing room.
        if width >= 150:
            art_x = 4
            panel_x = width - 47
            art_y = max(6, (height - len(hacker)) // 2)
            panel_y = max(6, (height - len(terminal)) // 2)
        elif width >= 80:
            # On narrower terminals show the supplied art centered; the right
            # edge may be clipped, but no characters are reflowed or altered.
            art_x = 3
            panel_x = max(3, width - 41)
            art_y = max(6, (height - len(hacker)) // 2)
            panel_y = 6
        else:
            art_x = 1
            panel_x = 1
            art_y = 6
            panel_y = min(height - len(terminal) - 5, art_y + len(hacker) + 1)

        #colors = (10, 10, 11, 11, 3, 3, 12, 12, 12, 12, 11, 11, 10, 10, 3, 3, 12, 12)
        colors = (10, 10, 10, 10, 11, 11, 11, 11, 11, 10, 10, 10, 10, 10, 10, 10, 10, 10)
        for i, line in enumerate(hacker):
            # Blue/cyan/green bands complement the original shaded artwork.
            color = colors[min(len(colors) - 1, i * len(colors) // max(1, len(hacker)))]
            put(art_y + i, art_x, line, curses.color_pair(color) | curses.A_BOLD)

        for i, line in enumerate(terminal):
            color = 10 if i in (0, 9) else (3 if i == 1 else 11)
            put(panel_y + i, panel_x, line,
                curses.color_pair(color) | (curses.A_BOLD if i in (0, 1, 3, 9) else 0))

        tagline = "TRANSCRIPTS  /  SPEAKERS  /  AUDIO  /  ANNOTATION"
        put(min(height - 5, max(panel_y + len(terminal), art_y + len(hacker)) + 1),
            max(3, (width - len(tagline)) // 2), tagline,
            curses.color_pair(10) | curses.A_BOLD)
        prompt = "PRESS ANY KEY OR WAIT TO ENTER THE SYSTEM"
        put(height - 4, max(3, (width - len(prompt)) // 2), prompt,
            curses.color_pair(3) | curses.A_BOLD)
        stdscr.refresh()
        stdscr.timeout(1800)
        try:
            read_key_safe(stdscr)
        except curses.error:
            pass
        finally:
            stdscr.timeout(-1)
        stdscr.erase()
        stdscr.refresh()

    def run(self, stdscr):
        curses.use_default_colors()
        self.max_colors = getattr(curses, "COLORS", 8)
        self.max_pairs = getattr(curses, "COLOR_PAIRS", 64)
        self.can_init_color = False
        if self.max_colors >= 256:
            try:
                self.can_init_color = bool(curses.can_change_color())
            except curses.error:
                self.can_init_color = False

        self._setup_theme(stdscr)

        if self.can_init_color:
            self.status_msg += " | Color:256-RGB"
        elif self.max_colors >= 256:
            self.status_msg += " | Color:256-cube"

        try:
            curses.curs_set(0)
        except curses.error:
            pass
        stdscr.keypad(True)

        if getattr(self, "show_startup_splash", True):
            self.startup_splash(stdscr)

        if self.auto_play:
            self.play_current_line()

        need_redraw = True
        while True:
            if need_redraw:
                self.draw(stdscr)
                need_redraw = False

            stdscr.timeout(250 if self.audio.is_running() else -1)
            try:
                ch = read_key_safe(stdscr)
                need_redraw = True
            except curses.error:
                if self._poll_audio():
                    need_redraw = True
                continue

            stdscr.timeout(-1)
            if ch is None:
                continue

            height, _ = stdscr.getmaxyx()
            page_step = max(5, height - 8)

            if ch == curses.KEY_RESIZE:
                continue
            elif ch in (curses.KEY_UP, "k"):
                if self.cursor > 0:
                    self.cursor -= 1
            elif ch in (curses.KEY_DOWN, "j"):
                if self.cursor < len(self.view_indices) - 1:
                    self.cursor += 1
            elif ch == curses.KEY_LEFT:
                if self.wrap_mode == "NONE":
                    self.h_scroll = max(0, self.h_scroll - 8)
            elif ch == curses.KEY_RIGHT:
                if self.wrap_mode == "NONE":
                    self.h_scroll += 8
            elif ch == curses.KEY_PPAGE:
                self.cursor = max(0, self.cursor - page_step)
            elif ch == curses.KEY_NPAGE:
                self.cursor = min(max(0, len(self.view_indices) - 1), self.cursor + page_step)
            elif ch == curses.KEY_HOME:
                if self.wrap_mode == "NONE" and self.h_scroll > 0:
                    self.h_scroll = 0
                else:
                    self.cursor = 0
            elif ch == curses.KEY_END:
                self.cursor = max(0, len(self.view_indices) - 1)
            elif ch in ("\n", "\r", curses.KEY_ENTER):
                self.play_current_line()
            elif ch in ("P", curses.KEY_F2):
                self.toggle_audio_pause()
            elif ch in ("f", curses.KEY_F3):
                self.follow_audio = not self.follow_audio
                if self.follow_audio:
                    self.last_followed_view = None
                self.status_msg = f"Follow audio {'ON' if self.follow_audio else 'OFF'}."
            elif ch in (",", "<"):
                self.seek_audio_relative(-5.0)
            elif ch in (".", ">"):
                self.seek_audio_relative(5.0)
            elif ch in ("x", "X", curses.KEY_F4):
                self.pick_speed_popup(stdscr)
            elif ch == curses.KEY_F5:
                self.audio.stop()
                self.last_drawn_audio_sec = -1
                self.status_msg = "Audio stopped."
            elif ch == "w":
                next_i = (WRAP_MODES.index(self.wrap_mode) + 1) % len(WRAP_MODES)
                self.wrap_mode = WRAP_MODES[next_i]
                if self.wrap_mode != "NONE":
                    self.h_scroll = 0
                self.status_msg = f"Wrap mode: {self.wrap_mode}."
            elif ch == "b":
                if not self.html_bgcolor:
                    self.status_msg = "No bgcolor found in HTML file."
                else:
                    self.use_html_bg = not self.use_html_bg
                    self._setup_theme(stdscr)
                    lbl = format_html_color_attr(self.html_bgcolor)
                    mode_lbl = f"HTML ({lbl})" if self.use_html_bg else "Black/default"
                    self.status_msg = f"Background mode: {mode_lbl}."
            elif ch == "h":
                self.highlight_mode(stdscr)
            elif ch in ("v", curses.KEY_F7):
                if not self.spell_checker.available:
                    self.status_msg = (
                        "No spell dictionary found (install 'aspell', 'hunspell', or 'wamerican')."
                    )
                else:
                    self.spell_enabled = not self.spell_enabled
                    self.status_msg = (
                        f"Spell check {'ON' if self.spell_enabled else 'OFF'} "
                        f"({self.spell_checker.backend_name})."
                    )
            elif ch in ("+", "="):
                self.add_word_to_dictionary_ui(stdscr)
            elif ch == "]":
                self.jump_to_spell_error(direction=1)
            elif ch == "[":
                self.jump_to_spell_error(direction=-1)
            elif ch in (curses.KEY_F1, "?", "H"):
                self.show_help_popup(stdscr)
            elif ch == "\t":
                self.edit_transcript_text(stdscr)
            elif ch in ("o", curses.KEY_IC):
                self.insert_new_line(stdscr, above=False)
            elif ch == "O":
                self.insert_new_line(stdscr, above=True)
            elif ch in ("d", curses.KEY_DC):
                self.delete_current_line()
            elif ch == "y":
                self.copy_current_speaker()
            elif ch == "Y":
                self.apply_copied_speaker()
            elif isinstance(ch, str) and ch in RECENT_KEYS:
                slot_idx = RECENT_KEYS.index(ch)
                if slot_idx < len(self.session_recent_speakers):
                    slot_item = self.session_recent_speakers[slot_idx]
                    sp_name = slot_item["name"]
                    sp_fg, sp_bg = self.colors_for_speaker(sp_name)
                    self.record_recent(sp_name, sp_fg, sp_bg)
                    self.assign_speaker(sp_name, new_fg=sp_fg, new_bg=sp_bg, from_quick_slot=True)
                else:
                    self.status_msg = (
                        f"Slot '{ch}' is empty. Press Space/p to pick a speaker (or 'i' for new ID)."
                    )
            elif ch in (" ", "p"):
                picked = self.pick_speaker_popup(stdscr)
                if picked is not None:
                    sp_name, sp_fg, sp_bg = picked
                    self.assign_speaker(sp_name, new_fg=sp_fg, new_bg=sp_bg, from_quick_slot=False)
                else:
                    self.status_msg = "Speaker selection cancelled."
            elif ch == "#":
                code_str = self.prompt_input(stdscr, "Speaker code (e.g. 000, 042, 999): ")
                if code_str is None:
                    self.status_msg = "Speaker code cancelled."
                else:
                    found = self.lookup_by_code(code_str)
                    if found:
                        sp_name, sp_fg, sp_bg = found
                        self.assign_speaker(
                            sp_name, new_fg=sp_fg, new_bg=sp_bg, from_quick_slot=False
                        )
                    else:
                        self.status_msg = f"No speaker code '{code_str.strip()}' in config."
            elif ch == "i":
                custom = self.prompt_input(
                    stdscr,
                    "New speaker ID (Must be 10 characters long, Esc=Cancel): ",
                )
                if custom is None:
                    self.status_msg = "Custom input cancelled."
                else:
                    cleaned = format_speaker_id_10(custom)
                    if not cleaned:
                        self.status_msg = "Cancelled / empty speaker ID."
                    else:
                        existing_fg, existing_bg = self.current_line_html_colors()
                        default_fg = existing_fg or "000000"
                        default_fg_lbl = format_html_color_attr(default_fg)
                        fg_prompt = (
                            f"Text color [default {default_fg_lbl}] (Enter=use, 'none'=off, Esc=Cancel): "
                        )
                        norm_fg = default_fg
                        cancelled = False
                        while True:
                            fg_raw = self.prompt_input(stdscr, fg_prompt)
                            if fg_raw is None:
                                cancelled = True
                                break
                            stripped = fg_raw.strip()
                            if not stripped:
                                norm_fg = default_fg
                                break
                            if stripped.lower() == "none":
                                norm_fg = ""
                                break
                            norm_fg = normalize_color(stripped)
                            if norm_fg:
                                break
                            fg_prompt = (
                                f"Invalid! Hex e.g. FF0000 [default {default_fg_lbl}] (Esc=Cancel): "
                            )

                        if cancelled:
                            self.status_msg = "Custom input cancelled."
                        else:
                            default_bg_lbl = (
                                format_html_color_attr(existing_bg) if existing_bg else "none"
                            )
                            bg_prompt = (
                                f"BG color [default {default_bg_lbl}] "
                                f"(e.g. 333333, Enter=use, 'none'=off, Esc=Cancel): "
                            )
                            norm_bg = existing_bg
                            while True:
                                bg_raw = self.prompt_input(stdscr, bg_prompt)
                                if bg_raw is None:
                                    cancelled = True
                                    break
                                stripped = bg_raw.strip()
                                if not stripped:
                                    norm_bg = existing_bg
                                    break
                                if stripped.lower() == "none":
                                    norm_bg = ""
                                    break
                                norm_bg = normalize_color(stripped)
                                if norm_bg:
                                    break
                                bg_prompt = (
                                    f"Invalid! Hex e.g. 333333 [default {default_bg_lbl}] (Esc=Cancel): "
                                )

                            if cancelled:
                                self.status_msg = "Custom input cancelled."
                            else:
                                comment = self.prompt_input(
                                    stdscr,
                                    "Comment (optional, Enter=none, Esc=Cancel): ",
                                )
                                if comment is None:
                                    self.status_msg = "Custom input cancelled."
                                else:
                                    self.assign_speaker(
                                        cleaned,
                                        new_fg=norm_fg,
                                        new_bg=norm_bg,
                                        from_quick_slot=False,
                                    )
                                    try:
                                        added_code = append_speaker_to_config(
                                            self.config_path, cleaned, norm_fg, norm_bg, comment
                                        )
                                        self.speakers = load_config(self.config_path)
                                        cfg_name = os.path.basename(self.config_path)
                                        if added_code is not None:
                                            if norm_fg and norm_bg:
                                                c_suffix = f":{norm_fg}:{norm_bg}"
                                            elif norm_fg:
                                                c_suffix = f":{norm_fg}"
                                            elif norm_bg:
                                                c_suffix = f"::{norm_bg}"
                                            else:
                                                c_suffix = ""
                                            self.status_msg += (
                                                f" | Added {added_code}:{cleaned}{c_suffix} to {cfg_name}"
                                            )
                                        else:
                                            self.status_msg += f" | '{cleaned}' already in {cfg_name}"
                                    except OSError as e:
                                        self.status_msg += f" | Config save failed: {e}"
            elif ch == "r":
                if self.last_assigned:
                    sp_name, sp_fg, sp_bg = self.last_assigned
                    self.assign_speaker(sp_name, new_fg=sp_fg, new_bg=sp_bg, from_quick_slot=True)
                else:
                    self.status_msg = "No speaker assigned yet to repeat."
            elif ch in ("m", "M"):
                self.spelling_suggestions_ui(stdscr)
            elif ch == "g":
                self.apply_all = not self.apply_all
                mode = "ALL matching IDs in file" if self.apply_all else "current line ONLY"
                self.status_msg = f"Update scope: {mode}."
            elif ch == "a":
                self.auto_advance = not self.auto_advance
                self.status_msg = f"Auto-advance {'ON' if self.auto_advance else 'OFF'}."
            elif ch == "u":
                self.undo()
            elif ch == "s":
                self.save()
            elif ch == "c":
                self.speakers = load_config(self.config_path)
                color_updates = self.sync_speaker_colors_from_config()
                self.status_msg = (
                    f"Reloaded {len(self.speakers)} speakers; updated colors on "
                    f"{color_updates} line(s) from {self.config_path}"
                )
            elif ch == "/":
                q = self.prompt_input(stdscr, "Search: ")
                if q:
                    self.last_search = q
                    self.search(q, start_offset=1)
            elif ch == "n":
                if self.last_search:
                    self.search(self.last_search, start_offset=1)
                else:
                    self.status_msg = "No previous search. Press '/' to search."
            elif ch == "q":
                if self.confirm_quit(stdscr):
                    break


def main():
    parser = argparse.ArgumentParser(
        description="Interactively edit WhisperAI speaker IDs and text in HTML transcript files."
    )
    parser.add_argument("html_file", help="Path to the WhisperAI HTML transcript file")
    parser.add_argument(
        "-c",
        "--config",
        help="Path to speaker config file (default: ./my_speakers.conf, ./speakers.conf, or ~/.config/speaker_editor.conf)",
    )
    parser.add_argument(
        "--dict",
        default=None,
        help="Path to custom dictionary file (default: ~/.config/speaker_editor_dict.txt)",
    )
    parser.add_argument(
        "--mp3-dir",
        default=DEFAULT_MP3_DIR,
        help=f"Directory containing local MP3 files (default: {DEFAULT_MP3_DIR})",
    )
    parser.add_argument(
        "--audio",
        default=None,
        help="Explicit path to local MP3/audio file (overrides --mp3-dir lookup)",
    )
    parser.add_argument(
        "--player",
        choices=["auto", "mpv", "vlc"],
        default=DEFAULT_PLAYER,
        help=f"Audio player backend (default: {DEFAULT_PLAYER})",
    )
    parser.add_argument(
        "--play",
        action="store_true",
        help="Start audio playback automatically on launch",
    )
    parser.add_argument(
        "--no-spell",
        action="store_true",
        help="Start with spell checking turned off",
    )
    parser.add_argument(
        "--no-splash",
        action="store_true",
        help="Skip the retro ANSI-art startup splash screen",
    )
    parser.add_argument(
        "--no-backup",
        action="store_true",
        help="Do not create a .bak backup file on first save",
    )
    parser.add_argument(
        "-W",
        "--widen",
        action="store_true",
        help="Automatically widen terminal without prompting",
    )
    parser.add_argument(
        "--no-widen",
        action="store_true",
        help="Do not prompt to widen the terminal on startup",
    )
    parser.add_argument(
        "--width",
        type=int,
        default=205,
        help="Target terminal column width when widening (default: 205)",
    )
    bg_group = parser.add_mutually_exclusive_group()
    bg_group.add_argument(
        "--html-bg",
        action="store_true",
        help="Use the HTML file's bgcolor without prompting",
    )
    bg_group.add_argument(
        "--black-bg",
        action="store_true",
        help="Use black/default terminal background without prompting",
    )
    args = parser.parse_args()

    if not os.path.isfile(args.html_file):
        print(f"Error: File not found: {args.html_file}", file=sys.stderr)
        sys.exit(1)

    try:
        config_path = find_or_create_config(args.config)
    except FileNotFoundError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)

    html_bgcolor = detect_html_bgcolor(args.html_file)
    cli_bg_mode = "html" if args.html_bg else ("black" if args.black_bg else None)
    use_html_bg = prompt_html_bgcolor(html_bgcolor, cli_mode=cli_bg_mode)

    resize_note = maybe_widen_terminal(
        target_cols=args.width,
        auto_widen=args.widen,
        no_widen=args.no_widen,
    )

    locale.setlocale(locale.LC_ALL, "")
    os.environ.setdefault("ESCDELAY", "50")

    dict_path = args.dict if args.dict else get_default_dict_path()
    editor = SpeakerEditor(
        filepath=args.html_file,
        config_path=config_path,
        dict_path=dict_path,
        mp3_dir=args.mp3_dir,
        explicit_audio=args.audio,
        preferred_player=args.player,
        make_backup=not args.no_backup,
        resize_note=resize_note,
        html_bgcolor=html_bgcolor,
        use_html_bg=use_html_bg,
        spell_enabled=not args.no_spell,
        auto_play=args.play,
    )
    editor.show_startup_splash = not args.no_splash
    try:
        curses.wrapper(editor.run)
    finally:
        editor.cleanup_audio()


if __name__ == "__main__":
    main()
