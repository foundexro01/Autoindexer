"""Simple, guided desktop UI for AutoIndexer."""

from __future__ import annotations

import csv
import queue
import threading
import time
import webbrowser
from datetime import datetime
from pathlib import Path
from tkinter import BooleanVar, Canvas, Frame, Label as TkLabel, Listbox, StringVar, TclError, Tk, filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from . import __version__
from .config import APP_DIR, load_config, load_state, save_config, save_state
from .engine import (
    IndexerEngine,
    build_google_client,
    collect_urls,
    fetch_properties,
    import_sitemap,
    test_connection,
)
from .engines import IndexNowEngine, generate_indexnow_key
from .google_client import GSC_INSPECT_PAGE, gsc_inspect_link, has_embedded_oauth

BG = "#f1f5f9"
CARD = "#ffffff"
DARK = "#0f172a"
ACCENT = "#2563eb"
ACCENT_DARK = "#1d4ed8"
SUCCESS = "#16a34a"
WARN = "#d97706"
DANGER = "#dc2626"
MUTED = "#64748b"
BORDER = "#e2e8f0"


def _clipboard(root: Tk, text: str) -> None:
    root.clipboard_clear()
    root.clipboard_append(text)
    try:
        root.update_idletasks()
    except TclError:
        pass


def _status_text(record: dict) -> str:
    if record.get("checked_error"):
        return "Check failed"
    if record.get("indexed") is True:
        return "Indexed"
    if record.get("indexed") is False:
        cov = record.get("coverage") or "Not indexed"
        return cov if len(cov) <= 55 else cov[:52] + "..."
    return "Not checked"


def _note_text(record: dict) -> str:
    parts = []
    if record.get("checked_error"):
        parts.append(record["checked_error"])
    elif record.get("details"):
        parts.append(record["details"])
    msg = (record.get("google_submit_msg") or "").strip()
    if msg and not record.get("google_submit_ok"):
        parts.append(f"Google: {msg}")
    elif record.get("google_submit_ok"):
        parts.append("Google Indexing API OK")
    engines = record.get("engines_submitted") or []
    if engines:
        parts.append("Submitted via " + ", ".join(engines))
    return " | ".join(parts)


def _card(parent, bg: str = CARD, border: str = BORDER) -> Frame:
    return Frame(parent, bg=bg, bd=1, relief="solid", highlightbackground=border)


def _step_badge(parent, number: str) -> Frame:
    box = Frame(parent, bg=ACCENT, width=28, height=28)
    box.pack_propagate(False)
    label = TkLabel(
        box, text=number, bg=ACCENT, fg="#ffffff", font=("Segoe UI", 11, "bold")
    )
    label.pack(fill="both", expand=True)
    return box


class AutoIndexerApp:
    def __init__(self, root: Tk):
        self.root = root
        self.cfg = load_config()
        # Existing service-account users with no key get moved to the easy sign-in flow.
        if (
            self.cfg.get("auth_mode") == "service_account"
            and not self.cfg.get("service_account_json")
            and has_embedded_oauth()
        ):
            self.cfg["auth_mode"] = "oauth"
            save_config(self.cfg)
        self.state = load_state()
        self.gsc_properties: list[str] = []
        self.msg_queue: queue.Queue = queue.Queue()
        self.busy = False
        self.engine: IndexerEngine | None = None
        self.known_urls: set[str] = set(self.state["url_records"].keys())
        self.url_sources: dict[str, str] = {
            url: rec.get("source", "manual")
            for url, rec in self.state["url_records"].items()
        }
        self._last_auto_run = time.time()
        self._restriction_notice_shown = False
        self.start_buttons: list = []
        self.stop_buttons: list = []

        self._init_vars()
        self._style()
        self._build()
        self._populate_sources()
        self.refresh_table()
        self._update_conn_label()
        self.root.after(100, self._drain)
        self.root.after(10_000, self._scheduler_tick)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    # ---------- setup ----------

    def _init_vars(self) -> None:
        c = self.cfg
        self.v_auth_mode = StringVar(
            value="OAuth (sign in with Google)" if c.get("auth_mode") == "oauth"
            else "Service account JSON"
        )
        self.v_sa = StringVar(value=str(c.get("service_account_json") or ""))
        self.v_oauth_client = StringVar(value=str(c.get("oauth_client_json") or ""))
        self.v_oauth_info = StringVar(value="")
        self.v_site = StringVar(value=str(c.get("site_url") or ""))
        self.v_sm = StringVar(value="")
        self.v_url = StringVar(value="")
        self.v_key = StringVar(value=str(c.get("indexnow_key") or ""))
        self.v_endpoint = StringVar(value=str(c.get("indexnow_endpoint") or ""))
        self.v_bing_key = StringVar(value=str(c.get("bing_api_key") or ""))
        self.v_google = BooleanVar(value=bool(c.get("enable_google", True)))
        self.v_indexnow = BooleanVar(value=bool(c.get("enable_indexnow", False)))
        self.v_bing = BooleanVar(value=bool(c.get("enable_bing_api", False)))
        self.v_auto = BooleanVar(value=bool(c.get("auto_run", False)))
        self.v_interval = StringVar(value=str(c.get("interval_minutes", 60)))
        self.v_unindexed_only = BooleanVar(value=bool(c.get("submit_unindexed_only", True)))
        self.v_force = BooleanVar(value=bool(c.get("force_recheck", False)))
        self.v_cache_hours = StringVar(value=str(c.get("check_cache_hours", 12)))
        self.v_daily_limit = StringVar(value=str(c.get("daily_check_limit", 1500)))
        self.v_delay = StringVar(value=str(c.get("request_delay", 0.3)))
        self.v_max_urls = StringVar(value=str(c.get("max_urls_per_run", 0)))
        self.v_conn = StringVar(value="Google: not connected")
        self.v_step1 = StringVar(value="")
        self.v_step2 = StringVar(value="")
        self.v_step3 = StringVar(value="")
        self.v_test_result = StringVar(value="")
        self.v_status = StringVar(value="Ready")
        self.v_filter = StringVar(value="All pages")
        self.v_filter_count = StringVar(value="")
        self.v_prog = StringVar(value="")
        self.v_stat_total = StringVar(value="0")
        self.v_stat_indexed = StringVar(value="0")
        self.v_stat_missing = StringVar(value="0")
        self.v_stat_submitted = StringVar(value="0")

    def _style(self) -> None:
        self.root.configure(bg=BG)
        style = ttk.Style()
        style.theme_use("clam")
        style.configure(".", background=BG, foreground="#1e293b", font=("Segoe UI", 10))
        style.configure("TNotebook", background=BG, borderwidth=0, tabmargins=(8, 8, 0, 0))
        style.configure("TNotebook.Tab", padding=(20, 10), font=("Segoe UI", 10, "bold"),
                        background="#e2e8f0", foreground=MUTED, borderwidth=0)
        style.map("TNotebook.Tab",
                  background=[("selected", BG)],
                  foreground=[("selected", ACCENT)])
        style.configure("TLabelframe", background=CARD, borderwidth=1, relief="solid")
        style.configure("TLabelframe.Label", background=CARD, foreground=DARK,
                        font=("Segoe UI", 10, "bold"))
        style.configure("TButton", padding=(10, 6), font=("Segoe UI", 10))
        style.configure("Big.TButton", padding=(22, 11), font=("Segoe UI", 12, "bold"),
                        background=ACCENT, foreground="#ffffff", borderwidth=0)
        style.map("Big.TButton", background=[("active", ACCENT_DARK), ("disabled", "#93c5fd")],
                  foreground=[("disabled", "#ffffff")])
        style.configure("Primary.TButton", padding=(12, 7), font=("Segoe UI", 10, "bold"),
                        background=ACCENT, foreground="#ffffff", borderwidth=0)
        style.map("Primary.TButton", background=[("active", ACCENT_DARK), ("disabled", "#93c5fd")])
        style.configure("Soft.TButton", padding=(8, 5), font=("Segoe UI", 9))
        style.configure("TEntry", padding=(7, 5))
        style.configure("TCombobox", padding=(6, 5))
        style.configure("TProgressbar", troughcolor="#e2e8f0", background=ACCENT, borderwidth=0)
        style.configure("Treeview", background=CARD, fieldbackground=CARD,
                        rowheight=26, font=("Segoe UI", 9), borderwidth=0)
        style.configure("Treeview.Heading", font=("Segoe UI", 9, "bold"),
                        background="#f8fafc", foreground="#334155", padding=(6, 6))
        style.map("Treeview", background=[("selected", "#dbeafe")],
                  foreground=[("selected", DARK)])

    def _build(self) -> None:
        root = self.root
        root.title(f"AutoIndexer v{__version__} - Easy Google Indexing")
        root.geometry("1180x860")
        root.minsize(980, 720)

        # Header
        head = Frame(root, bg=DARK, height=70)
        head.pack(fill="x")
        head.pack_propagate(False)
        brand = Frame(head, bg=DARK)
        brand.pack(side="left", padx=22)
        badge = Frame(brand, bg=ACCENT, width=34, height=34)
        badge.pack_propagate(False)
        TkLabel(badge, text="A", bg=ACCENT, fg="#ffffff",
                font=("Segoe UI", 16, "bold")).pack(fill="both", expand=True)
        badge.pack(side="left", padx=(0, 12), pady=16)
        texts = Frame(brand, bg=DARK)
        texts.pack(side="left")
        TkLabel(texts, text="AutoIndexer", bg=DARK, fg="#ffffff",
                font=("Segoe UI", 16, "bold")).pack(anchor="w")
        TkLabel(texts, text="Find pages missing from Google and get them indexed, automatically",
                bg=DARK, fg="#94a3b8", font=("Segoe UI", 9)).pack(anchor="w")

        self.lbl_conn = TkLabel(head, textvariable=self.v_conn, bg="#1e293b",
                                fg="#fbbf24", font=("Segoe UI", 10, "bold"), padx=14, pady=7)
        self.lbl_conn.pack(side="right", padx=22)

        nb = ttk.Notebook(root)
        nb.pack(fill="both", expand=True, padx=14, pady=(10, 4))
        self.nb = nb
        self.tab_home = ttk.Frame(nb, padding=6)
        self.tab_pages = ttk.Frame(nb, padding=12)
        self.tab_results = ttk.Frame(nb, padding=10)
        self.tab_guide = ttk.Frame(nb, padding=12)
        self.tab_advanced = ttk.Frame(nb, padding=12)
        nb.add(self.tab_home, text="  Home  ")
        nb.add(self.tab_pages, text="  My Pages  ")
        nb.add(self.tab_results, text="  Results  ")
        nb.add(self.tab_guide, text="  Help & Guide  ")
        nb.add(self.tab_advanced, text="  Advanced  ")

        self._build_home()
        self._build_pages()
        self._build_results()
        self._build_guide()
        self._build_advanced()

        bar = ttk.Frame(root)
        bar.pack(fill="x", padx=14, pady=(2, 8))
        ttk.Label(bar, textvariable=self.v_status, foreground=MUTED).pack(side="left")
        ttk.Label(bar, text=f"AutoIndexer v{__version__}  |  Settings saved in {APP_DIR}",
                  foreground=MUTED).pack(side="right")

    # ---------- Home: the 3-step wizard ----------

    def _build_home(self) -> None:
        tab = self.tab_home
        # Scrollable so nothing is clipped on smaller laptop screens
        canvas = Canvas(tab, bg=BG, highlightthickness=0, bd=0)
        vsb = ttk.Scrollbar(tab, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        tab = Frame(canvas, bg=BG)
        win = canvas.create_window((0, 0), window=tab, anchor="nw")

        def _fit(event):
            canvas.itemconfigure(win, width=event.width)
            canvas.configure(scrollregion=canvas.bbox("all"))

        canvas.bind("<Configure>", _fit)
        tab.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind_all("<MouseWheel>", lambda e: (
            canvas.yview_scroll(int(-1 * (e.delta / 120)), "units")
            if self.nb.index(self.nb.select()) == 0 else None
        ))

        # Stats row
        stats = Frame(tab, bg=BG)
        stats.pack(fill="x", pady=(0, 10))
        stat_defs = [
            ("PAGES ADDED", self.v_stat_total, ACCENT),
            ("INDEXED", self.v_stat_indexed, SUCCESS),
            ("NOT INDEXED", self.v_stat_missing, WARN),
            ("SUBMITTED", self.v_stat_submitted, "#7c3aed"),
        ]
        for title, var, color in stat_defs:
            c = _card(stats)
            c.pack(side="left", fill="x", expand=True, padx=(0, 10))
            inner = Frame(c, bg=CARD)
            inner.pack(fill="x", padx=16, pady=11)
            TkLabel(inner, text=title, bg=CARD, fg=MUTED,
                    font=("Segoe UI", 8, "bold")).pack(anchor="w")
            TkLabel(inner, textvariable=var, bg=CARD, fg=color,
                    font=("Segoe UI", 20, "bold")).pack(anchor="w", pady=(2, 0))

        body = Frame(tab, bg=BG)
        body.pack(fill="both", expand=True)
        left = Frame(body, bg=BG)
        left.pack(side="left", fill="both", expand=True, padx=(0, 12))
        right = Frame(body, bg=BG)
        right.pack(side="right", fill="both", padx=(0, 0))
        right.configure(width=320)
        right.pack_propagate(False)

        # ---- Step 1: Connect Google ----
        c1 = _card(left)
        c1.pack(fill="x", pady=(0, 10))
        r = Frame(c1, bg=CARD)
        r.pack(fill="x", padx=16, pady=11)
        _step_badge(r, "1").pack(side="left", padx=(0, 12))
        t = Frame(r, bg=CARD)
        t.pack(side="left", fill="x", expand=True)
        TkLabel(t, text="Connect your Google account", bg=CARD, fg=DARK,
                font=("Segoe UI", 12, "bold")).pack(anchor="w")
        TkLabel(t, textvariable=self.v_step1, bg=CARD, fg=MUTED,
                font=("Segoe UI", 9), wraplength=560, justify="left").pack(anchor="w", pady=(2, 0))

        site_row = Frame(c1, bg=CARD)
        site_row.pack(fill="x", padx=16, pady=(0, 5))
        TkLabel(site_row, text="Your website in Search Console:", bg=CARD, fg="#334155",
                font=("Segoe UI", 9, "bold")).pack(anchor="w", pady=(0, 4))
        sr = Frame(site_row, bg=CARD)
        sr.pack(fill="x")
        self.cmb_site = ttk.Combobox(sr, textvariable=self.v_site, font=("Segoe UI", 10))
        self.cmb_site.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.cmb_site.bind("<<ComboboxSelected>>", lambda _e: self.sync_vars_to_config())
        ttk.Button(sr, text="Refresh sites", style="Soft.TButton",
                   command=self.fetch_sites_async).pack(side="left", padx=(0, 6))
        ttk.Button(sr, text="Test", style="Soft.TButton",
                   command=self.test_google_async).pack(side="left")

        act1 = Frame(c1, bg=CARD)
        act1.pack(fill="x", padx=16, pady=(0, 10))
        self.btn_connect = ttk.Button(act1, text="Connect Google", style="Primary.TButton",
                                      command=self.connect_google_async)
        self.btn_connect.pack(side="left", padx=(0, 10))
        TkLabel(act1, textvariable=self.v_test_result, bg=CARD, fg=ACCENT,
                font=("Segoe UI", 9), wraplength=400, justify="left").pack(side="left", fill="x")

        # ---- Step 2: Add pages ----
        c2 = _card(left)
        c2.pack(fill="x", pady=(0, 10))
        r2 = Frame(c2, bg=CARD)
        r2.pack(fill="x", padx=16, pady=11)
        _step_badge(r2, "2").pack(side="left", padx=(0, 12))
        t2 = Frame(r2, bg=CARD)
        t2.pack(side="left", fill="x", expand=True)
        TkLabel(t2, text="Add your pages", bg=CARD, fg=DARK,
                font=("Segoe UI", 12, "bold")).pack(anchor="w")
        TkLabel(t2, textvariable=self.v_step2, bg=CARD, fg=MUTED,
                font=("Segoe UI", 9)).pack(anchor="w", pady=(2, 0))

        sm = Frame(c2, bg=CARD)
        sm.pack(fill="x", padx=16, pady=(0, 5))
        ttk.Entry(sm, textvariable=self.v_sm, font=("Segoe UI", 10)).pack(
            side="left", fill="x", expand=True, padx=(0, 8))
        ttk.Button(sm, text="Add Sitemap", style="Primary.TButton",
                   command=self.add_sitemap).pack(side="left", padx=(0, 8))
        ttk.Button(sm, text="Choose URL File...", style="Soft.TButton",
                   command=self.add_url_file).pack(side="left")

        manual = Frame(c2, bg=CARD)
        manual.pack(fill="x", padx=16, pady=(0, 10))
        TkLabel(manual, text="Or paste a single page URL:", bg=CARD, fg=MUTED,
                font=("Segoe UI", 9)).pack(side="left", padx=(0, 8))
        ttk.Entry(manual, textvariable=self.v_url, font=("Segoe UI", 9), width=44).pack(
            side="left", padx=(0, 6))
        ttk.Button(manual, text="Add", style="Soft.TButton", command=self.add_url).pack(
            side="left", padx=(0, 8))
        ttk.Button(manual, text="View / edit all pages →", style="Soft.TButton",
                   command=lambda: self.nb.select(self.tab_pages)).pack(side="right")

        # ---- Step 3: Run ----
        c3 = _card(left)
        c3.pack(fill="x")
        r3 = Frame(c3, bg=CARD)
        r3.pack(fill="x", padx=16, pady=11)
        _step_badge(r3, "3").pack(side="left", padx=(0, 12))
        t3 = Frame(r3, bg=CARD)
        t3.pack(side="left", fill="x", expand=True)
        TkLabel(t3, text="Check & submit automatically", bg=CARD, fg=DARK,
                font=("Segoe UI", 12, "bold")).pack(anchor="w")
        TkLabel(t3, text="We check which pages Google hasn't indexed, then submit them.",
                bg=CARD, fg=MUTED, font=("Segoe UI", 9)).pack(anchor="w", pady=(2, 0))

        run_row = Frame(c3, bg=CARD)
        run_row.pack(fill="x", padx=16, pady=(4, 6))
        self.btn_start = ttk.Button(run_row, text="Check & Submit Now", style="Big.TButton",
                                    command=self.start_run)
        self.btn_start.pack(side="left", padx=(0, 10))
        self.start_buttons.append(self.btn_start)
        self.btn_stop = ttk.Button(run_row, text="Stop", style="Soft.TButton",
                                   command=self.stop_run, state="disabled")
        self.btn_stop.pack(side="left", padx=(0, 14))
        self.stop_buttons.append(self.btn_stop)
        ttk.Checkbutton(run_row, text="Repeat automatically", variable=self.v_auto,
                        command=self.sync_vars_to_config).pack(side="left")

        prog_row = Frame(c3, bg=CARD)
        prog_row.pack(fill="x", padx=16, pady=(0, 6))
        self.progress = ttk.Progressbar(prog_row, mode="determinate", maximum=100)
        self.progress.pack(side="left", fill="x", expand=True, padx=(0, 10))
        TkLabel(prog_row, textvariable=self.v_prog, bg=CARD, fg=MUTED,
                font=("Segoe UI", 9), width=14, anchor="e").pack(side="right")

        note = Frame(c3, bg="#eff6ff")
        note.pack(fill="x", padx=16, pady=(2, 10))
        nr = Frame(note, bg="#eff6ff")
        nr.pack(fill="x", padx=12, pady=7)
        TkLabel(nr, text="Important about Google:", bg="#eff6ff", fg="#1e40af",
                font=("Segoe UI", 9, "bold")).pack(anchor="w")
        TkLabel(nr, textvariable=self.v_step3, bg="#eff6ff", fg="#1e3a8a",
                font=("Segoe UI", 9), wraplength=520, justify="left").pack(anchor="w", pady=(2, 0))
        ttk.Button(nr, text="Request Indexing in Google Search Console",
                   style="Soft.TButton", command=self.open_in_gsc).pack(anchor="w", pady=(6, 0))

        # ---- Right column: Activity + Help ----
        log_card = _card(right)
        log_card.pack(fill="both", expand=True, pady=(0, 10))
        lh = Frame(log_card, bg=CARD)
        lh.pack(fill="x", padx=12, pady=(10, 6))
        TkLabel(lh, text="Activity", bg=CARD, fg=DARK,
                font=("Segoe UI", 11, "bold")).pack(side="left")
        ttk.Button(lh, text="Clear results", style="Soft.TButton",
                   command=self.clear_cache).pack(side="right")
        self.log_box = ScrolledText(log_card, height=14, font=("Consolas", 8),
                                    bg="#0f172a", fg="#e2e8f0", wrap="word",
                                    state="disabled", bd=0, padx=8, pady=8)
        self.log_box.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        self.log_box.tag_configure("WARN", foreground="#fbbf24")
        self.log_box.tag_configure("ERROR", foreground="#f87171")
        self.log_box.tag_configure("OK", foreground="#4ade80")

        help_card = _card(right)
        help_card.pack(fill="x")
        hh = Frame(help_card, bg=CARD)
        hh.pack(fill="x", padx=12, pady=(10, 4))
        TkLabel(hh, text="How it works", bg=CARD, fg=DARK,
                font=("Segoe UI", 11, "bold")).pack(anchor="w")
        tips = [
            "1. Sign in with the Google account that owns your site.",
            "2. Add your sitemap.xml — we load all its URLs for you.",
            "3. We check Google's index status and submit what's missing.",
            "4. For regular pages, one click opens Google's Request Indexing.",
        ]
        for tip in tips:
            TkLabel(help_card, text=tip, bg=CARD, fg="#475569",
                    font=("Segoe UI", 9), wraplength=285, justify="left").pack(
                        anchor="w", padx=12, pady=(2, 0))
        ttk.Button(help_card, text="Open Help & Guide", style="Soft.TButton",
                   command=lambda: self.nb.select(self.tab_guide)).pack(
                       anchor="w", padx=12, pady=(8, 12))

    # ---------- My Pages tab ----------

    def _build_pages(self) -> None:
        tab = self.tab_pages
        f1 = ttk.LabelFrame(tab, text="Sitemap URL (recommended — loads all your pages automatically)", padding=10)
        f1.pack(fill="x", pady=(0, 10))
        r1 = ttk.Frame(f1)
        r1.pack(fill="x")
        ttk.Entry(r1, textvariable=self.v_sm, width=70).pack(side="left", padx=(0, 8))
        ttk.Button(r1, text="Add & Fetch Sitemap", style="Primary.TButton",
                   command=self.add_sitemap).pack(side="left", padx=(0, 8))
        ttk.Button(r1, text="Remove Selected", style="Soft.TButton",
                   command=lambda: self._remove_from_list(self.lst_sitemaps, "sitemaps")).pack(side="left")
        self.lst_sitemaps = Listbox(f1, height=4, selectmode="extended", bg=CARD,
                                    relief="flat", highlightbackground=BORDER,
                                    font=("Segoe UI", 9))
        self.lst_sitemaps.pack(fill="x", pady=(8, 0))

        f2 = ttk.LabelFrame(tab, text="URL List File (.txt / .csv — one URL per line)", padding=10)
        f2.pack(fill="x", pady=(0, 10))
        r2 = ttk.Frame(f2)
        r2.pack(fill="x")
        ttk.Button(r2, text="Choose URL File...", command=self.add_url_file).pack(side="left", padx=(0, 8))
        ttk.Button(r2, text="Remove Selected", style="Soft.TButton",
                   command=lambda: self._remove_from_list(self.lst_files, "url_files")).pack(side="left")
        self.lst_files = Listbox(f2, height=3, selectmode="extended", bg=CARD,
                                 relief="flat", highlightbackground=BORDER,
                                 font=("Segoe UI", 9))
        self.lst_files.pack(fill="x", pady=(8, 0))

        f3 = ttk.LabelFrame(tab, text="Individual Page URLs", padding=10)
        f3.pack(fill="both", expand=True)
        r3 = ttk.Frame(f3)
        r3.pack(fill="x")
        ttk.Entry(r3, textvariable=self.v_url, width=70).pack(side="left", padx=(0, 8))
        ttk.Button(r3, text="Add URL", command=self.add_url).pack(side="left", padx=(0, 8))
        ttk.Button(r3, text="Remove Selected", style="Soft.TButton",
                   command=self.remove_manual_urls).pack(side="left")
        self.lst_urls = Listbox(f3, selectmode="extended", bg=CARD,
                                relief="flat", highlightbackground=BORDER,
                                font=("Segoe UI", 9))
        self.lst_urls.pack(fill="both", expand=True, pady=(8, 0))

    # ---------- Results tab ----------

    def _build_results(self) -> None:
        tab = self.tab_results
        bar = Frame(tab, bg=BG)
        bar.pack(fill="x", pady=(0, 8))
        TkLabel(bar, text="Show:", bg=BG, fg="#334155",
                font=("Segoe UI", 9, "bold")).pack(side="left", padx=(0, 6))
        self.cmb_filter = ttk.Combobox(
            bar, textvariable=self.v_filter, state="readonly", width=18,
            values=("All pages", "Not indexed", "Indexed", "Check failed"),
        )
        self.cmb_filter.pack(side="left", padx=(0, 8))
        self.cmb_filter.bind("<<ComboboxSelected>>", lambda _e: self.refresh_table())
        TkLabel(bar, textvariable=self.v_filter_count, bg=BG, fg=MUTED,
                font=("Segoe UI", 9)).pack(side="left", padx=(0, 12))

        self.btn_start_res = ttk.Button(bar, text="Check & Submit Now", style="Primary.TButton",
                                        command=self.start_run)
        self.btn_start_res.pack(side="right", padx=(0, 8))
        self.start_buttons.append(self.btn_start_res)
        self.btn_stop_res = ttk.Button(bar, text="Stop", style="Soft.TButton",
                                       command=self.stop_run, state="disabled")
        self.btn_stop_res.pack(side="right", padx=(0, 10))
        self.stop_buttons.append(self.btn_stop_res)

        bar2 = Frame(tab, bg=BG)
        bar2.pack(fill="x", pady=(0, 8))
        ttk.Button(bar2, text="Request Indexing in Google Search Console",
                   style="Primary.TButton", command=self.open_in_gsc).pack(side="left", padx=(0, 8))
        ttk.Button(bar2, text="Copy unindexed URLs", command=self.copy_unindexed).pack(
            side="left", padx=(0, 8))
        ttk.Button(bar2, text="Export CSV", command=self.export_csv).pack(
            side="left", padx=(0, 8))
        ttk.Button(bar2, text="Refresh list", command=self.refresh_sources_async).pack(
            side="left", padx=(0, 8))
        ttk.Button(bar2, text="View activity →", style="Soft.TButton",
                   command=lambda: self.nb.select(self.tab_home)).pack(side="right")

        table_frame = _card(tab)
        table_frame.pack(fill="both", expand=True)
        box = Frame(table_frame, bg=CARD)
        box.pack(fill="both", expand=True, padx=6, pady=6)
        columns = ("url", "google", "submitted", "last_check", "note")
        self.tree = ttk.Treeview(box, columns=columns, show="headings", selectmode="extended")
        headings = {
            "url": ("Page URL", 390),
            "google": ("Google Status", 205),
            "submitted": ("Submitted", 135),
            "last_check": ("Last Checked", 140),
            "note": ("Details", 360),
        }
        for col, (title, width) in headings.items():
            self.tree.heading(col, text=title)
            self.tree.column(col, width=width, anchor="w", stretch=(col in ("url", "note")))
        self.tree.tag_configure("indexed", foreground=SUCCESS)
        self.tree.tag_configure("not_indexed", foreground=WARN)
        self.tree.tag_configure("error", foreground=DANGER)
        self.tree.bind("<Double-1>", lambda _e: self.open_in_gsc())
        vsb = ttk.Scrollbar(box, orient="vertical", command=self.tree.yview)
        hsb = ttk.Scrollbar(box, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        hsb.grid(row=1, column=0, sticky="ew")
        box.rowconfigure(0, weight=1)
        box.columnconfigure(0, weight=1)

    # ---------- Guide tab ----------

    def _build_guide(self) -> None:
        txt = ScrolledText(self.tab_guide, wrap="word", font=("Segoe UI", 10),
                           bg=CARD, fg="#1e293b", bd=1, relief="solid", padx=16, pady=12)
        txt.pack(fill="both", expand=True)
        txt.insert("1.0", GUIDE_TEXT)
        txt.configure(state="disabled")

    # ---------- Advanced tab ----------

    def _build_advanced(self) -> None:
        tab = self.tab_advanced
        left = ttk.Frame(tab)
        left.pack(side="left", fill="both", expand=True, padx=(0, 12))
        right = ttk.Frame(tab)
        right.pack(side="right", fill="both", expand=True)

        g = ttk.LabelFrame(left, text="Google sign-in (advanced options)", padding=10)
        g.pack(fill="x", pady=(0, 10))
        ttk.Checkbutton(g, text="Enable Google checks & submission", variable=self.v_google).pack(anchor="w")
        if has_embedded_oauth():
            ttk.Label(g, text="Built-in Google sign-in is active — just click 'Connect Google' on Home.",
                      foreground=SUCCESS, font=("Segoe UI", 9, "bold")).pack(anchor="w", pady=(6, 0))
        mode_row = ttk.Frame(g)
        mode_row.pack(fill="x", pady=(6, 0))
        ttk.Label(mode_row, text="Method:").pack(side="left", padx=(0, 8))
        self.cmb_auth = ttk.Combobox(
            mode_row, textvariable=self.v_auth_mode, state="readonly", width=30,
            values=("OAuth (sign in with Google)", "Service account JSON"),
        )
        self.cmb_auth.pack(side="left")
        self.cmb_auth.bind("<<ComboboxSelected>>", lambda _e: self._on_auth_mode_change())

        self.oauth_panel = ttk.Frame(g)
        ttk.Label(self.oauth_panel, text="Optional: use your own Google Cloud OAuth Desktop client JSON "
                  "(leave blank for built-in sign-in):").pack(anchor="w", pady=(6, 0))
        ro = ttk.Frame(self.oauth_panel)
        ro.pack(fill="x")
        ttk.Entry(ro, textvariable=self.v_oauth_client).pack(side="left", fill="x", expand=True, padx=(0, 6))
        ttk.Button(ro, text="Browse...", command=self.browse_oauth).pack(side="left", padx=(0, 6))
        ttk.Button(ro, text="Sign in with Google", style="Primary.TButton",
                   command=self.connect_google_async).pack(side="left")
        ttk.Label(self.oauth_panel, textvariable=self.v_oauth_info, foreground=ACCENT).pack(anchor="w", pady=(3, 0))

        self.sa_panel = ttk.Frame(g)
        ttk.Label(self.sa_panel, text="Service account JSON key file:").pack(anchor="w", pady=(6, 0))
        r = ttk.Frame(self.sa_panel)
        r.pack(fill="x")
        ttk.Entry(r, textvariable=self.v_sa).pack(side="left", fill="x", expand=True, padx=(0, 6))
        ttk.Button(r, text="Browse...", command=self.browse_sa).pack(side="left")

        site_row = ttk.Frame(g)
        site_row.pack(fill="x", pady=(8, 0))
        ttk.Label(site_row, text="Search Console property (exact siteUrl):").pack(anchor="w")
        ttk.Entry(site_row, textvariable=self.v_site).pack(fill="x", pady=(2, 0))
        ttk.Label(site_row, text="Example: https://example.com/   or   sc-domain:example.com",
                  foreground=MUTED).pack(anchor="w", pady=(2, 0))
        ttk.Button(site_row, text="Test Connection", command=self.test_google_async).pack(anchor="w", pady=(6, 0))
        self._on_auth_mode_change()

        i = ttk.LabelFrame(left, text="Other search engines (optional)", padding=10)
        i.pack(fill="x", pady=(0, 10))
        ttk.Checkbutton(i, text="Enable IndexNow (Bing, Yandex, Seznam, Yep, Brave...)",
                        variable=self.v_indexnow).pack(anchor="w")
        ttk.Label(i, text="IndexNow key (must be hosted at https://yourdomain/<key>.txt):").pack(
            anchor="w", pady=(6, 0))
        r2 = ttk.Frame(i)
        r2.pack(fill="x")
        ttk.Entry(r2, textvariable=self.v_key).pack(side="left", fill="x", expand=True, padx=(0, 6))
        ttk.Button(r2, text="Generate Key", command=self.generate_key).pack(side="left")
        ttk.Label(i, text="Endpoint:").pack(anchor="w", pady=(6, 0))
        ttk.Entry(i, textvariable=self.v_endpoint).pack(fill="x")
        ttk.Checkbutton(i, text="Enable Bing Webmaster URL Submission API",
                        variable=self.v_bing).pack(anchor="w", pady=(8, 0))
        ttk.Label(i, text="Bing API key:").pack(anchor="w", pady=(4, 0))
        ttk.Entry(i, textvariable=self.v_bing_key, show="*").pack(fill="x")

        s = ttk.LabelFrame(right, text="Automatic runs & limits", padding=10)
        s.pack(fill="x", pady=(0, 10))
        ttk.Checkbutton(s, text="Run automatically in background", variable=self.v_auto).pack(anchor="w")
        rr = ttk.Frame(s)
        rr.pack(fill="x", pady=(6, 0))
        ttk.Label(rr, text="Every (minutes):").pack(side="left", padx=(0, 6))
        ttk.Entry(rr, textvariable=self.v_interval, width=8).pack(side="left")
        ttk.Checkbutton(s, text="Only submit URLs that are NOT indexed",
                        variable=self.v_unindexed_only).pack(anchor="w", pady=(6, 0))
        ttk.Checkbutton(s, text="Force re-check all URLs (uses daily quota faster)",
                        variable=self.v_force).pack(anchor="w")
        grid = ttk.Frame(s)
        grid.pack(fill="x", pady=(10, 0))
        fields = [
            ("Cache results for (hours):", self.v_cache_hours),
            ("Max Google checks per day:", self.v_daily_limit),
            ("Delay between API calls (sec):", self.v_delay),
            ("Max URLs per run (0=all):", self.v_max_urls),
        ]
        for idx, (label, var) in enumerate(fields):
            ttk.Label(grid, text=label).grid(row=idx, column=0, sticky="w", pady=3)
            ttk.Entry(grid, textvariable=var, width=10).grid(row=idx, column=1, sticky="w", padx=(10, 0), pady=3)

        ttk.Button(right, text="Save Settings Now", style="Primary.TButton",
                   command=self.save_settings).pack(anchor="w", pady=(0, 8))
        ttk.Button(right, text="Open App Data Folder", command=self.open_data_folder).pack(anchor="w")

    # ---------- queue helpers ----------

    def _post(self, fn, *args) -> None:
        self.msg_queue.put(("widget", fn, args))

    def log(self, message: str, level: str = "INFO") -> None:
        def _append():
            self.log_box.configure(state="normal")
            self.log_box.insert("end", f"[{datetime.now().strftime('%H:%M:%S')}] {message}\n", level)
            self.log_box.see("end")
            self.log_box.configure(state="disabled")
        self._post(_append)

    def _drain(self) -> None:
        try:
            while True:
                item = self.msg_queue.get_nowait()
                kind = item[0]
                if kind == "widget":
                    fn, args = item[1], item[2]
                    fn(*args)
                elif kind == "done":
                    _, label, result, error, callback = item
                    self.busy = False
                    self._set_running(False)
                    self.v_status.set(f"Idle - last action: {label}")
                    if error:
                        self.log(f"{label} failed: {error}", "ERROR")
                        messagebox.showerror("AutoIndexer", f"{label} failed:\n{error}")
                    elif callback:
                        callback(result)
        except queue.Empty:
            pass
        self.root.after(100, self._drain)

    def _async(self, label: str, target, callback=None) -> None:
        if self.busy:
            messagebox.showinfo("Busy", "A task is already running. Wait for it to finish or press Stop.")
            return
        self.busy = True
        self.v_status.set(f"Running: {label}...")
        self._set_running(True)

        def worker():
            try:
                result = target()
                self.msg_queue.put(("done", label, result, None, callback))
            except Exception as exc:  # noqa: BLE001
                self.msg_queue.put(("done", label, None, str(exc), None))

        threading.Thread(target=worker, daemon=True).start()

    def _set_running(self, running: bool) -> None:
        for btn in self.start_buttons:
            btn.configure(state="disabled" if running else "normal",
                          text="Working..." if running else "Check & Submit Now")
        for btn in self.stop_buttons:
            btn.configure(state="normal" if running else "disabled")

    # ---------- settings ----------

    def sync_vars_to_config(self) -> None:
        c = self.cfg
        c["auth_mode"] = "oauth" if self.v_auth_mode.get().startswith("OAuth") else "service_account"
        c["service_account_json"] = self.v_sa.get().strip()
        c["oauth_client_json"] = self.v_oauth_client.get().strip()
        c["site_url"] = self.v_site.get().strip()
        c["indexnow_key"] = self.v_key.get().strip()
        c["indexnow_endpoint"] = self.v_endpoint.get().strip()
        c["bing_api_key"] = self.v_bing_key.get().strip()
        c["enable_google"] = bool(self.v_google.get())
        c["enable_indexnow"] = bool(self.v_indexnow.get())
        c["enable_bing_api"] = bool(self.v_bing.get())
        c["auto_run"] = bool(self.v_auto.get())
        c["submit_unindexed_only"] = bool(self.v_unindexed_only.get())
        c["force_recheck"] = bool(self.v_force.get())
        for key, var, cast in (
            ("interval_minutes", self.v_interval, int),
            ("check_cache_hours", self.v_cache_hours, float),
            ("daily_check_limit", self.v_daily_limit, int),
            ("request_delay", self.v_delay, float),
            ("max_urls_per_run", self.v_max_urls, int),
        ):
            try:
                c[key] = cast(var.get())
            except ValueError:
                pass
        save_config(c)
        self._update_conn_label()
        self._update_step_labels()

    def save_settings(self) -> None:
        self.sync_vars_to_config()
        self.log("Settings saved", "OK")
        messagebox.showinfo("Settings", "Settings saved to:\n" + str(APP_DIR / "config.json"))

    def _token_email(self) -> str:
        import json
        try:
            return json.loads((APP_DIR / "oauth_token.json").read_text(encoding="utf-8")).get(
                "account_email", ""
            )
        except (OSError, ValueError):
            return ""

    def _update_conn_label(self) -> None:
        site = self.v_site.get().strip()
        oauth = self.v_auth_mode.get().startswith("OAuth")
        if not self.v_google.get():
            self.v_conn.set("Google: off")
            color, fg = "#334155", "#cbd5e1"
        elif oauth:
            email = self._token_email()
            token_ok = (APP_DIR / "oauth_token.json").is_file()
            if token_ok and site and email:
                self.v_conn.set(f"Connected: {email}")
                color, fg = "#14532d", "#86efac"
            elif token_ok and site:
                self.v_conn.set("Google: connected")
                color, fg = "#14532d", "#86efac"
            elif token_ok:
                self.v_conn.set("Google: choose your website")
                color, fg = "#78350f", "#fde68a"
            else:
                self.v_conn.set("Google: connect to start")
                color, fg = "#78350f", "#fbbf24"
        else:
            sa = self.v_sa.get().strip()
            if sa and Path(sa).is_file() and site:
                self.v_conn.set("Google: configured (service account)")
                color, fg = "#14532d", "#86efac"
            else:
                self.v_conn.set("Google: service account needed")
                color, fg = "#78350f", "#fbbf24"
        self.lbl_conn.configure(bg=color, fg=fg)

    def _update_step_labels(self) -> None:
        oauth = self.v_auth_mode.get().startswith("OAuth")
        email = self._token_email() if oauth else ""
        token_ok = (APP_DIR / "oauth_token.json").is_file() if oauth else bool(
            self.v_sa.get().strip() and Path(self.v_sa.get().strip()).is_file()
        )
        if not self.v_google.get():
            self.v_step1.set("Google is turned off (you can still use IndexNow / Bing in Advanced).")
        elif token_ok and email and self.v_site.get().strip():
            self.v_step1.set(f"Connected as {email} · Site: {self.v_site.get().strip()}")
        elif token_ok and self.v_site.get().strip():
            self.v_step1.set("Connected. Pick your Search Console site from the list below.")
        elif token_ok:
            self.v_step1.set("Signed in! Now pick your website below.")
        else:
            self.v_step1.set("One click, no technical setup. Use the Google account that owns your website.")
        self.btn_connect.configure(text="Connected ✓" if token_ok and oauth else
                                   ("Connect Google" if oauth else "Test Connection"))
        count = len(self.known_urls)
        self.v_step2.set(
            f"{count} page(s) ready to check"
            if count else "Paste your sitemap.xml URL above to load all pages at once."
        )
        self.v_stat_total.set(str(count))
        records = self.state["url_records"]
        indexed = sum(1 for u in self.known_urls if records.get(u, {}).get("indexed") is True)
        missing = sum(1 for u in self.known_urls if records.get(u, {}).get("indexed") is False)
        submitted = sum(
            1 for u in self.known_urls
            if records.get(u, {}).get("google_submit_at") or records.get(u, {}).get("engines_submitted")
        )
        self.v_stat_indexed.set(str(indexed))
        self.v_stat_missing.set(str(missing))
        self.v_stat_submitted.set(str(submitted))

    def _on_auth_mode_change(self) -> None:
        oauth = self.v_auth_mode.get().startswith("OAuth")
        if oauth:
            self.sa_panel.pack_forget()
            self.oauth_panel.pack(fill="x")
        else:
            self.oauth_panel.pack_forget()
            self.sa_panel.pack(fill="x")
        email = self._token_email()
        self.v_oauth_info.set(f"Signed in as {email}" if email else "Not signed in yet")
        self.sync_vars_to_config()

    def browse_sa(self) -> None:
        path = filedialog.askopenfilename(
            title="Select Google service account JSON",
            filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
        )
        if path:
            self.v_sa.set(path)
            self.sync_vars_to_config()

    def browse_oauth(self) -> None:
        path = filedialog.askopenfilename(
            title="Select Google OAuth Desktop client JSON",
            filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
        )
        if path:
            self.v_oauth_client.set(path)
            self.sync_vars_to_config()

    def connect_google_async(self) -> None:
        self.sync_vars_to_config()
        if self.v_auth_mode.get().startswith("OAuth"):
            self._async("Google sign-in",
                        lambda: build_google_client(self.cfg, allow_interactive=True),
                        self._on_oauth_signed_in)
        else:
            self.test_google_async()

    def _on_oauth_signed_in(self, client) -> None:
        email = getattr(client, "service_account_email", "")
        self.v_oauth_info.set(f"Signed in as {email}" if email else "Signed in")
        self.log("Google sign-in succeeded" + (f" ({email})" if email else ""), "OK")
        self._update_conn_label()
        self.fetch_sites_async()

    def fetch_sites_async(self) -> None:
        self.sync_vars_to_config()
        self._async("Loading Search Console sites", lambda: fetch_properties(self.cfg),
                    self._on_sites_loaded)

    def _on_sites_loaded(self, properties: list[str]) -> None:
        self.gsc_properties = list(properties)
        self.cmb_site.configure(values=properties)
        if properties and self.v_site.get().strip() not in properties:
            # Prefer the domain that looks like the user's site if available, else first entry.
            self.v_site.set(properties[0])
            self.sync_vars_to_config()
        if properties:
            self.log(f"Found {len(properties)} Search Console site(s)", "OK")
            self._update_step_labels()
            self.test_google_async()
        else:
            self.v_test_result.set("No sites found — type your site URL below (e.g. https://example.com/).")

    def test_google_async(self) -> None:
        self.sync_vars_to_config()
        self._async("Google connection test", lambda: test_connection(self.cfg), self._on_test_result)

    def _on_test_result(self, result: dict) -> None:
        msg = result.get("message", "")
        self.v_test_result.set("Connected ✓" if result.get("ok") else msg)
        if result.get("ok"):
            self.log("Google connection: OK", "OK")
            self.v_conn.set("Google: connected")
        else:
            self.log(f"Google connection failed: {msg}", "ERROR")
        self._update_conn_label()

    def generate_key(self) -> None:
        key = generate_indexnow_key()
        self.v_key.set(key)
        self.v_indexnow.set(True)
        self.sync_vars_to_config()
        _clipboard(self.root, key)
        filename = IndexNowEngine.key_file_name(key)
        messagebox.showinfo(
            "IndexNow key generated",
            f"Key (copied to clipboard): {key}\n\n"
            f"1. Create a text file named:\n   {filename}\n"
            f"2. Put ONLY the key inside it.\n"
            f"3. Upload it to your site root so it is reachable at:\n"
            f"   https://yourdomain/{filename}\n\n"
            "IndexNow will reject submissions until that file is live.",
        )
        self.log(f"Generated IndexNow key {key} (host {filename} at site root)", "OK")

    def open_data_folder(self) -> None:
        import os
        os.startfile(str(APP_DIR))  # type: ignore[attr-defined]

    # ---------- sources ----------

    def _populate_sources(self) -> None:
        for lst, key in ((self.lst_sitemaps, "sitemaps"),
                         (self.lst_files, "url_files"),
                         (self.lst_urls, "urls")):
            lst.delete(0, "end")
            for value in self.cfg.get(key, []):
                lst.insert("end", value)

    def add_sitemap(self) -> None:
        url = self.v_sm.get().strip()
        if not url.lower().startswith(("http://", "https://")):
            messagebox.showwarning("Invalid sitemap",
                                   "Enter a full sitemap URL, e.g. https://yourdomain.com/sitemap.xml")
            return
        self.v_sm.set("")
        self._async(f"Fetch sitemap {url}", lambda: import_sitemap(url),
                    lambda res: self._on_sitemap_added(url, res[0], res[1]))

    def _on_sitemap_added(self, url: str, urls: list[str], errors: list[str]) -> None:
        for err in errors:
            self.log(err, "WARN")
        if not urls:
            messagebox.showwarning("Sitemap", f"No URLs found in {url}\nSee the Activity log for details.")
            return
        if url not in self.cfg["sitemaps"]:
            self.cfg["sitemaps"].append(url)
        for found in urls:
            self.known_urls.add(found)
            self.url_sources.setdefault(found, "sitemap")
        save_config(self.cfg)
        self._populate_sources()
        self.refresh_table()
        self.log(f"Sitemap loaded: {len(urls)} page(s) from {url}", "OK")

    def add_url_file(self) -> None:
        path = filedialog.askopenfilename(
            title="Select URL list file",
            filetypes=[("Text / CSV", "*.txt;*.csv"), ("All files", "*.*")],
        )
        if not path:
            return
        from .sitemaps import load_url_file
        try:
            urls = load_url_file(path)
        except OSError as exc:
            messagebox.showerror("File error", str(exc))
            return
        if path not in self.cfg["url_files"]:
            self.cfg["url_files"].append(path)
        for url in urls:
            self.known_urls.add(url)
            self.url_sources.setdefault(url, f"file:{Path(path).name}")
        save_config(self.cfg)
        self._populate_sources()
        self.refresh_table()
        self.log(f"Loaded {len(urls)} page(s) from {path}", "OK")

    def add_url(self) -> None:
        from .sitemaps import normalize_url
        url = normalize_url(self.v_url.get())
        if not url:
            messagebox.showwarning("Invalid URL", "Enter a full http:// or https:// page URL.")
            return
        self.v_url.set("")
        if url not in self.cfg["urls"]:
            self.cfg["urls"].append(url)
        self.known_urls.add(url)
        self.url_sources.setdefault(url, "manual")
        save_config(self.cfg)
        self._populate_sources()
        self.refresh_table()

    def _remove_from_list(self, lst, cfg_key: str) -> None:
        selected = list(lst.curselection())
        if not selected:
            return
        removed = {lst.get(i) for i in selected}
        self.cfg[cfg_key] = [v for v in self.cfg[cfg_key] if v not in removed]
        save_config(self.cfg)
        self._populate_sources()
        self.log(f"Removed {len(removed)} item(s) from {cfg_key}")

    def remove_manual_urls(self) -> None:
        selected = list(self.lst_urls.curselection())
        if not selected:
            return
        removed = {self.lst_urls.get(i) for i in selected}
        self.cfg["urls"] = [v for v in self.cfg["urls"] if v not in removed]
        for url in removed:
            if self.url_sources.get(url) == "manual":
                self.known_urls.discard(url)
                self.url_sources.pop(url, None)
        save_config(self.cfg)
        self._populate_sources()
        self.refresh_table()

    def refresh_sources_async(self) -> None:
        self.sync_vars_to_config()
        self._async("Collecting URLs", lambda: collect_urls(self.cfg), self._on_collected)

    def _on_collected(self, result) -> None:
        urls, sources, errors = result
        for err in errors:
            self.log(err, "WARN")
        for url in urls:
            self.known_urls.add(url)
            self.url_sources.setdefault(url, sources.get(url, "manual"))
        self.refresh_table()
        self.log(f"URL list refreshed: {len(urls)} unique page(s)", "OK")

    # ---------- run ----------

    def start_run(self) -> None:
        self.sync_vars_to_config()
        if not self.known_urls:
            messagebox.showinfo("Add your pages first",
                                "Add your sitemap.xml or a list of page URLs first (Step 2).")
            self.nb.select(self.tab_home)
            return
        google_ok = self.cfg.get("enable_google") and (
            (self.cfg.get("auth_mode") == "oauth" and (APP_DIR / "oauth_token.json").is_file())
            or (self.cfg.get("auth_mode") == "service_account"
                and Path(self.cfg.get("service_account_json") or "").is_file())
        )
        other_ok = (self.cfg.get("enable_indexnow") and self.cfg.get("indexnow_key")) or (
            self.cfg.get("enable_bing_api") and self.cfg.get("bing_api_key")
        )
        if not google_ok and not other_ok:
            messagebox.showinfo("Connect Google first",
                                "Click 'Connect Google' (Step 1) to sign in with your Google account.")
            self.nb.select(self.tab_home)
            return
        if self.cfg.get("enable_google") and not self.v_site.get().strip():
            messagebox.showinfo("Pick your website",
                                "Select your website from the Search Console list in Step 1.")
            self.nb.select(self.tab_home)
            return
        self._last_auto_run = time.time()
        self.progress.configure(value=0)
        self.v_prog.set("")
        self._set_running(True)
        self.busy = True
        self.v_status.set("Starting scan...")

        callbacks = dict(
            on_log=lambda msg, level="INFO": self.log(msg, level),
            on_status=lambda msg: self._post(self.v_status.set, msg),
            on_progress=lambda cur, total: self._post(self._set_progress, cur, total),
            on_row=lambda url, rec: self._post(self._upsert_row, url, rec),
            on_done=lambda summary: self._post(self._on_run_done, summary),
        )
        self.engine = IndexerEngine(self.cfg, **callbacks)
        threading.Thread(target=self.engine.run, daemon=True).start()

    def stop_run(self) -> None:
        if self.engine:
            self.engine.stop()
            for btn in self.stop_buttons:
                btn.configure(state="disabled")

    def _set_progress(self, cur: int, total: int) -> None:
        if total:
            self.progress.configure(value=int(cur * 100 / total))
            self.v_prog.set(f"{cur} / {total}")
        else:
            self.progress.configure(value=0)
            self.v_prog.set("")

    def _on_run_done(self, summary: dict) -> None:
        self.state = load_state()
        self.busy = False
        self.engine = None
        self._set_running(False)
        self.refresh_table()
        self._last_auto_run = time.time()
        self.v_step3.set(
            "Google's automatic API is limited to JobPosting/BroadcastEvent pages for most websites. "
            "For ordinary pages, click the button above to open Google's Request Indexing page "
            "with your unindexed URLs copied to the clipboard."
        )

    def _scheduler_tick(self) -> None:
        try:
            self.sync_vars_to_config()
            if self.cfg.get("auto_run") and not self.busy:
                interval = max(1, float(self.cfg.get("interval_minutes") or 60)) * 60
                if time.time() - self._last_auto_run >= interval:
                    self.log("Automatic scheduled check started")
                    self.start_run()
        except Exception:  # noqa: BLE001
            pass
        self.root.after(10_000, self._scheduler_tick)

    # ---------- table / reports ----------

    def _row_matches_filter(self, rec: dict) -> bool:
        f = self.v_filter.get()
        if f == "Not indexed":
            return rec.get("indexed") is False
        if f == "Indexed":
            return rec.get("indexed") is True
        if f == "Check failed":
            return bool(rec.get("checked_error"))
        return True

    def refresh_table(self) -> None:
        self.state = load_state()
        records = self.state["url_records"]
        for url, rec in records.items():
            self.known_urls.add(url)
            self.url_sources.setdefault(url, rec.get("source", "manual"))
        self.tree.delete(*self.tree.get_children())
        shown = 0
        for url in sorted(self.known_urls):
            rec = records.get(url, {})
            if self._row_matches_filter(rec):
                self._insert_row(url, rec)
                shown += 1
        self.v_filter_count.set(f"({shown} shown / {len(self.known_urls)} total)")
        self._update_step_labels()

    def _insert_row(self, url: str, rec: dict) -> None:
        if not self._row_matches_filter(rec):
            return
        indexed = rec.get("indexed")
        tag = "indexed" if indexed is True else ("error" if rec.get("checked_error") else
              ("not_indexed" if indexed is False else ""))
        submitted = ", ".join(rec.get("engines_submitted") or [])
        if rec.get("google_submit_at"):
            submitted = ("Google OK" if rec.get("google_submit_ok") else "Google err") + (
                f", {submitted}" if submitted else ""
            )
        values = (
            url,
            _status_text(rec),
            submitted,
            (rec.get("checked_at") or "").replace("T", " "),
            _note_text(rec),
        )
        self.tree.insert("", "end", iid=url, values=values, tags=(tag,) if tag else ())

    def _upsert_row(self, url: str, rec: dict) -> None:
        self.known_urls.add(url)
        if self.tree.exists(url):
            self.tree.delete(url)
        self._insert_row(url, rec)
        self._update_step_labels()

    def selected_urls(self) -> list[str]:
        return list(self.tree.selection())

    def unindexed_urls(self) -> list[str]:
        records = self.state["url_records"]
        return [
            url for url in sorted(self.known_urls)
            if records.get(url, {}).get("indexed") is not True
        ]

    def copy_unindexed(self) -> None:
        urls = self.unindexed_urls()
        if not urls:
            messagebox.showinfo("Copy", "No unindexed URLs found yet. Run a check first.")
            return
        _clipboard(self.root, "\n".join(urls))
        self.log(f"Copied {len(urls)} unindexed URL(s) to clipboard", "OK")

    def open_in_gsc(self) -> None:
        urls = self.selected_urls() or self.unindexed_urls()
        if not urls:
            messagebox.showinfo("Search Console",
                                "No URLs selected and no unindexed URLs found yet. Run a check first.")
            return
        site = self.v_site.get().strip()
        if not site:
            messagebox.showwarning("Missing website",
                                   "Connect Google and choose your website (Step 1) first.")
            return
        _clipboard(self.root, "\n".join(urls))
        if urls[0] == site.rstrip("/") or site.startswith("sc-domain:"):
            target = f"{GSC_INSPECT_PAGE}?resource_id={site.replace('sc-domain:', 'https://')}"
        else:
            target = gsc_inspect_link(site, urls[0])
        webbrowser.open(target)
        self.log(
            f"Opened Google Search Console for {urls[0]}; copied {len(urls)} URL(s) "
            "(paste into URL Inspection and click 'Request Indexing')", "OK"
        )

    def clear_cache(self) -> None:
        if not messagebox.askyesno("Clear results",
                                   "Clear all saved check results and submission notes?"):
            return
        save_state({"url_records": {}, "daily_checks": {"date": datetime.now().strftime("%Y-%m-%d"),
                                                        "count": 0}})
        self.state = load_state()
        self.refresh_table()
        self.log("Cleared cached results", "WARN")

    def export_csv(self) -> None:
        path = filedialog.asksaveasfilename(
            title="Export report",
            defaultextension=".csv",
            initialfile=f"AutoIndexer_report_{datetime.now().strftime('%Y%m%d_%H%M')}.csv",
            filetypes=[("CSV", "*.csv")],
        )
        if not path:
            return
        records = self.state["url_records"]
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f)
            writer.writerow(["URL", "Source", "Indexed", "Coverage", "CheckedAt",
                             "GoogleSubmitOK", "GoogleSubmitMessage", "OtherEngines", "Details"])
            for url in sorted(self.known_urls):
                r = records.get(url, {})
                writer.writerow([
                    url, r.get("source", ""), r.get("indexed", ""), r.get("coverage", ""),
                    r.get("checked_at", ""), r.get("google_submit_ok", ""),
                    r.get("google_submit_msg", ""), ", ".join(r.get("engines_submitted") or []),
                    r.get("details", "") or r.get("checked_error", ""),
                ])
        self.log(f"Report exported: {path}", "OK")

    def _on_close(self) -> None:
        try:
            self.sync_vars_to_config()
        except Exception:  # noqa: BLE001
            pass
        self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()


GUIDE_TEXT = """WELCOME TO AUTOINDEXER — GET YOUR PAGES INTO GOOGLE
====================================================

Just 3 steps on the Home tab:

  STEP 1  Click "Connect Google" and sign in with the Google account
          that owns your website. Your Search Console sites are loaded
          automatically — just pick yours from the list.

  STEP 2  Paste your sitemap.xml URL (for example
          https://yourdomain.com/sitemap.xml) and click "Add Sitemap".
          We read the sitemap and add all your page URLs for you.
          You can also upload a .txt / .csv URL list or add one URL.

  STEP 3  Click "Check & Submit Now". We use Google's official API to
          see which pages are indexed and try to submit the missing ones.

  After the check, open the Results tab to see every page's status,
  export a CSV report, or click "Request Indexing in Google Search Console"
  to open Google's URL Inspection with your missing URLs copied.
  Optionally tick "Repeat automatically" to keep checking in the background.


HONEST ANSWERS TO COMMON QUESTIONS
----------------------------------

Q: Will this get every page indexed instantly?
A: No. Only Google decides what to index. This tool tells you what is
   missing and submits/requests indexing through official APIs. New pages
   usually take a few days to appear.

Q: Why do most normal pages say the Google Indexing API is restricted?
A: Since 2023 Google limits the automatic Indexing API to JobPosting and
   BroadcastEvent pages. For regular blog/business pages, the app clearly
   logs that and gives you a one-click "Request Indexing in Google Search
   Console" button instead. It never scrapes or automates Google's website.

Q: What about Bing and other engines?
A: Open the "Advanced" tab to enable IndexNow (Bing, Yandex, Seznam, Yep,
   Brave, DuckDuckGo) or the official Bing Webmaster URL Submission API.
   IndexNow needs a small key file hosted at your site root — the app can
   generate the key and the exact filename for you.

Q: How many pages can it check?
A: Google's URL Inspection API allows 2,000 calls per day per property.
   The app caches results (12 hours by default) and caps daily checks at
   1,500 so you don't burn through your quota.

Q: Where are my settings and results stored?
A: On your computer in %APPDATA%\\AutoIndexer. Nothing is uploaded
   anywhere except official requests to Google (and other engines you enable).

Q: Do I need to create a Google Cloud project?
A: No — the built-in sign-in handles it. If you are an advanced user who
   wants to use your own Google Cloud OAuth client or service account,
   you can set those in the "Advanced" tab.
"""
