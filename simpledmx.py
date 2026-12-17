"""
Simple DMX

(C) 2026 Kati Salin under GNU GPL v2 license. ChatGPT and Claude Code used to assist in and to speed up the coding process.
"""

import json
import math
import random
import signal
import time
import tkinter as tk
import sys
from pathlib import Path
from tkinter import filedialog
import usb.core  # pyusb, installed with udmx-pyusb
from pyudmx import pyudmx # The library used for uDMX communication, install via requirements.txt

from config import *  # all settings: channel names, colours, ...

if getattr(sys, "frozen", False):
    APP_DIR = Path(sys._MEIPASS)
    # Bundled files are unpacked to a temporary folder that is deleted when
    # the program exits, so files the user keeps go next to the .exe instead.
    USER_DIR = Path(sys.executable).resolve().parent
else:
    APP_DIR = Path.cwd() #Path(__file__).resolve().parent
    USER_DIR = APP_DIR

CHANNEL_COUNT = len(CHANNEL_NAMES) # Number of channels comes from configuration - each channel must be labeled with a name
DMX_MAX = 255 # Value per channel is between 0 and 255, 8 bits
PNG_ICON = APP_DIR / "simpledmx_icon.png"

# Profiles: the settings of every channel saved to a JSON file.
PROFILE_DIR = USER_DIR / PROFILE_FOLDER  # quick slots; where the dialogs start
PROFILE_SUFFIX = ".json"
PROFILE_FILETYPES = [("Simple DMX profiles", "*" + PROFILE_SUFFIX),
                     ("All files", "*.*")]
PROFILE_FORMAT = "simpledmx-profile"  # marks a JSON file as one of ours
PROFILE_VERSION = 1
QUICK_SLOTS = "1234567890"  # number keys; slot N is the file quickslotN.json
RECONNECT_DELAY_S = 1.0  # after a failed send, how often to try reopening the uDMX

class Fader(tk.Canvas):
    """A horizontal fader drawn to look like a mixing console slider."""

    MAX_HEIGHT = 46
    MIN_HEIGHT = 28
    CAP_WIDTH = 24
    PAD = 22  # horizontal space left at both ends so the cap fits

    def __init__(self, master, command, width=1200, height=MAX_HEIGHT):
        self.HEIGHT = height
        self.CAP_HEIGHT = height - 10
        super().__init__(
            master, width=width, height=height, bg=PANEL,
            highlightthickness=0, cursor="hand2",
        )
        self.command = command
        self.value = 0
        self.locked = False  # True while the channel is animated
        self._drag_offset = 0

        self.bind("<Configure>", lambda _e: self._redraw())
        self.bind("<Button-1>", self._on_press)
        self.bind("<B1-Motion>", self._on_drag)
        self.bind("<Double-Button-1>", self._on_double_click)
        self.bind("<MouseWheel>", self._on_wheel)                 # Windows
        self.bind("<Button-4>", lambda e: self._on_wheel(e, +1))  # Linux
        self.bind("<Button-5>", lambda e: self._on_wheel(e, -1))  # Linux

    # --- geometry -------------------------------------------------------

    def _track_span(self):
        width = max(self.winfo_width(), 2 * self.PAD + 1)
        return self.PAD, width - self.PAD

    def _value_to_x(self, value):
        x0, x1 = self._track_span()
        return x0 + (x1 - x0) * value / DMX_MAX

    def _x_to_value(self, x):
        x0, x1 = self._track_span()
        fraction = (x - x0) / (x1 - x0)
        return round(min(max(fraction, 0.0), 1.0) * DMX_MAX)

    # --- drawing --------------------------------------------------------

    def _redraw(self):
        self.delete("all")
        x0, x1 = self._track_span()
        mid = self.HEIGHT // 2

        # Scale ticks above and below the groove: 10 % steps, with the
        # 0 / 50 / 100 % marks longer.
        for step in range(11):
            x = x0 + (x1 - x0) * step / 10
            length = (9 if step in (0, 5, 10) else 5) * self.HEIGHT // 46
            self.create_line(x, mid - 8 - length, x, mid - 8, fill=TICK)
            self.create_line(x, mid + 8, x, mid + 8 + length, fill=TICK)

        # The groove the cap slides in, with a lit section up to the value.
        self.create_rectangle(x0 - 3, mid - 4, x1 + 3, mid + 4,
                              fill=GROOVE, outline=GROOVE_EDGE)
        cap_x = self._value_to_x(self.value)
        if self.value > 0:
            self.create_rectangle(x0 - 1, mid - 2, cap_x, mid + 2,
                                  fill=LEVEL, width=0)

        # The fader cap: bevelled body, grip ridges and a centre line.
        half_w, half_h = self.CAP_WIDTH // 2, self.CAP_HEIGHT // 2
        left, right = cap_x - half_w, cap_x + half_w
        top, bottom = mid - half_h, mid + half_h
        self.create_rectangle(left + 2, top + 2, right + 2, bottom + 2,
                              fill=CAP_DROP_SHADOW, width=0)  # drop shadow
        self.create_rectangle(left, top, right, bottom,
                              fill=CAP_SHADOW, outline=CAP_OUTLINE)
        self.create_rectangle(left + 1, top + 1, right - 2, bottom - 2,
                              fill=CAP_LIGHT, width=0)
        self.create_rectangle(left + 3, top + 3, right - 2, bottom - 2,
                              fill=CAP_BODY, width=0)
        for dx in (-8, -5, 5, 8):
            self.create_line(cap_x + dx, top + 5, cap_x + dx, bottom - 5,
                             fill=CAP_SHADOW)
            self.create_line(cap_x + dx + 1, top + 5, cap_x + dx + 1,
                             bottom - 5, fill=CAP_LIGHT)
        self.create_line(cap_x, top + 2, cap_x, bottom - 2,
                         fill=CAP_LINE, width=2)

    # --- interaction ----------------------------------------------------

    def set_value(self, value, notify=True):
        """Move the cap. Returns True if the value changed. With notify=False
        the command callback is skipped (the caller sends the value itself)."""
        value = min(max(int(value), 0), DMX_MAX)
        if value == self.value:
            return False
        self.value = value
        self._redraw()
        if notify:
            self.command(value)
        return True

    def set_locked(self, locked):
        """Ignore mouse input while the channel is being animated."""
        self.locked = locked
        self.configure(cursor="arrow" if locked else "hand2")

    def _on_double_click(self, _event):
        if not self.locked:
            self.set_value(0)

    def _on_press(self, event):
        self.focus_set()
        if self.locked:
            return
        cap_x = self._value_to_x(self.value)
        if abs(event.x - cap_x) <= self.CAP_WIDTH // 2:
            # Grabbed the cap: keep the grab point under the mouse.
            self._drag_offset = event.x - cap_x
        else:
            # Clicked the track: jump the cap there.
            self._drag_offset = 0
            self.set_value(self._x_to_value(event.x))

    def _on_drag(self, event):
        if self.locked:
            return
        self.set_value(self._x_to_value(event.x - self._drag_offset))

    def _on_wheel(self, event, direction=None):
        if self.locked:
            return
        if direction is None:
            direction = 1 if event.delta > 0 else -1
        step = 10 if event.state & 0x0001 else 1  # Shift held
        self.set_value(self.value + direction * step)


def waveform_level(waveform, phase, noise_level):
    """Level 0.0-1.0 of a waveform at phase 0.0-1.0 (one cycle)."""
    if waveform == "sine":
        return 0.5 + 0.5 * math.sin(2 * math.pi * phase)
    if waveform == "cosine":
        return 0.5 + 0.5 * math.cos(2 * math.pi * phase)
    if waveform == "square":
        return 1.0 if phase < 0.5 else 0.0
    if waveform == "sawtooth":
        return phase
    if waveform == "noise":
        return noise_level  # a new random level is picked once per cycle
    return 0.0


def format_hz(hz):
    """Hz as shown in its text box: three decimals, more only if needed."""
    text = f"{hz:.3f}"
    return text if float(text) == hz else repr(hz)


class ChannelAnimation:
    """The from / to / Hz / waveform / play controls of one channel."""

    def __init__(self, master, row, fader, on_value):
        self.fader = fader
        self.on_value = on_value  # called with each new animated value
        self.playing = False
        self.phase = 0.0
        self.noise_level = 0.0

        # Last valid settings; invalid typing keeps these until it is fixed.
        self.low = 0
        self.high = DMX_MAX
        self.hz = 1.0

        self.low_var = tk.StringVar(value=str(self.low))
        self.high_var = tk.StringVar(value=str(self.high))
        self.hz_var = tk.StringVar(value=format_hz(self.hz))
        self.wave_var = tk.StringVar(value=DEFAULT_WAVEFORM)

        self.low_entry = self._entry(master, self.low_var, 4, row, 3)
        self.high_entry = self._entry(master, self.high_var, 4, row, 4)
        self.hz_entry = self._entry(master, self.hz_var, 7, row, 5)
        self.low_var.trace_add("write", lambda *_: self._parse_range())
        self.high_var.trace_add("write", lambda *_: self._parse_range())
        self.hz_var.trace_add("write", lambda *_: self._parse_hz())

        menu = tk.OptionMenu(master, self.wave_var, *WAVEFORMS)
        menu.configure(bg=BUTTON_BG, fg=TEXT, activebackground=BUTTON_ACTIVE,
                       activeforeground=TEXT, highlightthickness=0, bd=0,
                       relief="flat", width=8, font=("Segoe UI", 9))
        menu["menu"].configure(bg=BUTTON_BG, fg=TEXT,
                               activebackground=LEVEL, activeforeground=BG)
        menu.grid(row=row, column=6, padx=(6, 0))

        self.play_button = tk.Button(
            master, text="▶", width=3, command=self.toggle,
            bg=BUTTON_BG, fg=TEXT, activebackground=BUTTON_ACTIVE,
            activeforeground=TEXT, relief="flat", bd=0,
            font=("Segoe UI Symbol", 10))
        self.play_button.grid(row=row, column=7, padx=(6, 0))

    @staticmethod
    def _entry(master, var, width, row, column):
        entry = tk.Entry(master, textvariable=var, width=width, justify="right",
                         bg=ENTRY_BG, fg=TEXT, insertbackground=TEXT,
                         relief="flat", highlightthickness=1,
                         highlightbackground=GROOVE_EDGE,
                         highlightcolor=LEVEL, font=("Consolas", 10))
        entry.grid(row=row, column=column, padx=(6, 0), ipady=2)
        return entry

    # --- input validation -----------------------------------------------

    def _parse_range(self):
        for var, entry, attr in ((self.low_var, self.low_entry, "low"),
                                 (self.high_var, self.high_entry, "high")):
            try:
                value = int(var.get().strip())
                valid = 0 <= value <= DMX_MAX
            except ValueError:
                valid = False
            if valid:
                setattr(self, attr, value)
            entry.configure(bg=ENTRY_BG if valid else ENTRY_INVALID)

    def _parse_hz(self):
        try:
            value = float(self.hz_var.get().strip().replace(",", "."))
            valid = math.isfinite(value) and value >= 0
        except ValueError:
            valid = False
        if valid:
            self.hz = value
        self.hz_entry.configure(bg=ENTRY_BG if valid else ENTRY_INVALID)

    # --- play / stop ----------------------------------------------------

    def toggle(self):
        self.set_playing(not self.playing)

    def set_playing(self, playing):
        """Start or stop animating. Starting, also when already playing,
        begins the waveform from the start of its cycle."""
        self.playing = playing
        if playing:
            self.phase = 0.0
            self.noise_level = random.random()
        self.fader.set_locked(playing)
        self.play_button.configure(
            text="■" if playing else "▶",
            bg=PLAYING if playing else BUTTON_BG)

    def advance(self, seconds):
        """Step the waveform forward and move the fader. Returns True if
        the channel's value changed."""
        self.phase += self.hz * seconds
        if self.phase >= 1.0:
            self.phase -= math.floor(self.phase)
            self.noise_level = random.random()
        level = waveform_level(self.wave_var.get(), self.phase,
                               self.noise_level)
        value = round(self.low + (self.high - self.low) * level)
        if self.fader.set_value(value, notify=False):
            self.on_value(value)
            return True
        return False

    # --- profiles -------------------------------------------------------

    def settings(self):
        """The settings in use, for saving in a profile. If a text box holds
        an invalid entry, the last valid value (the one in use) is saved."""
        return {"playing": self.playing, "waveform": self.wave_var.get(),
                "from": self.low, "to": self.high, "hz": self.hz}

    def apply(self, settings):
        """Take the settings from a loaded profile. A playing channel starts
        its waveform from the beginning."""
        self.wave_var.set(settings["waveform"])
        # The traces on these parse the text into self.low, self.high, self.hz.
        self.low_var.set(str(settings["from"]))
        self.high_var.set(str(settings["to"]))
        self.hz_var.set(format_hz(settings["hz"]))
        self.set_playing(settings["playing"])


# --- profile files ---------------------------------------------------------
#
# A profile is a JSON file like this, one entry per channel:
#
#   {
#     "format": "simpledmx-profile",
#     "version": 1,
#     "channels": [
#       {"channel": 1, "name": "Bee Angle or Speed", "value": 0,
#        "playing": false, "waveform": "sine", "from": 0, "to": 255, "hz": 1.0},
#       ...
#     ]
#   }
#
# "channel" says which DMX channel an entry is for; "name" is only there to
# make the file easier to read. Missing settings get the defaults below.

PROFILE_DEFAULTS = {"value": 0, "playing": False, "waveform": DEFAULT_WAVEFORM,
                    "from": 0, "to": DMX_MAX, "hz": 1.0}


class ProfileError(Exception):
    """A profile file whose contents cannot be used; the message says why."""


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _check_channel(entry):
    """Validate one channel entry of a profile. Returns (channel number,
    settings with defaults filled in), or raises ProfileError."""
    if not isinstance(entry, dict):
        raise ProfileError("a channel entry is not a JSON object")
    number = entry.get("channel")
    if not _is_int(number) or number < 1:
        raise ProfileError(f'invalid "channel" number {number!r}')

    settings = {key: entry.get(key, default)
                for key, default in PROFILE_DEFAULTS.items()}
    for key in ("value", "from", "to"):
        if not _is_int(settings[key]) or not 0 <= settings[key] <= DMX_MAX:
            raise ProfileError(
                f'channel {number}: "{key}" must be a whole number 0-{DMX_MAX}')
    hz = settings["hz"]
    if (isinstance(hz, bool) or not isinstance(hz, (int, float))
            or not math.isfinite(hz) or hz < 0):
        raise ProfileError(f'channel {number}: "hz" must be a number 0 or above')
    settings["hz"] = float(hz)
    if settings["waveform"] not in WAVEFORMS:
        raise ProfileError(
            f'channel {number}: unknown waveform {settings["waveform"]!r}')
    if not isinstance(settings["playing"], bool):
        raise ProfileError(f'channel {number}: "playing" must be true or false')
    return number, settings


def read_profile(path):
    """Read and validate a profile file. Returns ({channel number: settings},
    [channel numbers in the file beyond CHANNEL_COUNT, which are ignored]).
    Raises OSError if the file cannot be read (FileNotFoundError if it does
    not exist) and ProfileError if it is not a valid profile. Nothing is
    returned unless the whole file is valid."""
    try:
        # utf-8-sig also accepts the byte order mark some editors add.
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except UnicodeDecodeError:
        raise ProfileError("not a text file") from None
    except json.JSONDecodeError as exc:
        raise ProfileError(f"not valid JSON ({exc.msg}, line {exc.lineno})") from None

    if not isinstance(data, dict) or data.get("format") != PROFILE_FORMAT:
        raise ProfileError("not a Simple DMX profile")
    if data.get("version") != PROFILE_VERSION:
        raise ProfileError(f"unsupported profile version {data.get('version')!r}")
    entries = data.get("channels")
    if not isinstance(entries, list):
        raise ProfileError('no "channels" list')

    channels = {}
    ignored = []
    for entry in entries:
        number, settings = _check_channel(entry)
        if number in channels or number in ignored:
            raise ProfileError(f"channel {number} is in the file twice")
        if number > CHANNEL_COUNT:
            ignored.append(number)
        else:
            channels[number] = settings
    return channels, ignored


def write_profile(path, channels):
    """Write a list of channel entries to a profile file, creating its folder
    if needed. Raises OSError if the file cannot be written."""
    data = {"format": PROFILE_FORMAT, "version": PROFILE_VERSION,
            "channels": channels}
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _reason(exc):
    """Short explanation of a file error for the status line."""
    return (exc.strerror if isinstance(exc, OSError) and exc.strerror
            else str(exc))


class DmxWindow:
    def __init__(self, root, device, problem=None):
        """device is an opened uDMX device, or None when no connection could
        be made (problem then says why); the window then works normally but
        nothing is sent."""
        self.root = root
        self.device = device
        self._send_error_shown = False
        # Values last sent successfully to the device, or None when they are
        # unknown (at start, after a failed send): the next tick sends them all.
        self._sent_values = None
        self._next_reconnect = 0.0  # perf_counter time of the next reopen try

        root.title("Simple DMX")
        root.configure(bg=BG)

        if PNG_ICON.exists():
            icon_png = tk.PhotoImage(file=str(PNG_ICON))
            root.iconphoto(True, icon_png)
            root._icon = icon_png # Keep image reference alive

        # Size the faders so the window fits on the screen (max 1920x1080,
        # leaving room for the taskbar and window decorations). With Windows
        # display scaling the usable screen is smaller, e.g. 1536x864 at 125%.
        screen_w = min(root.winfo_screenwidth(), 1920)
        screen_h = min(root.winfo_screenheight(), 1080)
        fader_width = max(400, min(1400, screen_w - 720))
        fader_height = (screen_h - 190) // CHANNEL_COUNT - 4
        fader_height = max(Fader.MIN_HEIGHT, min(Fader.MAX_HEIGHT, fader_height))

        frame = tk.Frame(root, bg=BG, padx=16, pady=12)
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(1, weight=1)

        for column, title in ((3, "From"), (4, "To"), (5, "Hz"),
                              (6, "Waveform"), (7, "Play")):
            tk.Label(frame, text=title, bg=BG, fg=TEXT_DIM,
                     font=("Segoe UI", 9)).grid(row=0, column=column,
                                                padx=(6, 0))

        self.value_labels = []
        self.faders = []
        self.animations = []
        for index, name in enumerate(CHANNEL_NAMES):
            channel = index + 1  # uDMX channel numbers are one-based
            row = index + 1      # row 0 holds the column titles

            tk.Label(frame, text=name, bg=BG, fg=TEXT, anchor="e",
                     font=("Segoe UI", 11), width=16).grid(
                row=row, column=0, sticky="e", padx=(0, 12), pady=2)

            value_label = tk.Label(frame, text="0", bg=BG, fg=TEXT_DIM,
                                   font=("Consolas", 12, "bold"), width=4,
                                   anchor="e")
            value_label.grid(row=row, column=2, padx=(12, 0))
            self.value_labels.append(value_label)

            fader = Fader(
                frame, width=fader_width, height=fader_height,
                command=lambda value, ch=channel: self._on_change(ch, value),
            )
            fader.grid(row=row, column=1, sticky="ew", pady=2)
            self.faders.append(fader)

            self.animations.append(ChannelAnimation(
                frame, row, fader,
                on_value=lambda value, ch=channel: self._show_value(ch, value),
            ))

        # Bottom bar: status line on the left, profile buttons on the right.
        # Packed before the channel frame so a short window clips the faders,
        # not the bar.
        bar = tk.Frame(root, bg=BG, padx=16)
        bar.pack(side="bottom", fill="x", pady=(0, 8), before=frame)
        for text, command in (("Save…", self.save_dialog),
                              ("Load…", self.load_dialog)):
            tk.Button(bar, text=text, command=command, width=7,
                      bg=BUTTON_BG, fg=TEXT, activebackground=BUTTON_ACTIVE,
                      activeforeground=TEXT, relief="flat", bd=0,
                      font=("Segoe UI", 9)).pack(side="right", padx=(6, 0))
        tk.Label(bar, text="Quick slots: 0-9 load, Alt+0-9 save", bg=BG,
                 fg=TEXT_DIM, font=("Segoe UI", 9)).pack(side="right",
                                                         padx=(12, 6))

        # Status line; update it with set_status().
        self.status = tk.Label(bar, text="", bg=BG, fg=TEXT_DIM, anchor="w")
        self.status.pack(side="left", fill="x", expand=True)
        if device is not None:
            self.set_status(
                f"Connected to uDMX. Controlling DMX channels 1-{CHANNEL_COUNT}.")
        else:
            self.set_status(f"Not connected: {problem or 'could not open the uDMX interface'}. "
                            "Running without DMX output; faders and animations "
                            "work as usual.", error=True)

        # Number keys load quick slots, Alt + number saves them (top row and
        # keypad). While a From / To / Hz box has the cursor, plain digits
        # type into it instead; Enter, Esc or a click elsewhere leaves the box.
        self._last_dir = None  # folder last used in a Load / Save dialog
        for slot in QUICK_SLOTS:
            for key in (slot, f"KP_{slot}"):
                root.bind(f"<Key-{key}>",
                          lambda e, s=slot: self._on_quick_load(e, s))
                root.bind(f"<Alt-Key-{key}>",
                          lambda e, s=slot: self._on_quick_save(e, s))
        for key in ("<Return>", "<KP_Enter>", "<Escape>"):
            root.bind(key, self._on_entry_done)
        root.bind("<Button-1>", self._on_click)

        root.protocol("WM_DELETE_WINDOW", root.destroy)

        # Animation timer: runs every ANIMATION_INTERVAL_MS for the whole
        # session and drives the channels whose play button is on.
        self._last_tick = time.perf_counter()
        root.after(ANIMATION_INTERVAL_MS, self._tick)

    def _tick(self):
        started = time.perf_counter()
        # Use the real elapsed time, so the waveform speed stays correct even
        # if the timer fires late (e.g. while the window is being dragged).
        elapsed = started - self._last_tick
        self._last_tick = started

        for animation in self.animations:
            if animation.playing:
                animation.advance(elapsed)

        # All sending happens here, at most once per tick, so dragging a
        # fader (which can give hundreds of mouse events a second) does not
        # flood the uDMX with USB transfers.
        self._flush()

        spent_ms = int((time.perf_counter() - started) * 1000)
        self.root.after(max(1, ANIMATION_INTERVAL_MS - spent_ms), self._tick)

    def _show_value(self, channel, value):
        self.value_labels[channel - 1].configure(
            text=str(value), fg=TEXT if value else TEXT_DIM)

    def _on_change(self, channel, value):
        # Only shown here; the next tick sends it (see _flush).
        self._show_value(channel, value)

    def set_status(self, text, error=False):
        """Show a message in the status line at the bottom of the window. The
        time in front shows that a repeated action did happen again."""
        self.status.configure(text=f"{time.strftime('%H:%M:%S')}  {text}",
                              fg=ERROR_TEXT if error else TEXT_DIM)

    # --- keyboard focus -------------------------------------------------

    def _on_entry_done(self, event):
        """Enter or Esc in a text box: leave it, so the number keys pick
        quick slots again."""
        if isinstance(event.widget, tk.Entry):
            self.root.focus_set()

    def _on_click(self, event):
        """A click outside the text boxes takes the cursor out of them."""
        if not isinstance(event.widget, tk.Entry):
            self.root.focus_set()

    # --- profiles -------------------------------------------------------

    @staticmethod
    def _quick_slot_path(slot):
        return PROFILE_DIR / f"quickslot{slot}{PROFILE_SUFFIX}"

    def _on_quick_load(self, event, slot):
        if isinstance(event.widget, tk.Entry):
            return None  # the digit was typed into a From / To / Hz box
        self.load_profile(self._quick_slot_path(slot), f"quick slot {slot}")
        return "break"

    def _on_quick_save(self, _event, slot):
        self.save_profile(self._quick_slot_path(slot), f"quick slot {slot}")
        return "break"  # skip Tk's Alt+key menu handling

    def _dialog_dir(self):
        """Folder a Load / Save dialog opens in."""
        if self._last_dir is not None and self._last_dir.is_dir():
            return self._last_dir
        try:
            PROFILE_DIR.mkdir(parents=True, exist_ok=True)
            return PROFILE_DIR
        except OSError:
            return USER_DIR

    def load_dialog(self):
        path = filedialog.askopenfilename(
            parent=self.root, title="Load profile",
            initialdir=self._dialog_dir(), filetypes=PROFILE_FILETYPES)
        if path:  # empty when cancelled
            path = Path(path)
            self._last_dir = path.parent
            self.load_profile(path, "profile")

    def save_dialog(self):
        path = filedialog.asksaveasfilename(
            parent=self.root, title="Save profile",
            initialdir=self._dialog_dir(), filetypes=PROFILE_FILETYPES,
            defaultextension=PROFILE_SUFFIX)
        if path:  # empty when cancelled
            path = Path(path)
            self._last_dir = path.parent
            self.save_profile(path, "profile")

    def save_profile(self, path, label):
        """Save every channel's settings to path and report the outcome in
        the status line. label names the target, e.g. "quick slot 3"."""
        channels = [
            {"channel": index + 1, "name": name, "value": fader.value,
             **animation.settings()}
            for index, (name, fader, animation) in enumerate(
                zip(CHANNEL_NAMES, self.faders, self.animations))]
        try:
            write_profile(path, channels)
        except OSError as exc:
            self.set_status(f"Could not save {label} to {path}: "
                            f"{_reason(exc)}.", error=True)
            return
        self.set_status(f"Saved {label} to {path}.")

    def load_profile(self, path, label):
        """Load channel settings from path and report the outcome in the
        status line. An invalid file changes nothing."""
        try:
            channels, ignored = read_profile(path)
        except FileNotFoundError:
            self.set_status(f"Could not load {label}: {path} not found.",
                            error=True)
            return
        except (OSError, ProfileError) as exc:
            self.set_status(f"Could not load {label} from {path}: "
                            f"{_reason(exc)}.", error=True)
            return

        for number, settings in channels.items():
            fader = self.faders[number - 1]
            animation = self.animations[number - 1]
            animation.apply(settings)
            fader.set_value(settings["value"], notify=False)
            if animation.playing:
                animation.advance(0)  # show the waveform's starting level now
            self._show_value(number, fader.value)
        self._flush()

        message = f"Loaded {label} from {path}."
        missing = [n for n in range(1, CHANNEL_COUNT + 1) if n not in channels]
        if missing:
            message += (" Not in the file, left as they were: channel "
                        + ", ".join(map(str, missing)) + ".")
        if ignored:
            message += (f" Ignored, beyond channel {CHANNEL_COUNT}: channel "
                        + ", ".join(map(str, ignored)) + ".")
        self.set_status(message)

    def _flush(self):
        """Send the fader values to the device if they differ from the ones
        last sent: one USB transfer for all channels."""
        if self.device is None:
            return  # no DMX connection: the window still works, nothing is sent
        values = [fader.value for fader in self.faders]
        if values == self._sent_values:
            return
        if self._sent_values is None and not self._reconnect_if_due():
            return
        try:
            self.device.send_multi_value(1, values)
        except Exception as exc:
            self._sent_values = None  # resend everything once it works again
            self._next_reconnect = time.perf_counter() + RECONNECT_DELAY_S
            self.set_status(f"Send failed: {exc}. Reconnecting...", error=True)
            if not self._send_error_shown:
                print(f"Could not send DMX value: {exc}")
                self._send_error_shown = True
            return
        if self._sent_values is None and self._send_error_shown:
            self.set_status("Sending to uDMX again.")
            print("Sending to uDMX again.")
            self._send_error_shown = False
        self._sent_values = values

    def _reconnect_if_due(self):
        """After a failed send, release the USB device and find it again, at
        most once per RECONNECT_DELAY_S. Returns True when a send may be
        tried now."""
        if not self._send_error_shown:
            return True  # nothing has failed yet
        now = time.perf_counter()
        if now < self._next_reconnect:
            return False
        self._next_reconnect = now + RECONNECT_DELAY_S
        try:
            self.device.close()
            return self.device.open()
        except Exception:
            return False


def blackout(device):
    device.send_multi_value(1, [0] * CHANNEL_COUNT)


def open_device():
    """Open the uDMX interface and set its channels to zero. Returns
    (device, None), or (None, reason) when it cannot be used; the program
    then runs without DMX output."""
    device = pyudmx.uDMXDevice()
    try:
        if not device.open():
            return None, "uDMX interface not found"
        # Start from a known state: every channel at zero, like the faders.
        blackout(device)
        return device, None
    except usb.core.NoBackendError:
        return None, "no libusb library installed"
    except Exception as exc:  # e.g. a USB driver that libusb cannot use
        try:
            device.close()
        except Exception:
            pass
        return None, f"USB error: {exc}"


def main():
    print("Looking for uDMX interface (USB VID:PID 16C0:05DC)...")
    device, problem = open_device()
    connected = device is not None
    if connected:
        print(f"Connected. Controlling DMX channels 1-{CHANNEL_COUNT}.")
    else:
        print(f"Could not open the uDMX interface: {problem}.")
        print("Check that it is connected, that its Windows USB driver is")
        print("compatible with libusb, and that no other DMX program is using it.")
        print("Running without DMX output.")
    print("Close the window or press Ctrl+C to stop.\n")

    try:
        root = tk.Tk()
        DmxWindow(root, device, problem)

        # Ctrl+C in the terminal closes the window. Tk's main loop does not
        # give Python a chance to handle signals on its own, so wake it up
        # periodically.
        signal.signal(signal.SIGINT, lambda *_: root.destroy())

        def keep_signals_alive():
            root.after(200, keep_signals_alive)

        keep_signals_alive()
        root.mainloop()

    except KeyboardInterrupt:
        pass

    finally:
        if connected:
            print(f"\nStopping; setting channels 1-{CHANNEL_COUNT} to zero...")
            try:
                blackout(device)
            except Exception as exc:
                print(f"Could not send the blackout values: {exc}")
            finally:
                device.close()
                print("uDMX interface closed.")


if __name__ == "__main__":
    main()
