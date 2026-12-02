"""The look of the Tk window on Linux and other X11 desktops.

Tk's X11 widgets ignore the desktop theme, so the window uses ttk's "clam" theme with a
light or dark palette and the desktop's UI font, as GNOME-style desktops publish them
through gsettings. Windows and macOS keep their native ttk themes. Parsing is pure;
``apply`` is the shell.
"""

from __future__ import annotations

import re
import subprocess
from typing import Optional, Tuple

LIGHT = dict(bg="#f5f5f6", surface="#ffffff", button="#e8e9ec", hover="#dcdee2", fg="#1d2025",
             muted="#626973", border="#c8cbd0", accent="#2f6fd0", accent_hover="#255bb0", on_accent="#ffffff",
             ok="#1a7f37", note="#9a6700", error="#cf222e")
DARK = dict(bg="#1e2024", surface="#272a2f", button="#33373d", hover="#3d4148", fg="#e4e6e9",
            muted="#9aa1a9", border="#41454c", accent="#3574d4", accent_hover="#2c64b8", on_accent="#ffffff",
            ok="#56d364", note="#e3b341", error="#ff7b72")


def prefers_dark(color_scheme: str) -> bool:
    """``gsettings get org.gnome.desktop.interface color-scheme`` output -> dark?"""
    return "dark" in color_scheme.lower()


def parse_font_name(value: str) -> Optional[Tuple[str, int]]:
    """``'Adwaita Sans 11'`` (gsettings font-name, a Pango description) -> ("Adwaita Sans", 11)."""
    m = re.fullmatch(r"\s*'?(.+?)[ ,]+(\d+(?:\.\d+)?)'?\s*", value)
    if not m:
        return None
    family = re.sub(r"\s+(Regular|Medium|Bold|Italic|Light)$", "", m.group(1).strip(), flags=re.I)
    return (family, round(float(m.group(2)))) if family else None


def _gsetting(key: str) -> str:
    try:  # a desktop without gsettings raises OSError: the light palette and Tk's font
        return subprocess.run(["gsettings", "get", "org.gnome.desktop.interface", key],
                              capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def apply(root) -> Optional[dict]:
    """Style ``root``'s interpreter; returns the palette, or None where the native theme
    is kept (Windows, macOS)."""
    from tkinter import font, ttk

    if root.tk.call("tk", "windowingsystem") != "x11":
        return None
    p = DARK if prefers_dark(_gsetting("color-scheme")) else LIGHT
    desktop_font = parse_font_name(_gsetting("font-name"))
    if desktop_font and desktop_font[0] in font.families(root):
        for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont", "TkCaptionFont"):
            font.Font(root=root, name=name, exists=True).configure(family=desktop_font[0], size=desktop_font[1])
    base = font.Font(root=root, name="TkDefaultFont", exists=True).actual()
    bold = (base["family"], base["size"], "bold")

    # Classic widgets and Tk's own dialogs (file chooser, message boxes) read these.
    for pattern, value in (("*Background", p["bg"]), ("*Foreground", p["fg"]),
                           ("*selectBackground", p["accent"]), ("*selectForeground", p["on_accent"]),
                           ("*insertBackground", p["fg"]), ("*highlightColor", p["accent"]),
                           ("*highlightBackground", p["bg"]), ("*Entry.Background", p["surface"]),
                           ("*Listbox.Background", p["surface"]), ("*Text.Background", p["surface"]),
                           ("*TCombobox*Listbox.background", p["surface"]),
                           ("*TCombobox*Listbox.foreground", p["fg"])):
        root.option_add(pattern, value)
    root.configure(background=p["bg"])

    s = ttk.Style(root)
    s.theme_use("clam")
    s.configure(".", background=p["bg"], foreground=p["fg"], fieldbackground=p["surface"],
                bordercolor=p["border"], lightcolor=p["bg"], darkcolor=p["bg"], troughcolor=p["bg"],
                focuscolor=p["accent"], selectbackground=p["accent"], selectforeground=p["on_accent"],
                insertcolor=p["fg"], arrowcolor=p["fg"], font="TkDefaultFont")
    s.map(".", foreground=[("disabled", p["muted"])])
    s.configure("TEntry", padding=(6, 4), lightcolor=p["surface"], darkcolor=p["surface"])
    s.map("TEntry", bordercolor=[("focus", p["accent"])], lightcolor=[("focus", p["accent"])])
    s.configure("TCombobox", padding=(6, 4), lightcolor=p["surface"], darkcolor=p["surface"],
                background=p["button"])
    s.map("TCombobox", fieldbackground=[("readonly", p["surface"]), ("disabled", p["bg"])],
          bordercolor=[("focus", p["accent"])], background=[("active", p["hover"])])
    s.configure("TSpinbox", padding=(6, 2), lightcolor=p["surface"], darkcolor=p["surface"],
                background=p["button"])
    s.configure("TButton", padding=(12, 5), background=p["button"], lightcolor=p["button"],
                darkcolor=p["button"])
    s.map("TButton", background=[("disabled", p["bg"]), ("pressed", p["border"]), ("active", p["hover"])],
          lightcolor=[("active", p["hover"])], darkcolor=[("active", p["hover"])])
    s.configure("Accent.TButton", padding=(22, 7), background=p["accent"], foreground=p["on_accent"],
                bordercolor=p["accent"], lightcolor=p["accent"], darkcolor=p["accent"], font=bold)
    s.map("Accent.TButton",
          background=[("disabled", p["button"]), ("pressed", p["accent_hover"]), ("active", p["accent_hover"])],
          foreground=[("disabled", p["muted"])],
          bordercolor=[("disabled", p["border"])],
          lightcolor=[("disabled", p["button"]), ("active", p["accent_hover"])],
          darkcolor=[("disabled", p["button"]), ("active", p["accent_hover"])])
    for widget in ("TCheckbutton", "TRadiobutton"):
        s.configure(widget, indicatorbackground=p["surface"], indicatorforeground=p["accent"],
                    upperbordercolor=p["border"], lowerbordercolor=p["border"], padding=(0, 3))
        s.map(widget, background=[("active", p["bg"])],
              indicatorbackground=[("disabled", p["bg"]), ("pressed", p["hover"])])
    s.configure("TScrollbar", background=p["button"], bordercolor=p["bg"], lightcolor=p["button"],
                darkcolor=p["button"], troughcolor=p["surface"], arrowcolor=p["muted"], gripcount=0)
    s.map("TScrollbar", background=[("active", p["hover"])])
    s.configure("TProgressbar", background=p["accent"], troughcolor=p["surface"], bordercolor=p["border"],
                lightcolor=p["accent"], darkcolor=p["accent"])
    s.configure("Heading.TLabel", font=bold)
    s.configure("Muted.TLabel", foreground=p["muted"])
    return p
