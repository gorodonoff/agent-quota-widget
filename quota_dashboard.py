"""Tkinter presentation for the Windows quota dashboard."""

from datetime import datetime, timedelta
import tkinter as tk
from tkinter import font, ttk


BACKGROUND = "#EEF2F8"
CARD = "#FFFFFF"
BORDER = "#D9E1ED"
INK = "#17233D"
SECONDARY = "#455570"
TRACK = "#E8EDF5"
BLUE = "#325BDB"
NAVY = "#213B83"
WARNING = "#A65B09"
DANGER = "#B22946"
PROVIDERS = (
    ("Codex", "C", "#E9EEFF", "#264CB6"),
    ("Claude Code", "A", "#FFEDE5", "#9D482B"),
    ("Google Antigravity", "G", "#E3F5F0", "#196752"),
)


def ui_font(size=10, weight="normal"):
    return "Segoe UI", size, weight


def apply_theme(root):
    root.configure(background=BACKGROUND)
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure("Action.TButton", font=ui_font(10, "bold"), padding=(14, 8),
                    foreground=INK, background=CARD, bordercolor=BORDER)
    style.map("Action.TButton", background=[("active", "#E3EAF9")],
              bordercolor=[("focus", BLUE)], foreground=[("disabled", SECONDARY)])
    style.configure("Primary.Action.TButton", foreground=CARD, background=NAVY, bordercolor=NAVY)
    style.map("Primary.Action.TButton", background=[("disabled", "#566584"), ("active", "#304FAB")],
              foreground=[("disabled", CARD)], bordercolor=[("focus", BLUE)])
    style.configure("Dashboard.TCheckbutton", font=ui_font(10), background=BACKGROUND, foreground=INK)
    style.map("Dashboard.TCheckbutton", background=[("active", BACKGROUND)])
    style.layout("Dashboard.Vertical.TScrollbar", [
        ("Vertical.Scrollbar.trough", {"children": [
            ("Vertical.Scrollbar.thumb", {"expand": "1", "sticky": "nswe"}),
        ], "sticky": "ns"}),
    ])
    style.configure("Dashboard.Vertical.TScrollbar", troughcolor=BACKGROUND, background="#C4D0E3",
                    bordercolor=BACKGROUND, lightcolor="#C4D0E3", darkcolor="#C4D0E3", width=9)
    style.configure("Settings.TFrame", background=BACKGROUND)
    style.configure("Settings.TLabel", background=BACKGROUND, foreground=INK, font=ui_font())
    style.configure("Heading.Settings.TLabel", font=ui_font(20, "bold"))
    style.configure("Muted.Settings.TLabel", foreground=SECONDARY)


def label(parent, text="", *, size=10, bold=False, color=INK, background=CARD, **kwargs):
    return tk.Label(parent, text=text, background=background, foreground=color,
                    font=ui_font(size, "bold" if bold else "normal"),
                    borderwidth=0, padx=0, pady=0, **kwargs)


def wrap_to_width(widget):
    widget.bind("<Configure>", lambda event: widget.configure(wraplength=event.width))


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


class UsageMeter(tk.Canvas):
    def __init__(self, parent, used):
        super().__init__(parent, height=8, borderwidth=0, highlightthickness=0, background=CARD)
        self.used = used
        self.bind("<Configure>", self.draw)

    def draw(self, event):
        self.delete("all")
        width = event.width
        self.rounded_bar(width, TRACK)
        if self.used > 0:
            tone = DANGER if self.used >= 95 else WARNING if self.used >= 80 else BLUE
            self.rounded_bar(max(2, width * self.used / 100), tone)

    def rounded_bar(self, width, color):
        diameter = min(8, width)
        self.create_oval(0, 0, diameter, 8, fill=color, outline="")
        self.create_rectangle(diameter / 2, 0, width - diameter / 2, 8, fill=color, outline="")
        self.create_oval(width - diameter, 0, width, 8, fill=color, outline="")


class QuotaDashboard:
    def __init__(self, root, refresh, edit_alerts, group_windows, refresh_minutes):
        self.root = root
        self.group_windows = group_windows
        self.refresh_minutes = refresh_minutes
        self.status = tk.StringVar(value="Checking subscriptions…")
        self.readings = {}
        self.cached = {}
        self.cards = []
        self.wide = None
        apply_theme(root)
        provider_font = font.Font(root=root, font=ui_font(14, "bold"))
        badge_font = font.Font(root=root, font=ui_font(9, "bold"))
        card_width = provider_font.measure("Claude Code") + badge_font.measure("Unavailable") + 100
        self.column_breakpoint = max(720, 2 * card_width + 14)

        header = tk.Frame(root, background=BACKGROUND)
        header.pack(fill="x", padx=24, pady=(20, 17))
        header.columnconfigure(0, weight=1)
        identity = tk.Frame(header, background=BACKGROUND)
        identity.grid(row=0, column=0, sticky="w")
        brand = tk.Canvas(identity, width=48, height=48, background=BACKGROUND, highlightthickness=0)
        brand.pack(side="left", padx=(0, 11))
        brand.create_polygon(10, 0, 38, 0, 48, 10, 48, 38, 38, 48, 10, 48, 0, 38, 0, 10,
                             fill=NAVY)
        for x, height, color in [(13, 9, "#91ACFF"), (22, 16, "#BED0FF"), (31, 24, "#FFFFFF")]:
            brand.create_line(x, 35, x, 35 - height, width=4, fill=color, capstyle="round")
        title = tk.Frame(identity, background=BACKGROUND)
        title.pack(side="left", fill="x", expand=True)
        label(title, "Agent Quotas", size=22, bold=True, background=BACKGROUND).pack(anchor="w")
        label(title, "Subscription usage and reset times", color=SECONDARY,
              background=BACKGROUND).pack(anchor="w", pady=(1, 0))

        actions = tk.Frame(header, background=BACKGROUND)
        actions.grid(row=0, column=1, sticky="e")
        self.refresh_button = ttk.Button(actions, text="Refresh", command=refresh, width=11,
                                         style="Primary.Action.TButton")
        self.refresh_button.pack(side="right")
        ttk.Button(actions, text="Alerts…", command=edit_alerts, style="Action.TButton").pack(
            side="right", padx=(0, 8)
        )

        def arrange_header(event):
            needed = identity.winfo_reqwidth() + actions.winfo_reqwidth() + 16
            split = event.width < needed
            actions.grid_configure(row=1 if split else 0, column=0 if split else 1,
                                   pady=(10, 0) if split else 0)

        header.bind("<Configure>", arrange_header)

        footer = tk.Frame(root, background=BACKGROUND)
        footer.pack(side="bottom", fill="x", padx=24, pady=(11, 12))
        pinned = tk.BooleanVar(master=root)
        ttk.Checkbutton(footer, text="Always on top", variable=pinned, style="Dashboard.TCheckbutton",
                        command=lambda: root.attributes("-topmost", pinned.get())).pack(side="right", padx=(8, 0))
        status = label(footer, textvariable=self.status, color=SECONDARY, background=BACKGROUND,
                       justify="left", anchor="w")
        status.pack(side="left", fill="x", expand=True)
        wrap_to_width(status)

        viewport = tk.Frame(root, background=BACKGROUND)
        viewport.pack(fill="both", expand=True, padx=(24, 14))
        self.canvas = tk.Canvas(viewport, background=BACKGROUND, highlightthickness=1,
                                highlightbackground=BACKGROUND, highlightcolor=BLUE, takefocus=True)
        self.canvas.pack(side="left", fill="both", expand=True)
        rail = tk.Frame(viewport, width=10, background=BACKGROUND)
        rail.pack(side="right", fill="y", padx=(2, 0))
        scrollbar = ttk.Scrollbar(rail, orient="vertical", command=self.canvas.yview,
                                  style="Dashboard.Vertical.TScrollbar")

        def update_scrollbar(first, last):
            scrollbar.set(first, last)
            if float(first) > 0 or float(last) < 1:
                scrollbar.place(relwidth=1, relheight=1)
            else:
                scrollbar.place_forget()

        self.canvas.configure(yscrollcommand=update_scrollbar)
        self.grid = tk.Frame(self.canvas, background=BACKGROUND)
        self.container = self.canvas.create_window(0, 0, anchor="nw", window=self.grid)
        self.grid.bind("<Configure>", self.update_scroll_region)
        self.canvas.bind("<Configure>", self.resize)
        self.canvas.bind("<Up>", lambda _event: self.canvas.yview_scroll(-1, "units"))
        self.canvas.bind("<Down>", lambda _event: self.canvas.yview_scroll(1, "units"))
        self.canvas.bind("<Prior>", lambda _event: self.canvas.yview_scroll(-1, "pages"))
        self.canvas.bind("<Next>", lambda _event: self.canvas.yview_scroll(1, "pages"))
        root.bind("<MouseWheel>", self.scroll, add="+")
        self.render()

    def update_scroll_region(self, _event=None):
        self.canvas.configure(scrollregion=self.canvas.bbox(self.container))

    def resize(self, event):
        self.canvas.itemconfigure(self.container, width=event.width - 2)
        wide = event.width >= self.column_breakpoint
        if self.wide != wide:
            self.wide = wide
            self.render()
        self.update_scroll_region()

    def scroll(self, event):
        target = str(event.widget)
        if target == str(self.canvas) or target.startswith(str(self.canvas) + "."):
            self.canvas.yview_scroll(-int(event.delta / 120), "units")

    def checking(self):
        self.status.set("Checking subscriptions…")
        self.refresh_button.configure(state="disabled", text="Checking…")

    def update(self, readings, cached, problems):
        self.readings = {reading.source: reading for reading in readings}
        self.cached = cached
        if problems:
            text = " · ".join(problems)
        elif readings:
            last = max(reading.checked_at for reading in readings).astimezone().strftime("%H:%M")
            text = f"Last checked {last}  ·  Refreshes every {self.refresh_minutes} min"
        else:
            text = f"Refreshes every {self.refresh_minutes} min"
        self.status.set(text)
        self.refresh_button.configure(state="normal", text="Refresh")
        self.render()

    def render(self):
        for card in self.cards:
            card.destroy()
        self.cards.clear()
        self.grid.columnconfigure(0, weight=1, uniform="provider")
        self.grid.columnconfigure(1, weight=int(bool(self.wide)), uniform="provider" if self.wide else "")
        for index, (source, initial, tint, accent) in enumerate(PROVIDERS):
            card = self.make_card(source, initial, tint, accent)
            self.cards.append(card)
            if self.wide:
                if index < 2:
                    card.grid(row=0, column=index, sticky="nsew", padx=(0, 7) if index == 0 else (7, 0))
                else:
                    card.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(14, 0))
            else:
                card.grid(row=index, column=0, sticky="ew", pady=(12 if index else 0, 0))

    def make_card(self, source, initial, tint, accent):
        card = tk.Frame(self.grid, background=CARD, highlightbackground=BORDER, highlightthickness=1)
        inner = tk.Frame(card, background=CARD, padx=17, pady=15)
        inner.pack(fill="both", expand=True)
        header = tk.Frame(inner, background=CARD)
        header.pack(fill="x")
        header.columnconfigure(1, weight=1)
        label(header, initial, size=13, bold=True, color=accent, background=tint, width=3).grid(
            row=0, column=0, ipady=4
        )
        title = label(header, source, size=14, bold=True, anchor="w", justify="left")
        title.grid(row=0, column=1, sticky="ew", padx=(9, 8))
        wrap_to_width(title)
        reading = self.readings.get(source)
        data = reading
        if reading is None:
            badge, shade, surface = "Checking", SECONDARY, TRACK
        elif reading.error:
            data = self.cached.get(source)
            badge, shade, surface = (
                ("Stale", WARNING, "#FFF2DF") if data else ("Unavailable", DANGER, "#FCE8ED")
            )
        else:
            badge, shade, surface = "Updated", "#1D6555", "#E3F5EF"
        label(header, badge, size=9, bold=True, color=shade, background=surface).grid(
            row=0, column=2, ipadx=7, ipady=3
        )

        if reading and reading.error:
            message = reading.error
            if data:
                last = data.checked_at.astimezone().strftime("%d %b, %H:%M")
                message = f"Last successful reading {last}  ·  {message}"
            error = label(inner, message, color=shade, justify="left", anchor="w")
            error.pack(fill="x", pady=(8, 0))
            wrap_to_width(error)
        if data:
            self.show_groups(inner, self.group_windows(data))
        elif reading is None:
            label(inner, "Waiting for the first reading", color=SECONDARY).pack(anchor="w", pady=(13, 0))
        return card

    def show_groups(self, parent, groups):
        if not groups:
            label(parent, "No quota windows available", color=SECONDARY).pack(anchor="w", pady=(13, 0))
            return
        body = tk.Frame(parent, background=CARD)
        body.pack(fill="x", pady=(10, 0))
        columns = 2 if self.wide and len(groups) > 1 else 1
        for column in range(columns):
            body.columnconfigure(column, weight=1, uniform="quota_group")
        today = datetime.now().astimezone().date()
        for index, (name, windows) in enumerate(groups.items()):
            row, column = divmod(index, columns)
            panel = tk.Frame(body, background=CARD)
            spacing = (12, 0) if column else (0, 12 if columns == 2 else 0)
            panel.grid(row=row, column=column, sticky="nsew", padx=spacing, pady=(12 if row else 0, 0))
            if name:
                heading = label(panel, name, size=11, bold=True, anchor="w", justify="left")
                heading.pack(fill="x")
                wrap_to_width(heading)
            for title, window in windows:
                self.show_metric(panel, title, window, today)

    def show_metric(self, parent, title, window, today):
        metric = tk.Frame(parent, background=CARD)
        metric.pack(fill="x", pady=(8, 0))
        row = tk.Frame(metric, background=CARD)
        row.pack(fill="x")
        used = window.used_percent
        tone = DANGER if used >= 95 else WARNING if used >= 80 else INK
        amount = tk.Frame(row, background=CARD)
        amount.pack(side="right", anchor="s")
        label(amount, f"{used:g}%", size=17, bold=True, color=tone).pack(side="left")
        label(amount, "used", size=9, color=SECONDARY).pack(side="left", pady=(5, 0), padx=(4, 0))
        title_label = label(row, title, size=10, bold=True, anchor="w", justify="left")
        title_label.pack(side="left", fill="x", expand=True, padx=(0, 6))
        wrap_to_width(title_label)
        UsageMeter(metric, used).pack(fill="x", pady=(2, 4))
        reset = label(metric, f"Resets  ·  {reset_description(window, today)}",
                      size=9, color=SECONDARY, anchor="w", justify="left")
        reset.pack(fill="x")
        wrap_to_width(reset)
