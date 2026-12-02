"""Cross-platform Tkinter presentation for the Agent Quotas Bento dashboard."""

from datetime import datetime, timedelta
import sys
import tkinter as tk
from tkinter import font, ttk


THEMES = {
    "light": {
        "name": "light",
        "bg": "#F5F7FB",
        "card": "#FFFFFF",
        "subcard": "#F8FAFC",
        "border": "#E5E9F2",
        "shadow": "#E2E7F0",
        "divider": "#F1F5F9",
        "ink": "#0F172A",
        "body": "#334155",
        "secondary": "#64748B",
        "muted": "#94A3B8",
        "track": "#E7EDF6",
        "scrollbar": "#CBD5E1",
        "primary": "#1E293B",
        "primary_hover": "#334155",
        "primary_active": "#0F172A",
        "primary_disabled": "#94A3B8",
        "primary_fg": "#FFFFFF",
        "sec_bg": "#FFFFFF",
        "sec_hover": "#F8FAFC",
        "sec_active": "#EEF2F6",
        "sec_border": "#CBD5E1",
        "sec_fg": "#0F172A",
        "sec_disabled_bg": "#F8FAFC",
        "focus_ring": "#6366F1",
        "success": "#059669",
        "success_bg": "#D1FAE5",
        "success_text": "#047857",
        "warning": "#D97706",
        "warning_bg": "#FEF3C7",
        "warning_text": "#B45309",
        "danger": "#DC2626",
        "danger_bg": "#FEE2E2",
        "danger_text": "#B91C1C",
        "brand_bg": "#1E293B",
        "providers": {
            "Codex": ("C", "#EEF2FF", "#4F46E5", "#4F46E5"),
            "Claude Code": ("A", "#FFF1EB", "#D96B43", "#D96B43"),
            "Google Antigravity": ("G", "#ECFEFF", "#0D9488", "#0D9488"),
        },
    },
    "dark": {
        "name": "dark",
        "bg": "#0D1117",
        "card": "#161B26",
        "subcard": "#1C2433",
        "border": "#263044",
        "shadow": "#090C12",
        "divider": "#202A3C",
        "ink": "#F8FAFC",
        "body": "#CBD5E1",
        "secondary": "#94A3B8",
        "muted": "#64748B",
        "track": "#222E44",
        "scrollbar": "#334155",
        "primary": "#F8FAFC",
        "primary_hover": "#E2E8F0",
        "primary_active": "#CBD5E1",
        "primary_disabled": "#475569",
        "primary_fg": "#0F172A",
        "sec_bg": "#1C2433",
        "sec_hover": "#232E42",
        "sec_active": "#2B3850",
        "sec_border": "#2F3D57",
        "sec_fg": "#F1F5F9",
        "sec_disabled_bg": "#111827",
        "focus_ring": "#818CF8",
        "success": "#34D399",
        "success_bg": "#0F2E27",
        "success_text": "#6EE7B7",
        "warning": "#FBBF24",
        "warning_bg": "#33250F",
        "warning_text": "#FCD34D",
        "danger": "#F87171",
        "danger_bg": "#38161E",
        "danger_text": "#FCA5A5",
        "brand_bg": "#1E293B",
        "providers": {
            "Codex": ("C", "#1E2448", "#818CF8", "#818CF8"),
            "Claude Code": ("A", "#36211A", "#FB923C", "#FB923C"),
            "Google Antigravity": ("G", "#112D31", "#2DD4BF", "#2DD4BF"),
        },
    },
}

BACKGROUND = THEMES["light"]["bg"]
CARD = THEMES["light"]["card"]
CARD_BORDER = THEMES["light"]["border"]
DIVIDER = THEMES["light"]["divider"]

PROVIDERS = ("Codex", "Claude Code", "Google Antigravity")
AGY_TILE_TITLES = {
    "Gemini Models": "Antigravity · Gemini",
    "Third-party models (Claude / GPT)": "Antigravity · Claude / GPT",
}

ACTIVE_FONT_FAMILY = "Segoe UI" if sys.platform == "win32" else "TkDefaultFont"


def get_theme(name: str = "light") -> dict:
    return THEMES.get(name, THEMES["light"])


def detect_ui_font(root) -> str:
    try:
        available = set(font.families(root))
    except tk.TclError:
        return ACTIVE_FONT_FAMILY
    if sys.platform == "win32":
        candidates = ("Segoe UI Variable Text", "Segoe UI", "Calibri")
    elif sys.platform == "darwin":
        candidates = ("SF Pro Text", "Helvetica Neue", "Helvetica")
    else:
        candidates = ("Inter", "Ubuntu", "Cantarell", "DejaVu Sans", "Noto Sans")
    for family in candidates:
        if family in available:
            return family
    return "TkDefaultFont"


def ui_font(size=9, weight="normal"):
    return ACTIVE_FONT_FAMILY, size, weight


def rounded_rect_points(x1, y1, x2, y2, radius):
    r = max(0, min(radius, (x2 - x1) / 2, (y2 - y1) / 2))
    return [
        x1 + r, y1,
        x2 - r, y1,
        x2, y1,
        x2, y1 + r,
        x2, y2 - r,
        x2, y2,
        x2 - r, y2,
        x1 + r, y2,
        x1, y2,
        x1, y2 - r,
        x1, y1 + r,
        x1, y1,
    ]


def draw_rounded_rect(canvas, x1, y1, x2, y2, radius, **kwargs):
    return canvas.create_polygon(rounded_rect_points(x1, y1, x2, y2, radius), smooth=True, **kwargs)


def create_app_icon(root):
    """Build a crisp 32x32 rounded slate icon with three quota bars."""
    size = 32
    icon = tk.PhotoImage(master=root, width=size, height=size)
    bg = "#1E293B"
    edge = "#334155"
    bars = (
        (range(7, 11), range(16, 25), "#818CF8"),
        (range(14, 18), range(11, 25), "#38BDF8"),
        (range(21, 25), range(7, 25), "#FFFFFF"),
    )

    def inside_rounded_square(x, y, margin, radius):
        left, right = margin, size - 1 - margin
        if x < left or x > right or y < left or y > right:
            return False
        dx = max(left + radius - x, 0, x - (right - radius))
        dy = max(left + radius - y, 0, y - (right - radius))
        return dx * dx + dy * dy <= radius * radius

    rows = []
    for y in range(size):
        row = []
        for x in range(size):
            if not inside_rounded_square(x, y, 1, 7):
                row.append(bg)
                continue
            color = bg if inside_rounded_square(x, y, 2, 6) else edge
            for xs, ys, bar_color in bars:
                if x in xs and y in ys:
                    color = bar_color
                    break
            row.append(color)
        rows.append("{" + " ".join(row) + "}")
    icon.put(" ".join(rows))

    for y in range(size):
        for x in range(size):
            if not inside_rounded_square(x, y, 1, 7):
                icon.transparency_set(x, y, True)
    return icon


def apply_theme(root, theme_name="light"):
    global ACTIVE_FONT_FAMILY
    ACTIVE_FONT_FAMILY = detect_ui_font(root)
    theme = get_theme(theme_name)
    root.configure(background=theme["bg"])
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure("Dashboard.TCheckbutton", font=ui_font(8), background=theme["bg"],
                    foreground=theme["secondary"])
    style.map("Dashboard.TCheckbutton", background=[("active", theme["bg"])],
              foreground=[("active", theme["ink"])])
    style.configure("Settings.TCheckbutton", font=ui_font(9), background=theme["card"],
                    foreground=theme["ink"])
    style.map("Settings.TCheckbutton", background=[("active", theme["card"])])
    style.layout("Dashboard.Vertical.TScrollbar", [
        ("Vertical.Scrollbar.trough", {"children": [
            ("Vertical.Scrollbar.thumb", {"expand": "1", "sticky": "nswe"}),
        ], "sticky": "ns"}),
    ])
    style.configure("Dashboard.Vertical.TScrollbar", troughcolor=theme["bg"],
                    background=theme["scrollbar"], bordercolor=theme["bg"],
                    lightcolor=theme["scrollbar"], darkcolor=theme["scrollbar"], width=7)
    style.configure("Settings.TFrame", background=theme["bg"])
    style.configure("SettingsCard.TFrame", background=theme["card"])
    style.configure("Settings.TLabel", background=theme["card"], foreground=theme["ink"], font=ui_font(9))
    style.configure("Heading.Settings.TLabel", background=theme["bg"], foreground=theme["ink"],
                    font=ui_font(14, "bold"))
    style.configure("Muted.Settings.TLabel", background=theme["bg"], foreground=theme["secondary"],
                    font=ui_font(9))
    style.configure("Feedback.Settings.TLabel", background=theme["card"], foreground=theme["secondary"],
                    font=ui_font(8))
    style.configure("Dashboard.TCombobox", padding=5, fieldbackground=theme["subcard"],
                    background=theme["card"], foreground=theme["ink"],
                    bordercolor=theme["border"], arrowcolor=theme["secondary"])
    style.map("Dashboard.TCombobox", fieldbackground=[("readonly", theme["subcard"])],
              foreground=[("readonly", theme["ink"])])
    style.configure("Dashboard.TSpinbox", padding=4, fieldbackground=theme["subcard"],
                    background=theme["card"], foreground=theme["ink"],
                    bordercolor=theme["border"], arrowcolor=theme["secondary"])
    style.configure("Dashboard.TEntry", padding=5, fieldbackground=theme["subcard"],
                    foreground=theme["ink"], bordercolor=theme["border"], insertcolor=theme["ink"])
    return theme


def centered_geometry(parent_x: int, parent_y: int, parent_w: int, parent_h: int,
                      dialog_w: int, dialog_h: int) -> str:
    x = parent_x + (parent_w - dialog_w) // 2
    y = parent_y + (parent_h - dialog_h) // 2
    return f"{dialog_w}x{dialog_h}+{x}+{y}"


def recenter_dialog(dialog, parent) -> None:
    """Keep an already-open dialog centered over its parent after content resize."""
    from platform_support import center_window_over_parent_win32

    parent.update_idletasks()
    dialog.update_idletasks()
    width = max(dialog.winfo_reqwidth(), 1)
    height = max(dialog.winfo_reqheight(), 1)
    parent_w = max(parent.winfo_width(), parent.winfo_reqwidth(), 1)
    parent_h = max(parent.winfo_height(), parent.winfo_reqheight(), 1)
    dialog.geometry(centered_geometry(parent.winfo_rootx(), parent.winfo_rooty(), parent_w, parent_h, width, height))
    dialog.update_idletasks()
    center_window_over_parent_win32(dialog, parent)


def position_dialog(dialog, parent, *, dark: bool = False) -> None:
    """Center a withdrawn Toplevel over its parent on the current monitor, then reveal it."""
    from platform_support import apply_window_chrome, center_window_over_parent_win32

    parent.update_idletasks()
    dialog.update_idletasks()
    width = max(dialog.winfo_reqwidth(), 1)
    height = max(dialog.winfo_reqheight(), 1)
    parent_w = max(parent.winfo_width(), parent.winfo_reqwidth(), 1)
    parent_h = max(parent.winfo_height(), parent.winfo_reqheight(), 1)
    dialog.geometry(centered_geometry(parent.winfo_rootx(), parent.winfo_rooty(), parent_w, parent_h, width, height))
    dialog.deiconify()
    apply_window_chrome(dialog, dark)
    dialog.update_idletasks()
    center_window_over_parent_win32(dialog, parent)
    dialog.lift()
    dialog.grab_set()
    dialog.focus_set()


def label(parent, text="", *, size=9, bold=False, color=None, background=None, theme=None, **kwargs):
    t = theme or THEMES["light"]
    return tk.Label(
        parent,
        text=text,
        background=background or t["card"],
        foreground=color or t["ink"],
        font=ui_font(size, "bold" if bold else "normal"),
        borderwidth=0,
        padx=0,
        pady=0,
        **kwargs,
    )


def wrap_to_width(widget):
    def _update(event):
        if event.width >= 120:
            widget.configure(wraplength=max(120, event.width - 2))

    widget.bind("<Configure>", _update)


def reset_description(window, today):
    if window.reset_at is None:
        return window.reset or "Time unavailable"
    date = window.reset_at.astimezone()
    when = date.strftime("%H:%M")
    if date.date() == today:
        return f"Today, {when}"
    if date.date() == today + timedelta(days=1):
        return f"Tomorrow, {when}"
    return f"{date.day} {date:%b}, {when}"


class PillButton(tk.Canvas):
    """Compact rounded button with smooth hover/focus states and dynamic theme/font sizing."""

    def __init__(self, parent, text, command, *, variant="secondary", min_width=0,
                 background=None, pad_x=11, pad_y=4, font_size=9, theme=None):
        self._theme = theme or THEMES["light"]
        self._text = text
        self._command = command
        self._variant = variant
        self._min_width = min_width
        self._pad_x = pad_x
        self._pad_y = pad_y
        self._font_size = font_size
        self._state = "normal"
        self._hovered = False
        self._pressed = False
        self._focused = False
        self._font = font.Font(root=parent, font=ui_font(font_size, "bold"))
        width, height = self._measure()
        bg = background or self._theme["bg"]
        super().__init__(parent, width=width, height=height, background=bg,
                         highlightthickness=0, borderwidth=0, takefocus=1, cursor="hand2")
        self.bind("<Configure>", lambda _e: self._draw())
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)
        self.bind("<FocusIn>", lambda _e: self._set_focus(True))
        self.bind("<FocusOut>", lambda _e: self._set_focus(False))
        self.bind("<Return>", lambda _e: self._invoke())
        self.bind("<space>", lambda _e: self._invoke())
        self._draw()

    def _measure(self):
        text_w = self._font.measure(self._text)
        line_h = self._font.metrics("linespace")
        width = max(self._min_width, text_w + self._pad_x * 2)
        height = max(28, line_h + self._pad_y * 2)
        return width, height

    def set_theme(self, theme, *, background=None):
        self._theme = theme
        super().configure(background=background or theme["bg"])
        self._draw()

    def configure(self, cnf=None, **kw):
        text = kw.pop("text", None)
        state = kw.pop("state", None)
        if text is not None:
            self._text = text
        if state is not None:
            self._state = state
            if state == "disabled":
                self._hovered = False
                self._pressed = False
            super().configure(cursor="" if state == "disabled" else "hand2")
        if kw or cnf:
            super().configure(cnf, **kw)
        if text is not None:
            width, height = self._measure()
            super().configure(width=width, height=height)
        if text is not None or state is not None:
            self._draw()

    config = configure

    def _on_enter(self, _event):
        if self._state != "disabled":
            self._hovered = True
            self._draw()

    def _on_leave(self, _event):
        self._hovered = False
        self._pressed = False
        self._draw()

    def _on_press(self, _event):
        if self._state != "disabled":
            self._pressed = True
            self._draw()

    def _on_release(self, event):
        was_pressed = self._pressed
        self._pressed = False
        self._draw()
        if was_pressed and self._state != "disabled":
            if 0 <= event.x <= self.winfo_width() and 0 <= event.y <= self.winfo_height():
                self._invoke()

    def _set_focus(self, focused):
        self._focused = focused
        self._draw()

    def _invoke(self):
        if self._state != "disabled" and self._command is not None:
            self._command()

    def _palette(self):
        t = self._theme
        if self._variant == "primary":
            if self._state == "disabled":
                return t["primary_disabled"], t["primary_disabled"], t["primary_fg"]
            if self._pressed:
                return t["primary_active"], t["primary_active"], t["primary_fg"]
            if self._hovered:
                return t["primary_hover"], t["primary_hover"], t["primary_fg"]
            return t["primary"], t["primary"], t["primary_fg"]
        if self._state == "disabled":
            return t["sec_disabled_bg"], t["border"], t["muted"]
        if self._pressed:
            return t["sec_active"], t["muted"], t["sec_fg"]
        if self._hovered:
            return t["sec_hover"], t["muted"], t["sec_fg"]
        return t["sec_bg"], t["sec_border"], t["sec_fg"]

    def _draw(self):
        self.delete("all")
        w = max(self.winfo_width(), self._measure()[0])
        h = max(self.winfo_height(), self._measure()[1])
        fill, border, fg = self._palette()
        if self._focused and self._state != "disabled":
            draw_rounded_rect(self, 1, 1, w - 1, h - 1, 9, fill="", outline=self._theme["focus_ring"], width=2)
        draw_rounded_rect(self, 2, 2, w - 2, h - 2, 7, fill=fill, outline=border, width=1)
        self.create_text(w / 2, h / 2, text=self._text, fill=fg, font=self._font)


class StatusPill(tk.Canvas):
    """Compact rounded status badge with a colored indicator dot."""

    def __init__(self, parent, text, dot_color, text_color, fill_color, *, background=None):
        self._font = font.Font(root=parent, font=ui_font(8, "bold"))
        text_w = self._font.measure(text)
        line_h = self._font.metrics("linespace")
        width = text_w + 22
        height = max(20, line_h + 5)
        super().__init__(parent, width=width, height=height, background=background or CARD,
                         highlightthickness=0, borderwidth=0)
        draw_rounded_rect(self, 1, 1, width - 1, height - 1, height / 2, fill=fill_color, outline="")
        dot_r = 2.5
        dot_x = 9
        dot_y = height / 2
        self.create_oval(dot_x - dot_r, dot_y - dot_r, dot_x + dot_r, dot_y + dot_r,
                         fill=dot_color, outline="")
        self.create_text(dot_x + 6, height / 2, text=text, anchor="w", fill=text_color, font=self._font)


class ProviderBadge(tk.Canvas):
    """Rounded vector monogram badge for a provider tile."""

    def __init__(self, parent, monogram, tint, accent, *, size=26, background=None):
        super().__init__(parent, width=size, height=size, background=background or CARD,
                         highlightthickness=0, borderwidth=0)
        draw_rounded_rect(self, 1, 1, size - 1, size - 1, 7, fill=tint, outline="")
        self.create_text(size / 2, size / 2, text=monogram, fill=accent, font=ui_font(10, "bold"))


class RoundedCard(tk.Canvas):
    """Elevated Bento card with true rounded corners, hairline border, and top accent."""

    def __init__(self, parent, theme, accent):
        super().__init__(parent, width=1, height=1, background=theme["bg"], highlightthickness=0, borderwidth=0)
        self.theme = theme
        self.accent = accent
        self._last_w = 0
        self._last_h = 0
        self.body = tk.Frame(self, background=theme["card"], padx=14, pady=10)
        self._window_id = self.create_window(2, 6, anchor="nw", window=self.body)
        self.body.bind("<Configure>", self._on_body_configure)
        self.bind("<Configure>", self._on_canvas_configure)

    def sync_height(self, card_width: int | None = None) -> int:
        if not self.winfo_exists() or not self.body.winfo_exists():
            return self._last_h
        if card_width is not None and card_width > 12:
            self._last_w = card_width
            self.itemconfigure(self._window_id, width=card_width - 5)
        self.body.update_idletasks()
        if not self.winfo_exists() or not self.body.winfo_exists():
            return self._last_h
        req_h = max(60, self.body.winfo_reqheight() + 10)
        if req_h != self._last_h:
            self._last_h = req_h
            self.configure(height=req_h)
        self._redraw()
        return req_h

    def _on_body_configure(self, _event):
        self.sync_height()

    def _on_canvas_configure(self, event):
        w = event.width
        if w > 12 and w != self._last_w:
            self._last_w = w
            self.itemconfigure(self._window_id, width=w - 5)
            self._redraw()

    def _redraw(self):
        w = max(self.winfo_width(), self._last_w, self.body.winfo_reqwidth() + 5, 40)
        h = max(self.winfo_height(), self._last_h, 40)
        t = self.theme
        self.delete("bg_layer")
        draw_rounded_rect(self, 2, 3, w - 1, h - 1, 12, fill=t["shadow"], outline="", tags="bg_layer")
        draw_rounded_rect(self, 1, 1, w - 3, h - 3, 12, fill=t["card"], outline=t["border"],
                          width=1, tags="bg_layer")
        draw_rounded_rect(self, 14, 2, max(22, w - 16), 5, 2, fill=self.accent, outline="", tags="bg_layer")


class UsageMeter(tk.Canvas):
    """Sleek 8px rounded usage bar with threshold-aware and provider-tinted fills."""

    def __init__(self, parent, used, accent_color, theme):
        super().__init__(parent, height=8, borderwidth=0, highlightthickness=0, background=theme["card"])
        self.used = max(0.0, min(100.0, used))
        self.accent_color = accent_color
        self.theme = theme
        self.bind("<Configure>", self.draw)

    def draw(self, event):
        self.delete("all")
        width = max(8, event.width)
        self.rounded_bar(width, self.theme["track"])
        if self.used > 0:
            tone = (
                self.theme["danger"] if self.used >= 95
                else self.theme["warning"] if self.used >= 80
                else self.accent_color
            )
            self.rounded_bar(max(8, width * self.used / 100), tone)

    def rounded_bar(self, width, color):
        height = 8
        diameter = min(height, width)
        self.create_oval(0, 0, diameter, height, fill=color, outline="")
        if width > diameter:
            self.create_rectangle(diameter / 2, 0, width - diameter / 2, height, fill=color, outline="")
        self.create_oval(width - diameter, 0, width, height, fill=color, outline="")


class QuotaDashboard:
    def __init__(self, root, refresh, edit_alerts, group_windows, refresh_minutes,
                 open_accounts=None, sign_in=None, initial_theme="light", on_theme_change=None):
        self.root = root
        self.group_windows = group_windows
        self.refresh_minutes = refresh_minutes
        self.open_accounts = open_accounts
        self.sign_in = sign_in
        self.on_theme_change = on_theme_change
        self.theme_name = initial_theme if initial_theme in THEMES else "light"
        self.theme = apply_theme(root, self.theme_name)
        self.status = tk.StringVar(value="Checking subscriptions…")
        self.readings = {}
        self.cached = {}
        self.cards = []
        self.wide = True
        self._fitted = False
        self._rendering = False

        provider_font = font.Font(root=root, font=ui_font(11, "bold"))
        badge_font = font.Font(root=root, font=ui_font(8, "bold"))
        tile_width = provider_font.measure("Antigravity · Claude / GPT") + badge_font.measure("Unavailable") + 76
        self.column_breakpoint = max(560, 2 * tile_width + 12)

        t = self.theme
        self.header = tk.Frame(root, background=t["bg"])
        self.header.pack(fill="x", padx=16, pady=(12, 9))
        self.header.columnconfigure(0, weight=1)
        self.identity = tk.Frame(self.header, background=t["bg"])
        self.identity.grid(row=0, column=0, sticky="w")

        self.brand = tk.Canvas(self.identity, width=28, height=28, background=t["bg"], highlightthickness=0)
        self.brand.pack(side="left", padx=(0, 9))
        draw_rounded_rect(self.brand, 1, 1, 27, 27, 8, fill=t["brand_bg"], outline="")
        for x, height, color in [(8, 7, "#818CF8"), (14, 11, "#38BDF8"), (20, 15, "#FFFFFF")]:
            self.brand.create_line(x, 21, x, 21 - height, width=3, fill=color, capstyle="round")

        self.title_label = label(self.identity, "Agent Quotas", size=13, bold=True,
                                 color=t["ink"], background=t["bg"])
        self.title_label.pack(side="left")

        self.actions = tk.Frame(self.header, background=t["bg"])
        self.actions.grid(row=0, column=1, sticky="e")
        refresh_font = font.Font(root=root, font=ui_font(9, "bold"))
        refresh_min_w = max(refresh_font.measure("Refresh"), refresh_font.measure("Checking…")) + 22
        self.refresh_button = PillButton(self.actions, "Refresh", refresh, variant="primary",
                                         min_width=refresh_min_w, background=t["bg"], theme=t)
        self.refresh_button.pack(side="right")
        self.alerts_button = PillButton(self.actions, "Alerts", edit_alerts, variant="secondary",
                                        background=t["bg"], theme=t)
        self.alerts_button.pack(side="right", padx=(0, 6))
        self.accounts_button = None
        if open_accounts is not None:
            self.accounts_button = PillButton(self.actions, "Accounts", open_accounts, variant="secondary",
                                              background=t["bg"], theme=t)
            self.accounts_button.pack(side="right", padx=(0, 6))
        self.theme_button = PillButton(
            self.actions,
            "Dark" if self.theme_name == "light" else "Light",
            self.toggle_theme,
            variant="secondary",
            background=t["bg"],
            theme=t,
        )
        self.theme_button.pack(side="right", padx=(0, 6))

        def arrange_header(event):
            needed = self.identity.winfo_reqwidth() + self.actions.winfo_reqwidth() + 14
            split = event.width < needed
            self.actions.grid_configure(row=1 if split else 0, column=0 if split else 1,
                                        pady=(8, 0) if split else 0, sticky="w" if split else "e")

        self.header.bind("<Configure>", arrange_header)

        self.footer_wrap = tk.Frame(root, background=t["bg"])
        self.footer_wrap.pack(side="bottom", fill="x")
        self.footer_rule = tk.Frame(self.footer_wrap, height=1, background=t["border"])
        self.footer_rule.pack(fill="x", padx=16)
        self.footer = tk.Frame(self.footer_wrap, background=t["bg"])
        self.footer.pack(fill="x", padx=16, pady=(6, 8))
        pinned = tk.BooleanVar(master=root)
        ttk.Checkbutton(self.footer, text="Always on top", variable=pinned, style="Dashboard.TCheckbutton",
                        command=lambda: root.attributes("-topmost", pinned.get())).pack(side="right", padx=(8, 0))
        self.status_label = label(self.footer, textvariable=self.status, size=8, color=t["secondary"],
                                  background=t["bg"], justify="left", anchor="w")
        self.status_label.pack(side="left", fill="x", expand=True)
        wrap_to_width(self.status_label)

        self.viewport = tk.Frame(root, background=t["bg"])
        self.viewport.pack(fill="both", expand=True, padx=(16, 8), pady=(0, 6))
        self.canvas = tk.Canvas(self.viewport, background=t["bg"], highlightthickness=1,
                                highlightbackground=t["bg"], highlightcolor=t["focus_ring"], takefocus=True)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.rail = tk.Frame(self.viewport, width=8, background=t["bg"])
        self.rail.pack(side="right", fill="y", padx=(2, 0))
        scrollbar = ttk.Scrollbar(self.rail, orient="vertical", command=self.canvas.yview,
                                  style="Dashboard.Vertical.TScrollbar")

        def update_scrollbar(first, last):
            scrollbar.set(first, last)
            if float(first) > 0 or float(last) < 1:
                scrollbar.place(relwidth=1, relheight=1)
            else:
                scrollbar.place_forget()

        self.canvas.configure(yscrollcommand=update_scrollbar)
        self.grid = tk.Frame(self.canvas, background=t["bg"])
        self.container = self.canvas.create_window(0, 0, anchor="nw", window=self.grid)
        self.grid.bind("<Configure>", self.update_scroll_region)
        self.canvas.bind("<Configure>", self.resize)
        self.canvas.bind("<Up>", lambda _event: self.canvas.yview_scroll(-1, "units"))
        self.canvas.bind("<Down>", lambda _event: self.canvas.yview_scroll(1, "units"))
        self.canvas.bind("<Prior>", lambda _event: self.canvas.yview_scroll(-1, "pages"))
        self.canvas.bind("<Next>", lambda _event: self.canvas.yview_scroll(1, "pages"))
        root.bind("<MouseWheel>", self.scroll, add="+")
        root.bind("<Button-4>", self.scroll_linux_up, add="+")
        root.bind("<Button-5>", self.scroll_linux_down, add="+")
        self.render()

    def toggle_theme(self):
        next_theme = "dark" if self.theme_name == "light" else "light"
        self.set_theme(next_theme)
        if self.on_theme_change is not None:
            self.on_theme_change(next_theme)

    def set_theme(self, theme_name):
        self.theme_name = theme_name if theme_name in THEMES else "light"
        self.theme = apply_theme(self.root, self.theme_name)
        t = self.theme
        for widget in (self.header, self.identity, self.actions, self.footer_wrap,
                       self.footer, self.viewport, self.rail, self.grid):
            widget.configure(background=t["bg"])
        self.brand.configure(background=t["bg"])
        self.title_label.configure(background=t["bg"], foreground=t["ink"])
        self.footer_rule.configure(background=t["border"])
        self.status_label.configure(background=t["bg"], foreground=t["secondary"])
        self.canvas.configure(background=t["bg"], highlightbackground=t["bg"], highlightcolor=t["focus_ring"])
        for btn in (self.refresh_button, self.alerts_button, self.accounts_button, self.theme_button):
            if btn is not None:
                btn.set_theme(t, background=t["bg"])
        self.theme_button.configure(text="Dark" if self.theme_name == "light" else "Light")
        self.render()

    def update_scroll_region(self, _event=None):
        self.canvas.configure(scrollregion=self.canvas.bbox(self.container))

    def resize(self, event):
        self.canvas.itemconfigure(self.container, width=event.width - 2)
        if not self._rendering:
            wide = event.width >= self.column_breakpoint
            if self.wide != wide:
                self.wide = wide
                self.render()
        self.update_scroll_region()

    def _owns_scroll_target(self, widget):
        target = str(widget)
        return target == str(self.canvas) or target.startswith(str(self.canvas) + ".")

    def scroll(self, event):
        if self._owns_scroll_target(event.widget) and event.delta:
            step = -int(event.delta / 120) if abs(event.delta) >= 120 else (-1 if event.delta > 0 else 1)
            self.canvas.yview_scroll(step, "units")

    def scroll_linux_up(self, event):
        if self._owns_scroll_target(event.widget):
            self.canvas.yview_scroll(-1, "units")

    def scroll_linux_down(self, event):
        if self._owns_scroll_target(event.widget):
            self.canvas.yview_scroll(1, "units")

    def checking(self):
        self.status.set("Refreshing subscriptions…" if self.readings else "Checking subscriptions…")
        self.refresh_button.configure(state="disabled", text="Checking…")

    def _fit_if_needed(self):
        if not self._fitted:
            self.fit_to_content()

    def update(self, readings, cached, problems):
        self.readings = {reading.source: reading for reading in readings}
        self.cached = cached
        if problems:
            text = "  ·  ".join(problems)
        elif readings:
            last = max(reading.checked_at for reading in readings).astimezone().strftime("%H:%M")
            text = f"Checked {last}  ·  every {self.refresh_minutes} min"
        else:
            text = f"Auto-refreshes every {self.refresh_minutes} min"
        self.status.set(text)
        self.refresh_button.configure(state="normal", text="Refresh")
        self.render()
        if not self._fitted and self.readings:
            self.root.after_idle(self._fit_if_needed)

    def fit_to_content(self):
        """Auto-size the window once so all 4 Bento panels fit without vertical scrolling."""
        try:
            if not self.root.winfo_exists():
                return
            if not self.wide:
                self.wide = True
                self.render()
            self.root.update_idletasks()
            target_w = max(760, self.column_breakpoint + 64, self.header.winfo_reqwidth() + 40)
            max_w = max(480, int(self.root.winfo_screenwidth() * 0.92))
            final_w = min(target_w, max_w)
            inner_w = max(200, final_w - 34)
            self.canvas.itemconfigure(self.container, width=inner_w)
            card_w = max(200, (inner_w - 10) // 2)
            row_heights: dict[int, int] = {}
            for card in self.cards:
                grid_info = card.grid_info()
                row_idx = int(grid_info.get("row", 0))
                col_span = int(grid_info.get("columnspan", 1))
                tile_w = max(200, inner_w - 2) if col_span > 1 else card_w
                card_h = card.sync_height(tile_w) if hasattr(card, "sync_height") else card.winfo_reqheight()
                if card_h > row_heights.get(row_idx, 0):
                    row_heights[row_idx] = card_h
            self.root.update_idletasks()
            rows_h = sum(
                h + (12 if row_idx > 0 else 2)
                for row_idx, h in sorted(row_heights.items())
            )
            grid_h = self.grid.winfo_reqheight()
            content_h = rows_h if rows_h > 0 else grid_h
            header_h = self.header.winfo_reqheight() + 21
            footer_h = self.footer_wrap.winfo_reqheight() + 6
            target_h = header_h + content_h + footer_h + 10
            max_h = max(420, int(self.root.winfo_screenheight() * 0.88))
            final_h = min(max(target_h, 300), max_h)
            self.root.geometry(f"{final_w}x{final_h}")
            self.update_scroll_region()
            if self.readings:
                self._fitted = True
        except tk.TclError:
            pass

    def _tile_specs(self):
        tiles = []
        provider_styles = self.theme["providers"]
        for source in PROVIDERS:
            initial, tint, accent, bar_color = provider_styles[source]
            reading = self.readings.get(source)
            data = self.cached.get(source) if (reading and reading.error) else reading
            groups = self.group_windows(data) if data else {}
            if source == "Google Antigravity" and data and len(groups) >= 2:
                for group_name, windows in groups.items():
                    title = AGY_TILE_TITLES.get(group_name, f"Antigravity · {group_name}")
                    tiles.append((source, title, initial, tint, accent, bar_color, reading, data, windows, False))
            else:
                windows = [item for group_windows in groups.values() for item in group_windows]
                span_two = source == "Google Antigravity"
                tiles.append((source, source, initial, tint, accent, bar_color, reading, data, windows, span_two))
        return tiles

    def render(self):
        if self._rendering:
            return
        self._rendering = True
        try:
            for card in self.cards:
                card.destroy()
            self.cards.clear()
            self.grid.columnconfigure(0, weight=1, uniform="provider")
            self.grid.columnconfigure(1, weight=int(bool(self.wide)), uniform="provider" if self.wide else "")
            tiles = self._tile_specs()
            canvas_w = self.canvas.winfo_width()
            if canvas_w < 100:
                canvas_w = max(760, self.column_breakpoint + 64) - 34
            placed: list[tuple[object, int]] = []
            row = 0
            col = 0
            for index, spec in enumerate(tiles):
                tile = self.make_tile(*spec)
                self.cards.append(tile)
                span_two = spec[9]
                if self.wide:
                    if span_two:
                        if col != 0:
                            row += 1
                            col = 0
                        tile.grid(row=row, column=0, columnspan=2, sticky="ew",
                                  pady=(10 if row else 0, 2))
                        row += 1
                        tile_w = max(200, canvas_w - 2)
                    else:
                        padx = (0, 5) if col == 0 else (5, 0)
                        pady = (10 if row else 0, 2)
                        tile.grid(row=row, column=col, sticky="nsew", padx=padx, pady=pady)
                        col += 1
                        if col == 2:
                            row += 1
                            col = 0
                        tile_w = max(200, (canvas_w - 10) // 2)
                else:
                    tile.grid(row=index, column=0, sticky="ew",
                              pady=(8 if index else 0, 2 if index == len(tiles) - 1 else 0))
                    tile_w = max(200, canvas_w - 2)
                placed.append((tile, tile_w))
            for tile, tile_w in placed:
                if hasattr(tile, "sync_height"):
                    tile.sync_height(tile_w)
            self.update_scroll_region()
        finally:
            self._rendering = False

    def _trigger_sign_in(self, source):
        if self.open_accounts is not None:
            self.open_accounts(source)
        elif self.sign_in is not None:
            try:
                self.status.set(self.sign_in(source))
            except Exception as error:
                self.status.set(str(error))

    def make_tile(self, source, title_text, initial, tint, accent, bar_color,
                  reading, data, windows, _span_two):
        t = self.theme
        shell = RoundedCard(self.grid, t, accent)
        inner = shell.body

        header = tk.Frame(inner, background=t["card"])
        header.pack(fill="x")
        header.columnconfigure(1, weight=1)
        ProviderBadge(header, initial, tint, accent, background=t["card"]).grid(row=0, column=0)
        title = label(header, title_text, size=11, bold=True, theme=t, anchor="w", justify="left")
        title.grid(row=0, column=1, sticky="ew", padx=(8, 6))
        wrap_to_width(title)

        if reading is None:
            badge_text, dot, text_color, fill = "Checking", t["secondary"], t["secondary"], t["track"]
        elif reading.error:
            if data:
                badge_text, dot, text_color, fill = "Stale", t["warning"], t["warning_text"], t["warning_bg"]
            else:
                badge_text, dot, text_color, fill = "Unavailable", t["danger"], t["danger_text"], t["danger_bg"]
        else:
            badge_text, dot, text_color, fill = "Updated", t["success"], t["success_text"], t["success_bg"]
        StatusPill(header, badge_text, dot, text_color, fill, background=t["card"]).grid(row=0, column=2)

        tk.Frame(inner, height=1, background=t["divider"]).pack(fill="x", pady=(8, 0))

        if reading and reading.error:
            if data:
                last = data.checked_at.astimezone().strftime("%H:%M")
                message = f"Cached {last}  ·  {reading.error}"
            else:
                message = reading.error
            error = label(inner, message, size=8, color=text_color, theme=t, justify="left", anchor="w")
            error.pack(fill="x", pady=(7, 0))
            wrap_to_width(error)
            if not data and (self.open_accounts is not None or self.sign_in is not None):
                btn_row = tk.Frame(inner, background=t["card"])
                btn_row.pack(fill="x", pady=(6, 0))
                PillButton(btn_row, "Sign in", lambda s=source: self._trigger_sign_in(s),
                           variant="secondary", background=t["card"], pad_x=10, pad_y=3,
                           font_size=8, theme=t).pack(side="left")

        if windows:
            today = datetime.now().astimezone().date()
            for idx, (win_label, window) in enumerate(windows):
                if idx > 0:
                    tk.Frame(inner, height=1, background=t["divider"]).pack(fill="x", pady=(8, 6))
                self.show_metric(inner, win_label, window, today, bar_color, top_pad=8 if idx == 0 else 0)
        elif data:
            label(inner, "No quota windows available", size=8, color=t["secondary"], theme=t).pack(
                anchor="w", pady=(8, 0)
            )
        elif reading is None:
            label(inner, "Waiting for reading…", size=8, color=t["secondary"], theme=t).pack(
                anchor="w", pady=(8, 0)
            )
        return shell

    def show_metric(self, parent, title, window, today, bar_color, *, top_pad=0):
        t = self.theme
        metric = tk.Frame(parent, background=t["card"])
        metric.pack(fill="x", pady=(top_pad, 0))
        row = tk.Frame(metric, background=t["card"])
        row.pack(fill="x")
        used = window.used_percent
        if used >= 95:
            tone, pill_bg = t["danger_text"], t["danger_bg"]
        elif used >= 80:
            tone, pill_bg = t["warning_text"], t["warning_bg"]
        else:
            tone, pill_bg = t["ink"], t["card"]
        amount = tk.Frame(row, background=pill_bg, padx=5 if pill_bg != t["card"] else 0,
                          pady=1 if pill_bg != t["card"] else 0)
        amount.pack(side="right", anchor="s")
        label(amount, f"{used:g}%", size=14, bold=True, color=tone, background=pill_bg, theme=t).pack(side="left")
        label(amount, "used", size=8, color=tone if pill_bg != t["card"] else t["secondary"],
              background=pill_bg, theme=t).pack(side="left", pady=(4, 0), padx=(3, 0))
        title_label = label(row, title, size=9, bold=True, color=t["body"], theme=t, anchor="w", justify="left")
        title_label.pack(side="left", fill="x", expand=True, padx=(0, 6))
        wrap_to_width(title_label)
        UsageMeter(metric, used, bar_color, t).pack(fill="x", pady=(4, 3))
        reset = label(metric, f"Resets  ·  {reset_description(window, today)}",
                      size=8, color=t["secondary"], theme=t, anchor="w", justify="left")
        reset.pack(fill="x")
        wrap_to_width(reset)
