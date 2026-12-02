from __future__ import annotations
import calendar
import tkinter as tk
from tkinter import font as tkfont
import os
import sys
import threading
import traceback
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Optional

import customtkinter as ctk
from tkinter import messagebox


APP_NAME = "FrameDays"
WINDOW_TITLE = "FrameDays"
CALENDAR_TIMEZONE = "Asia/Kolkata"
OAUTH_SCOPE = ["https://www.googleapis.com/auth/calendar.events"]
FORMAT_PROMPT = (
    "Convert the schedule I provide into FrameDays events. Output only one code block "
    "with one event per line, no header, and exactly five pipe-separated fields in this order:\n"
    "Subject | YYYY-MM-DD | Start HH:MM | End HH:MM | Portions\n"
    "Use 24-hour time. The end must be later than the start on the same date. "
    'Fill all five fields. Use "General" if portions are not listed.'
)
COPY_PROMPT_HINT = "copies a prompt which will convert data into format that is acceptable for this app"
PLACEHOLDER = (
    "Subject | YY:MM:DAY | From HH:MIN | To HH:MM | Texts\n"
    "Example: Maths IA | 2026-12-15 | 09:00 | 12:00 | Chapters 1-4 Scary!"
)

PAGE = "#1b1b1f"
SURFACE = "#25262a"
FIELD = "#303237"
LINE = "#46484e"
INK = "#edf0f4"
MUTED = "#b9bec7"
BLUE = "#a8c7fa"
BLUE_INK = "#062e60"
UI_FONT = "Segoe UI Semibold"
# Each choice carries its preview colour and the Google Calendar event colour ID.
COLOUR_GROUPS = {
    "Primary colours": {
        "Red": ("#ff8181", "11"), "Light Blue": ("#85d5fc", "7"),
        "Green": ("#6bc695", "10"), "Yellow": ("#fbd75b", "5"),
        "Pale White": ("#f1f2ef", "8"),
    },
    "More colours": {
        "Lavender": ("#a4bdfc", "1"), "Sage": ("#7ae7bf", "2"),
        "Grape": ("#dbadff", "3"), "Flamingo": ("#ffb3b6", "4"),
        "Tangerine": ("#ffb878", "6"), "Blueberry": ("#87a5ff", "9"),
        "Default": (BLUE, None),
    },
}
COLOR_OPTIONS = {name: option for choices in COLOUR_GROUPS.values() for name, option in choices.items()}

REMINDER_OPTIONS = {
    "None": None,
    "15 mins": 15,
    "1 hour": 60,
    "3 hours": 180,
    "24 hours (1 day)": 1440,
    "2 days": 2880,
}


@dataclass(frozen=True)
class ExamTask:
    line_number: int
    subject: str
    date: str
    start_time: str
    end_time: str
    portions: str
    original_line: str


@dataclass
class SyncResult:
    synced_count: int
    total_count: int
    error: Optional[str] = None
    failed_line: Optional[int] = None


def application_directory() -> Path:
    """Return the directory containing the script or the packaged executable."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def resource_path(filename: str) -> Path:
    """Resolve bundled PyInstaller data first, then a file beside the app."""
    bundle_directory = getattr(sys, "_MEIPASS", None)
    if bundle_directory:
        bundled = Path(bundle_directory) / filename
        if bundled.exists():
            return bundled
    return application_directory() / filename


def data_directory() -> Path:
    """Use a writable per-user folder for the permanent history and OAuth token."""
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        folder = Path(local_app_data) / APP_NAME
    else:
        folder = Path.home() / ".framedays"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def validate_tasks(text: str) -> tuple[list[ExamTask], list[tuple[int, str]]]:
    tasks: list[ExamTask] = []
    errors: list[tuple[int, str]] = []

    for line_number, raw_line in enumerate(text.splitlines(), start=1):
        if not raw_line.strip():
            continue

        fields = [field.strip() for field in raw_line.split("|", 4)]
        if len(fields) != 5:
            errors.append((line_number, "expected 5 fields separated by |"))
            continue

        subject, date_text, start_text, end_text, portions = fields
        line_errors: list[str] = []
        if not subject:
            line_errors.append("subject is required")
        if not portions:
            line_errors.append("some texts are required")

        parsed_date = None
        try:
            parsed_date = datetime.strptime(date_text, "%Y-%m-%d")
            if parsed_date.strftime("%Y-%m-%d") != date_text:
                raise ValueError
        except ValueError:
            line_errors.append("date must use YYYY-MM-DD")

        parsed_start = None
        parsed_end = None
        try:
            parsed_start = datetime.strptime(start_text, "%H:%M")
            if parsed_start.strftime("%H:%M") != start_text:
                raise ValueError
        except ValueError:
            line_errors.append("start time must use HH:MM")

        try:
            parsed_end = datetime.strptime(end_text, "%H:%M")
            if parsed_end.strftime("%H:%M") != end_text:
                raise ValueError
        except ValueError:
            line_errors.append("end time must use HH:MM")

        if parsed_start is not None and parsed_end is not None and parsed_end <= parsed_start:
            line_errors.append("end time must be later than start time on the same day")

        if line_errors:
            errors.append((line_number, "; ".join(line_errors)))
            continue

        tasks.append(
            ExamTask(
                line_number=line_number,
                subject=subject,
                date=date_text,
                start_time=start_text,
                end_time=end_text,
                portions=portions,
                original_line=raw_line.strip(),
            )
        )

    return tasks, errors


def get_calendar_service():
    """Load or create the user's OAuth token and return a Calendar API client."""
    try:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
        from googleapiclient.discovery import build
    except ImportError as exc:
        raise RuntimeError(
            "Google Calendar libraries are missing. Install the packages listed below the app."
        ) from exc

    credentials_file = resource_path("credentials.json")
    token_file = data_directory() / "token.json"
    if not credentials_file.is_file():
        raise FileNotFoundError(
            "credentials.json was not found. Put your Google OAuth desktop credentials beside "
            "framedays.py (or include it when packaging the app)."
        )

    credentials = None
    if token_file.is_file():
        try:
            credentials = Credentials.from_authorized_user_file(str(token_file), OAUTH_SCOPE)
        except (ValueError, OSError):
            credentials = None

    if not credentials or not credentials.valid:
        if credentials and credentials.expired and credentials.refresh_token:
            try:
                credentials.refresh(Request())
            except Exception:
                credentials = None
        if not credentials or not credentials.valid:
            flow = InstalledAppFlow.from_client_secrets_file(str(credentials_file), OAUTH_SCOPE)
            credentials = flow.run_local_server(port=0)
        token_file.write_text(credentials.to_json(), encoding="utf-8")

    return build("calendar", "v3", credentials=credentials, cache_discovery=False)


def write_history(task: ExamTask, color_label: str, history_file: Path) -> None:
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with history_file.open("a", encoding="utf-8", newline="\n") as log_file:
        log_file.write(f"[{timestamp}] [{color_label}] {task.original_line}\n")
        log_file.flush()
        os.fsync(log_file.fileno())


class FrameDaysApp(ctk.CTk):
    def __init__(self) -> None:
        # Fixed dark mode needs no frequent system theme checks. Retain DPI
        # detection so moving the window between monitors still adjusts scaling.
        ctk.set_appearance_mode("dark")
        ctk.AppearanceModeTracker.update_loop_interval = 60_000
        ctk.ScalingTracker.update_loop_interval = 1000
        if sys.platform == "win32":
            from ctypes import windll
            windll.shell32.SetCurrentProcessExplicitAppUserModelID("FrameDays.Desktop")
        super().__init__()
        self.icon_path = resource_path("FrameDays.ico")
        from PIL import Image
        with Image.open(self.icon_path) as icon:
            self.app_mark = icon.convert("RGBA").resize((64, 64), Image.Resampling.LANCZOS)
        if sys.platform == "win32":
            self.iconbitmap(str(self.icon_path))
        ctk.set_default_color_theme("blue")

        self.title(WINDOW_TITLE)
        self.geometry("1160x790")
        self.minsize(920, 680)
        self.configure(fg_color=PAGE)
        self.protocol("WM_DELETE_WINDOW", self.quit_app)
        self.bind("<Unmap>", self._on_unmap)

        self.history_file = data_directory() / "history_log.txt"
        self.tray_icon = None
        self.busy = False
        self.placeholder_active = True
        self._build_ui()

    def _build_ui(self) -> None:
        self.month = date.today().replace(day=1)
        self.preview_by_date = {}
        self.first_draft_month = None
        self.preview_timer = None
        self.resize_timer = None
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.grid(row=0, column=0, sticky="ew", padx=24, pady=(14, 12))
        bar.grid_columnconfigure(2, weight=1)
        mark = ctk.CTkImage(dark_image=self.app_mark, size=(35, 35))
        ctk.CTkLabel(bar, text="", image=mark).grid(row=0, column=0, padx=(0, 10))
        self._label(bar, APP_NAME, 23).grid(row=0, column=1)
        self._button(bar, "History log", self.show_history, 94).grid(row=0, column=3, padx=4)
        self._button(bar, "Minimize to tray", self.minimize_to_tray, 121).grid(row=0, column=4)

        body = ctk.CTkFrame(self, fg_color="transparent")
        body.grid(row=1, column=0, sticky="nsew", padx=18, pady=(0, 8))
        body.grid_rowconfigure(0, weight=1)
        body.grid_columnconfigure(0, weight=1)
        planner = ctk.CTkFrame(body, fg_color=SURFACE, corner_radius=20)
        planner.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        planner.grid_columnconfigure(0, weight=1)
        planner.grid_rowconfigure(2, weight=1)

        self._label(planner, "Draft calendar", 13, MUTED).grid(row=0, column=0, sticky="w", padx=20, pady=(17, 0))
        nav = ctk.CTkFrame(planner, fg_color="transparent")
        nav.grid(row=1, column=0, sticky="ew", padx=16, pady=(0, 12))
        nav.grid_columnconfigure(0, weight=1)
        self.month_title = self._label(nav, "", 23)
        self.month_title.grid(row=0, column=0, sticky="w", padx=(4, 0))
        self._button(nav, "Today", lambda: self._show_month(date.today()), 66).grid(row=0, column=1, padx=4)
        self._button(nav, "‹", lambda: self._step_month(-1), 34).grid(row=0, column=2)
        self._button(nav, "›", lambda: self._step_month(1), 34).grid(row=0, column=3)

        self.calendar = tk.Canvas(planner, background=SURFACE, highlightthickness=0, width=1, height=1)
        self.calendar.grid(row=2, column=0, sticky="nsew", padx=12, pady=(0, 4))
        self.calendar.bind("<Configure>", self._queue_resize)
        self.chip_font = tkfont.Font(self, family=UI_FONT, size=10)
        self.month_summary = self._label(planner, "", 12, MUTED)
        self.month_summary.grid(row=3, column=0, sticky="w", padx=20, pady=(0, 12))

        editor = ctk.CTkFrame(body, fg_color=SURFACE, corner_radius=20, width=352)
        editor.grid(row=0, column=1, sticky="ns")
        editor.grid_propagate(False)
        editor.grid_columnconfigure(0, weight=1)
        editor.grid_rowconfigure(3, weight=1)
        self._label(editor, "Create events", 23).grid(row=0, column=0, sticky="w", padx=20, pady=(17, 2))
        self._label(editor, "Primary calendar   ·   Asia/Kolkata", 13, BLUE).grid(row=1, column=0, sticky="w", padx=20)
        instructions = ctk.CTkFrame(editor, fg_color="transparent")
        instructions.grid(row=2, column=0, sticky="ew", padx=18, pady=(12, 4))
        instructions.grid_columnconfigure(0, weight=1)
        self._label(instructions, "Paste one event per line", 13, MUTED).grid(row=0, column=0, sticky="w")
        self.copy_button = tk.Button(instructions, text="Copy prompt", command=self._copy_prompt,
            font=(UI_FONT, 9), foreground=BLUE, background=FIELD, activeforeground=INK,
            activebackground=LINE, relief="flat", borderwidth=0, padx=9, pady=3, cursor="hand2")
        self.copy_button.grid(row=0, column=1, sticky="e")
        self.copy_tip = None
        self.copy_tip_timer = None
        self.copy_button.bind("<Enter>", self._schedule_copy_hint)
        self.copy_button.bind("<Leave>", self._hide_copy_hint)
        self.copy_button.bind("<Unmap>", self._hide_copy_hint)
        self.input_box = ctk.CTkTextbox(editor, fg_color=FIELD, text_color=MUTED, corner_radius=12,
                                       border_width=1, border_color=LINE, font=("Consolas", 14, "bold"), wrap="word")
        self.input_box.grid(row=3, column=0, sticky="nsew", padx=16, pady=(0, 8))
        self.input_box.insert("1.0", PLACEHOLDER)
        self.input_box.bind("<FocusIn>", self._clear_placeholder)
        self.input_box.bind("<FocusOut>", self._restore_placeholder)
        self._configure_text_tags()
        self.input_box._textbox.edit_modified(False)
        self.input_box.bind("<<Modified>>", self._on_input_change)

        self._label(editor, "Event color", 13, MUTED).grid(row=4, column=0, sticky="w", padx=20)
        self.color_name = tk.StringVar(value="Red")
        self.color_menu = tk.Menubutton(editor, textvariable=self.color_name, compound="left",
            anchor="w", padx=12, pady=6, bg=FIELD, fg=INK, activebackground=LINE,
            activeforeground=INK, relief="flat", font=(UI_FONT, 11), takefocus=True)
        style = dict(tearoff=False, bg=FIELD, fg=INK, activebackground=LINE,
                     activeforeground=INK, font=(UI_FONT, 11))
        colors = tk.Menu(self.color_menu, **style)
        self.color_menu.configure(menu=colors)
        from PIL import Image, ImageDraw, ImageTk
        self.swatches = {}
        for group, choices in COLOUR_GROUPS.items():
            submenu = tk.Menu(colors, **style)
            colors.add_cascade(label=group, menu=submenu)
            for name, (swatch, color_id) in choices.items():
                dot = Image.new("RGBA", (24, 18))
                ImageDraw.Draw(dot).ellipse((1, 2, 15, 16), outline=swatch,
                                            width=2, fill=swatch if color_id else None)
                self.swatches[name] = ImageTk.PhotoImage(dot, master=self)
                submenu.add_command(label=name, image=self.swatches[name], compound="left",
                                    command=lambda choice=name: self._choose_color(choice))
        self.color_menu.configure(image=self.swatches[self.color_name.get()])
        self.color_menu.grid(row=5, column=0, sticky="ew", padx=18, pady=(0, 9))
        reminders = ctk.CTkFrame(editor, fg_color="transparent")
        reminders.grid(row=6, column=0, sticky="ew", padx=18)
        reminders.grid_columnconfigure((0, 1), weight=1, uniform="reminders")
        self.primary_reminder = self._menu(reminders, REMINDER_OPTIONS, "24 hours (1 day)")
        self.secondary_reminder = self._menu(reminders, REMINDER_OPTIONS, "1 hour")
        for i, menu in enumerate((self.primary_reminder, self.secondary_reminder)):
            self._label(reminders, f"Reminder {i + 1}", 13, MUTED).grid(row=0, column=i, sticky="w")
            menu.grid(row=1, column=i, sticky="ew", padx=(0, 5) if i == 0 else (5, 0))

        self.auto_close_var = ctk.BooleanVar(value=False)
        self.auto_close_checkbox = ctk.CTkCheckBox(editor, text="Close app automatically after syncing",
            variable=self.auto_close_var, text_color=INK, fg_color=BLUE, checkmark_color=BLUE_INK,
            font=(UI_FONT, 13), checkbox_width=18, checkbox_height=18)
        self.auto_close_checkbox.grid(row=7, column=0, sticky="w", padx=20, pady=(16, 10))
        self.sync_button = ctk.CTkButton(editor, text="Sync to Google Calendar", command=self.sync_tasks,
            fg_color=BLUE, hover_color="#c3d9ff", text_color=BLUE_INK, corner_radius=22,
            height=42, font=("Segoe UI", 14, "bold"))
        self.sync_button.grid(row=8, column=0, sticky="ew", padx=18, pady=(0, 16))
        self.status_label = ctk.CTkLabel(self, text="Ready to sync", text_color=MUTED,
            anchor="w", justify="left", wraplength=830, font=(UI_FONT, 13))
        self.status_label.grid(row=2, column=0, sticky="ew", padx=25, pady=(0, 6))
        self._draw_month()

    @staticmethod
    def _label(parent, text, size, color=INK):
        return ctk.CTkLabel(parent, text=text, text_color=color, font=("Segoe UI", size, "bold") if size >= 20 else (UI_FONT, size + 1))

    @staticmethod
    def _button(parent, text, command, width):
        return ctk.CTkButton(parent, text=text, command=command, width=width, height=34, font=(UI_FONT, 14),
                             fg_color=FIELD, hover_color=LINE, text_color=INK, corner_radius=17)

    @staticmethod
    def _menu(parent, options, default):
        menu = ctk.CTkOptionMenu(parent, values=list(options), width=90, height=33,
            fg_color=FIELD, button_color=FIELD, button_hover_color=LINE, text_color=INK,
            dropdown_fg_color=FIELD, dropdown_hover_color=LINE, font=(UI_FONT, 13), dropdown_font=(UI_FONT, 13), dynamic_resizing=False)
        menu.set(default)
        return menu

    def _choose_color(self, name):
        self.color_name.set(name)
        self.color_menu.configure(image=self.swatches[name])
        self.calendar.itemconfigure("event_chip", fill=COLOR_OPTIONS[name][0])
        message = "Pale White syncs as Graphite in Google Calendar." if name == "Pale White" else f"Event colour set to {name}."
        self._set_status(message)

    def _show_month(self, day):
        self.month = day.replace(day=1)
        self._draw_month()

    def _step_month(self, step):
        year, month = divmod(self.month.year * 12 + self.month.month - 1 + step, 12)
        if 1 <= year <= 9999:
            self._show_month(date(year, month + 1, 1))

    def _on_input_change(self, _event=None):
        widget = self.input_box._textbox
        if widget.edit_modified():
            widget.edit_modified(False)
            self._clear_line_highlights()
            if self.preview_timer is not None:
                self.after_cancel(self.preview_timer)
            self.preview_timer = self.after(150, self._refresh_preview)

    def _refresh_preview(self):
        if self.preview_timer is not None:
            self.after_cancel(self.preview_timer)
            self.preview_timer = None
        tasks, _ = validate_tasks(self._read_input())
        preview = {}
        for task in sorted(tasks, key=lambda task: task.start_time):
            preview.setdefault(task.date, []).append(task)
        first = date.fromisoformat(tasks[0].date).replace(day=1) if tasks else None
        if preview == self.preview_by_date and first == self.first_draft_month:
            return
        self.preview_by_date = preview
        if first and first != self.first_draft_month:
            self.month = first
        self.first_draft_month = first
        self._draw_month()

    def _queue_resize(self, _event):
        if self.resize_timer is not None:
            self.after_cancel(self.resize_timer)
        self.resize_timer = self.after(45, self._draw_month)

    def _draw_month(self):
        if self.resize_timer is not None:
            self.after_cancel(self.resize_timer)
            self.resize_timer = None
        canvas = self.calendar
        canvas.delete("all")
        self.month_title.configure(text=self.month.strftime("%B %Y"))
        count = sum(len(items) for day, items in self.preview_by_date.items()
                    if day.startswith(self.month.isoformat()[:7]))
        self.month_summary.configure(text=f"{count} draft event{'s' if count != 1 else ''} this month")
        width, height = canvas.winfo_width(), canvas.winfo_height()
        if width < 10 or height < 60:
            return
        col = width / 7
        
        weeks = calendar.Calendar(firstweekday=6).monthdayscalendar(self.month.year, self.month.month)
        row = (height - 29) / len(weeks)
        today = date.today()
        accent = COLOR_OPTIONS[self.color_name.get()][0]
        for x, label in enumerate(("SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT")):
            canvas.create_text((x + .5) * col, 12, text=label, fill=MUTED, font=(UI_FONT, 9))
            canvas.create_line(x * col, 28, x * col, height, fill=LINE)
        for y in range(len(weeks) + 1):
            top = 28 + y * row
            canvas.create_line(0, top, width, top, fill=LINE)
        for y, week in enumerate(weeks):
            for x, day in enumerate(week):
                if not day:
                    continue
                center, top = (x + .5) * col, 28 + y * row
                current = self.month.replace(day=day)
                is_today = current == today
                if is_today:
                    canvas.create_oval(center-12, top+4, center+12, top+28, fill=BLUE, outline="")
                canvas.create_text(center, top+16, text=str(day), fill=BLUE_INK if is_today else INK,
                                   font=(UI_FONT, 11))
                items = self.preview_by_date.get(current.isoformat(), [])
                for i, task in enumerate(items):
                    chip_y = top + 31 + i * 21
                    if chip_y + 18 > top + row:
                        break
                    last_slot = chip_y + 39 > top + row
                    label = f"+{len(items)-i} events" if last_slot and i < len(items)-1 else task.subject
                    room = col - 16
                    if self.chip_font.measure(label) > room:
                        while label and self.chip_font.measure(label + "…") > room:
                            label = label[:-1]
                        label += "…"
                    canvas.create_rectangle(x*col+3, chip_y, (x+1)*col-3, chip_y+18,
                                            fill=accent, outline="", tags="event_chip")
                    canvas.create_text(x*col+7, chip_y+9, text=label, anchor="w",
                                       font=self.chip_font, fill="#17202a")

    def _configure_text_tags(self) -> None:
        text_widget = self.input_box._textbox
        text_widget.tag_configure("invalid_line", background="#512a35", foreground="#ffd5d9")

    def _clear_placeholder(self, _event=None) -> None:
        if self.placeholder_active:
            self.input_box.delete("1.0", "end")
            self.input_box.configure(text_color=INK)
            self.placeholder_active = False
            self._refresh_preview()

    def _restore_placeholder(self, _event=None) -> None:
        if not self.input_box.get("1.0", "end").strip():
            self.input_box.delete("1.0", "end")
            self.input_box.insert("1.0", PLACEHOLDER)
            self.input_box.configure(text_color=MUTED)
            self.placeholder_active = True
            self._refresh_preview()

    def _clear_line_highlights(self, _event=None) -> None:
        if not self.placeholder_active:
            self.input_box._textbox.tag_remove("invalid_line", "1.0", "end")

    def _schedule_copy_hint(self, _event):
        self._hide_copy_hint()
        self.copy_tip_timer = self.after(400, self._show_copy_hint)

    def _show_copy_hint(self):
        self.copy_tip_timer = None
        button = self.copy_button
        tip = self.copy_tip = tk.Toplevel(self)
        tip.withdraw()
        tip.overrideredirect(True)
        tip.transient(self)
        tk.Label(tip, text=COPY_PROMPT_HINT, wraplength=280, justify="left", padx=10, pady=6,
                 background=FIELD, foreground=INK, font=(UI_FONT, 10)).pack()
        tip.update_idletasks()
        x = button.winfo_rootx() + button.winfo_width() - tip.winfo_reqwidth()
        y = button.winfo_rooty() + button.winfo_height() + 4
        tip.geometry(f"{x:+d}{y:+d}")
        tip.deiconify()

    def _hide_copy_hint(self, _event=None):
        if self.copy_tip_timer is not None:
            self.after_cancel(self.copy_tip_timer)
            self.copy_tip_timer = None
        if self.copy_tip is not None:
            self.copy_tip.destroy()
            self.copy_tip = None

    def _copy_prompt(self):
        self._hide_copy_hint()
        try:
            self.clipboard_clear()
            self.clipboard_append(FORMAT_PROMPT)
        except tk.TclError:
            self._set_status("Clipboard unavailable. Try Copy prompt again.", "#ff9099")
            return
        self._set_status("Formatting prompt copied.")

    def _set_status(self, message: str, color: str = "#93a0b4") -> None:
        self.status_label.configure(text=message, text_color=color)

    def _read_input(self) -> str:
        if self.placeholder_active:
            return ""
        return self.input_box.get("1.0", "end-1c")

    def _highlight_lines(self, line_numbers: list[int]) -> None:
        text_widget = self.input_box._textbox
        text_widget.tag_remove("invalid_line", "1.0", "end")
        for number in line_numbers:
            text_widget.tag_add("invalid_line", f"{number}.0", f"{number}.end")
        if line_numbers:
            text_widget.see(f"{line_numbers[0]}.0")

    def _set_busy(self, busy: bool) -> None:
        self.busy = busy
        self.sync_button.configure(state="disabled" if busy else "normal")
        self.input_box.configure(state="disabled" if busy else "normal")
        widget_state = "disabled" if busy else "normal"
        self.color_menu.configure(state=widget_state)
        self.primary_reminder.configure(state=widget_state)
        self.secondary_reminder.configure(state=widget_state)
        self.auto_close_checkbox.configure(state=widget_state)

    def sync_tasks(self) -> None:
        if self.busy:
            return

        source_text = self._read_input()
        tasks, errors = validate_tasks(source_text)
        self._highlight_lines([line_number for line_number, _ in errors])
        if errors:
            first_line, first_error = errors[0]
            extra = len(errors) - 1
            suffix = f" {extra} more line(s) are highlighted." if extra else ""
            self._set_status(f"Line {first_line}: {first_error}.{suffix}", "#ff9099")
            return
        if not tasks:
            self._set_status("Paste at least one event line to sync.", "#ffca80")
            return

        selected_color = self.color_name.get()
        _, color_id = COLOR_OPTIONS[selected_color]
        color_label = selected_color
        reminder_labels = [self.primary_reminder.get(), self.secondary_reminder.get()]
        reminder_minutes = []
        for label in reminder_labels:
            minutes = REMINDER_OPTIONS[label]
            if minutes is not None and minutes not in reminder_minutes:
                reminder_minutes.append(minutes)

        self._set_busy(True)
        self._set_status(f"Connecting to Google Calendar and syncing {len(tasks)} event(s)…", "#90b7f4")
        worker = threading.Thread(
            target=self._sync_worker,
            args=(tasks, color_id, color_label, reminder_minutes),
            daemon=True,
            name="FrameDaysCalendarSync",
        )
        worker.start()

    def _sync_worker(
        self,
        tasks: list[ExamTask],
        color_id: Optional[str],
        color_label: str,
        reminder_minutes: list[int],
    ) -> None:
        synced_count = 0
        try:
            service = get_calendar_service()
        except Exception as exc:
            self.after(0, self._finish_sync, SyncResult(0, len(tasks), str(exc)))
            return

        for task in tasks:
            event = {
                "summary": f"Exam: {task.subject}",
                "description": f"Portions:\n{task.portions}",
                "start": {
                    "dateTime": f"{task.date}T{task.start_time}:00",
                    "timeZone": CALENDAR_TIMEZONE,
                },
                "end": {
                    "dateTime": f"{task.date}T{task.end_time}:00",
                    "timeZone": CALENDAR_TIMEZONE,
                },
                "reminders": {
                    "useDefault": False,
                    "overrides": [
                        {"method": "popup", "minutes": minutes} for minutes in reminder_minutes
                    ],
                },
            }
            if color_id is not None:
                event["colorId"] = color_id

            try:
                service.events().insert(calendarId="primary", body=event).execute()
            except Exception as exc:
                self.after(
                    0,
                    self._finish_sync,
                    SyncResult(synced_count, len(tasks), str(exc), task.line_number),
                )
                return

            synced_count += 1
            try:
                write_history(task, color_label, self.history_file)
            except Exception as exc:
                self.after(
                    0,
                    self._finish_sync,
                    SyncResult(
                        synced_count,
                        len(tasks),
                        f"Event uploaded, but history_log.txt could not be written: {exc}",
                        task.line_number,
                    ),
                )
                return

        self.after(0, self._finish_sync, SyncResult(synced_count, len(tasks)))

    def _finish_sync(self, result: SyncResult) -> None:
        self._set_busy(False)
        if result.error:
            line_note = f"Line {result.failed_line}: " if result.failed_line else ""
            if result.synced_count:
                message = (
                    f"{result.synced_count} of {result.total_count} event(s) uploaded. "
                    f"{line_note}{result.error} Input kept so you can review it."
                )
            else:
                message = f"{line_note}Sync could not finish: {result.error}"
            self._set_status(message, "#ff9099")
            return

        self.input_box.configure(state="normal")
        self.input_box.delete("1.0", "end")
        self.input_box.configure(text_color=MUTED)
        self.input_box.insert("1.0", PLACEHOLDER)
        self.placeholder_active = True
        self._refresh_preview()
        self._set_status(
            f"Success: all {result.synced_count} event(s) synced and added to your history.",
            "#8ce0b0",
        )
        if self.auto_close_var.get():
            self._show_auto_close_notice(result.synced_count)

    def _show_auto_close_notice(self, synced_count: int) -> None:
        notice = ctk.CTkToplevel(self)
        if sys.platform == "win32":
            notice.iconbitmap(str(self.icon_path))
        notice.title("Sync complete")
        notice.geometry("370x145")
        notice.resizable(False, False)
        notice.transient(self)
        notice.configure(fg_color=SURFACE)
        ctk.CTkLabel(
            notice,
            text=f"{synced_count} event(s) synced successfully.",
            font=ctk.CTkFont(size=16, weight="bold"),
            text_color="#eaf1fb",
        ).pack(padx=22, pady=(28, 8))
        ctk.CTkLabel(
            notice,
            text="FrameDays will close in 1.5 seconds.",
            font=ctk.CTkFont(size=13),
            text_color="#aab6c9",
        ).pack(padx=22, pady=(0, 20))
        notice.after(1500, self.quit_app)

    def show_history(self) -> None:
        window = ctk.CTkToplevel(self)
        if sys.platform == "win32":
            window.iconbitmap(str(self.icon_path))
        window.title("FrameDays | History Log")
        window.geometry("760x560")
        window.minsize(600, 420)
        window.configure(fg_color=PAGE)
        window.grid_columnconfigure(0, weight=1)
        window.grid_rowconfigure(1, weight=1)

        ctk.CTkLabel(
            window, text="History Log", font=ctk.CTkFont(size=22, weight="bold"),
            text_color="#f4f6fb",
        ).grid(row=0, column=0, sticky="w", padx=22, pady=(20, 4))
        ctk.CTkLabel(
            window, text=str(self.history_file), font=ctk.CTkFont(size=11),
            text_color=MUTED,
        ).grid(row=0, column=0, sticky="e", padx=22, pady=(20, 4))

        history_text = ctk.CTkTextbox(
            window,
            corner_radius=10,
            border_width=1,
            border_color=LINE,
            fg_color=FIELD,
            text_color="#dce4f1",
            font=ctk.CTkFont(family="Consolas", size=13, weight="bold"),
            wrap="word",
        )
        history_text.grid(row=1, column=0, sticky="nsew", padx=22, pady=14)

        def refresh_history() -> None:
            history_text.configure(state="normal")
            history_text.delete("1.0", "end")
            try:
                contents = self.history_file.read_text(encoding="utf-8")
            except FileNotFoundError:
                contents = "No synced events yet."
            except OSError as exc:
                contents = f"Could not read the history file:\n{exc}"
            history_text.insert("1.0", contents)
            history_text.configure(state="disabled")

        refresh_history()
        actions = ctk.CTkFrame(window, fg_color="transparent")
        actions.grid(row=2, column=0, sticky="ew", padx=22, pady=(0, 18))
        actions.grid_columnconfigure(0, weight=1)

        def clear_history() -> None:
            if not messagebox.askyesno(
                "Clear history", "Permanently clear the local history log?", parent=window
            ):
                return
            try:
                self.history_file.write_text("", encoding="utf-8")
                refresh_history()
            except OSError as exc:
                messagebox.showerror("Could not clear history", str(exc), parent=window)

        def open_history_file() -> None:
            try:
                self.history_file.touch(exist_ok=True)
                if hasattr(os, "startfile"):
                    os.startfile(str(self.history_file))  # type: ignore[attr-defined]
                else:
                    messagebox.showinfo("History file", str(self.history_file), parent=window)
            except OSError as exc:
                messagebox.showerror("Could not open history", str(exc), parent=window)

        ctk.CTkButton(
            actions, text="Clear History", command=clear_history, width=130,
            fg_color="#57303a", hover_color="#70404c",
        ).grid(row=0, column=1, padx=(8, 0))
        ctk.CTkButton(
            actions, text="Open File", command=open_history_file, width=120,
            fg_color=FIELD, hover_color=LINE,
        ).grid(row=0, column=2, padx=(8, 0))

    def _ensure_tray_icon(self) -> None:
        if self.tray_icon is not None:
            return
        try:
            import pystray

            menu = pystray.Menu(
                pystray.MenuItem("Open FrameDays", self._tray_open),
                pystray.MenuItem("Quit", self._tray_quit),
            )
            self.tray_icon = pystray.Icon(
                "FrameDays", self.app_mark, "FrameDays", menu=menu
            )
            self.tray_icon.run_detached()
        except Exception as exc:
            self.tray_icon = None
            self._set_status(f"Could not start the system tray icon: {exc}", "#ff9099")

    def minimize_to_tray(self) -> None:
        self._ensure_tray_icon()
        if self.tray_icon is not None:
            self.withdraw()

    def _on_unmap(self, event) -> None:
        # A Windows minimize sends Unmap while state() is "iconic".
        if event.widget is self:
            self.after_idle(self._check_minimized)

    def _check_minimized(self) -> None:
        try:
            if self.state() == "iconic":
                self._ensure_tray_icon()
                if self.tray_icon is not None:
                    self.withdraw()
        except Exception:
            pass

    def _tray_open(self, _icon=None, _item=None) -> None:
        self.after(0, self._restore_from_tray)

    def _restore_from_tray(self) -> None:
        try:
            if self.tray_icon is not None:
                self.tray_icon.stop()
                self.tray_icon = None
        except Exception:
            self.tray_icon = None
        self.deiconify()
        self.state("normal")
        self.lift()
        self.focus_force()

    def _tray_quit(self, _icon=None, _item=None) -> None:
        self.after(0, self.quit_app)

    def quit_app(self) -> None:
        try:
            if self.tray_icon is not None:
                self.tray_icon.stop()
                self.tray_icon = None
        except Exception:
            pass
        self.destroy()


if __name__ == "__main__":
    try:
        app = FrameDaysApp()
        app.mainloop()
    except Exception as exc:
        # Leave a useful message if an early startup error happens.
        try:
            messagebox.showerror("FrameDays could not start", f"{exc}\n\n{traceback.format_exc()}")
        except Exception:
            raise
