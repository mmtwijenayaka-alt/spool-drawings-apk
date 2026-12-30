"""Desktop GUI and CLI for syncing multiple Spool Drawing PDF folders to Supabase."""

from __future__ import annotations

import argparse
import functools
import http.server
import socketserver
import sys
import threading
import webbrowser
from pathlib import Path
from tkinter import BooleanVar, END, StringVar, Tk, filedialog, messagebox, simpledialog, ttk
from tkinter.scrolledtext import ScrolledText

from sync_engine import FolderSource, SyncConfig, slugify_id, sync_to_supabase

APP_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = APP_DIR.parent
CONFIG_PATH = APP_DIR / "sync_config.json"
CACHE_PATH = APP_DIR / "sync_cache.json"
WEB_DIR = PROJECT_ROOT / "web"
WEB_CONFIG_PATH = WEB_DIR / "config.js"


def write_web_config(url: str, key: str, bucket: str, table: str) -> None:
    """Write Supabase defaults into web/config.js so the HTML site & APK work out of the box."""
    if not WEB_DIR.exists():
        return
    js_content = (
        "// Auto-updated by Laptop Sync App (can also be overridden in-app Settings)\n"
        "window.SPOOL_APP_CONFIG = {\n"
        f"  supabaseUrl: {url!r},\n"
        f"  supabaseAnonKey: {key!r},\n"
        f"  bucketName: {bucket!r},\n"
        f"  tableName: {table!r}\n"
        "};\n"
    )
    WEB_CONFIG_PATH.write_text(js_content, encoding="utf-8")


class SpoolSyncGUI:
    """Tkinter desktop app for managing multiple folder locations and syncing PDFs."""

    def __init__(self, root: Tk) -> None:
        self.root = root
        self.root.title("Spool Drawings Sync — Laptop to Mobile APK & Web")
        self.root.geometry("920x680")
        self.root.minsize(800, 580)

        self.config = SyncConfig.load(CONFIG_PATH)
        self.server_thread: threading.Thread | None = None
        self.httpd: socketserver.TCPServer | None = None
        self.is_syncing = False

        self.url_var = StringVar(value=self.config.supabase_url)
        self.key_var = StringVar(value=self.config.supabase_key)
        self.bucket_var = StringVar(value=self.config.bucket_name)
        self.table_var = StringVar(value=self.config.table_name)
        self.delete_missing_var = BooleanVar(value=self.config.delete_missing_from_cloud)

        self._build_ui()
        self._refresh_folder_tree()

    def _build_ui(self) -> None:
        main = ttk.Frame(self.root, padding=12)
        main.pack(fill="both", expand=True)

        # --- Supabase Settings ---
        cloud_frame = ttk.LabelFrame(main, text="1. Cloud Sync Settings (Supabase)", padding=10)
        cloud_frame.pack(fill="x", pady=(0, 10))
        cloud_frame.columnconfigure(1, weight=1)
        cloud_frame.columnconfigure(3, weight=1)

        ttk.Label(cloud_frame, text="Supabase URL:").grid(row=0, column=0, sticky="w", padx=(0, 6), pady=3)
        ttk.Entry(cloud_frame, textvariable=self.url_var).grid(row=0, column=1, columnspan=3, sticky="ew", pady=3)

        ttk.Label(cloud_frame, text="Supabase Key:").grid(row=1, column=0, sticky="w", padx=(0, 6), pady=3)
        ttk.Entry(cloud_frame, textvariable=self.key_var, show="*").grid(
            row=1, column=1, columnspan=3, sticky="ew", pady=3
        )

        ttk.Label(cloud_frame, text="Storage Bucket:").grid(row=2, column=0, sticky="w", padx=(0, 6), pady=3)
        ttk.Entry(cloud_frame, textvariable=self.bucket_var, width=22).grid(row=2, column=1, sticky="w", pady=3)

        ttk.Label(cloud_frame, text="Table Name:").grid(row=2, column=2, sticky="e", padx=(12, 6), pady=3)
        ttk.Entry(cloud_frame, textvariable=self.table_var, width=22).grid(row=2, column=3, sticky="w", pady=3)

        ttk.Checkbutton(
            cloud_frame,
            text="Remove deleted local PDFs from cloud on sync",
            variable=self.delete_missing_var,
        ).grid(row=3, column=0, columnspan=2, sticky="w", pady=(4, 0))

        ttk.Button(cloud_frame, text="Save Settings & Update Web Config", command=self.save_settings).grid(
            row=3, column=2, columnspan=2, sticky="e", pady=(4, 0)
        )

        # --- Multiple Folder Locations ---
        folder_frame = ttk.LabelFrame(
            main, text="2. Multiple Laptop Folder Locations (Spool PDFs)", padding=10
        )
        folder_frame.pack(fill="both", expand=True, pady=(0, 10))

        cols = ("enabled", "label", "subfolders", "path")
        self.tree = ttk.Treeview(folder_frame, columns=cols, show="headings", height=7)
        self.tree.heading("enabled", text="Enabled")
        self.tree.heading("label", text="Folder Label (Shown on Mobile)")
        self.tree.heading("subfolders", text="Subfolders")
        self.tree.heading("path", text="Laptop Folder Path")

        self.tree.column("enabled", width=70, anchor="center")
        self.tree.column("label", width=210, anchor="w")
        self.tree.column("subfolders", width=85, anchor="center")
        self.tree.column("path", width=460, anchor="w")
        self.tree.pack(side="left", fill="both", expand=True)

        scroll = ttk.Scrollbar(folder_frame, orient="vertical", command=self.tree.yview)
        scroll.pack(side="left", fill="y")
        self.tree.configure(yscrollcommand=scroll.set)

        btn_col = ttk.Frame(folder_frame, padding=(10, 0, 0, 0))
        btn_col.pack(side="left", fill="y")

        ttk.Button(btn_col, text="+ Add Folder...", command=self.add_folder, width=18).pack(pady=(0, 6))
        ttk.Button(btn_col, text="Edit Label", command=self.edit_folder_label, width=18).pack(pady=(0, 6))
        ttk.Button(btn_col, text="Toggle Enable", command=self.toggle_folder, width=18).pack(pady=(0, 6))
        ttk.Button(btn_col, text="Toggle Subfolders", command=self.toggle_subfolders, width=18).pack(pady=(0, 6))
        ttk.Button(btn_col, text="Remove Selected", command=self.remove_folder, width=18).pack(pady=(0, 6))

        # --- Actions & Progress ---
        action_frame = ttk.Frame(main)
        action_frame.pack(fill="x", pady=(0, 8))

        self.sync_btn = ttk.Button(action_frame, text="Sync All Folders Now", command=self.start_sync)
        self.sync_btn.pack(side="left", padx=(0, 8))

        ttk.Button(action_frame, text="Open HTML Site (Laptop Preview)", command=self.open_web_preview).pack(
            side="left", padx=(0, 8)
        )

        self.progress = ttk.Progressbar(action_frame, mode="determinate")
        self.progress.pack(side="left", fill="x", expand=True)

        # --- Log Output ---
        log_frame = ttk.LabelFrame(main, text="Sync Log", padding=8)
        log_frame.pack(fill="both", expand=True)

        self.log_box = ScrolledText(log_frame, height=10, state="disabled", font=("Consolas", 9))
        self.log_box.pack(fill="both", expand=True)

    def log(self, message: str) -> None:
        def _append() -> None:
            self.log_box.configure(state="normal")
            self.log_box.insert(END, message + "\n")
            self.log_box.see(END)
            self.log_box.configure(state="disabled")

        self.root.after(0, _append)

    def _refresh_folder_tree(self) -> None:
        for item in self.tree.get_children():
            self.tree.delete(item)
        for idx, folder in enumerate(self.config.folders):
            self.tree.insert(
                "",
                END,
                iid=str(idx),
                values=(
                    "Yes" if folder.enabled else "No",
                    folder.label,
                    "Yes" if folder.include_subfolders else "No",
                    folder.path,
                ),
            )

    def _persist_config(self) -> None:
        self.config.supabase_url = self.url_var.get().strip()
        self.config.supabase_key = self.key_var.get().strip()
        self.config.bucket_name = self.bucket_var.get().strip() or "spool-pdfs"
        self.config.table_name = self.table_var.get().strip() or "spool_drawings"
        self.config.delete_missing_from_cloud = self.delete_missing_var.get()
        self.config.save(CONFIG_PATH)

    def save_settings(self) -> None:
        self._persist_config()
        write_web_config(
            self.config.supabase_url,
            self.config.supabase_key,
            self.config.bucket_name,
            self.config.table_name,
        )
        self.log("[CONFIG] Saved sync_config.json and updated web/config.js.")
        messagebox.showinfo("Saved", "Settings saved and web/config.js updated.")

    def add_folder(self) -> None:
        chosen = filedialog.askdirectory(title="Select Spool Drawings PDF Folder")
        if not chosen:
            return
        folder_path = str(Path(chosen))
        default_label = Path(chosen).name or "Spools"
        label = simpledialog.askstring(
            "Folder Label",
            "Enter a label for this folder (shown on Mobile & Web):",
            initialvalue=default_label,
            parent=self.root,
        )
        if not label:
            return

        existing_ids = {f.id for f in self.config.folders}
        base_id = slugify_id(label)
        folder_id = base_id
        counter = 2
        while folder_id in existing_ids:
            folder_id = f"{base_id}-{counter}"
            counter += 1

        self.config.folders.append(
            FolderSource(
                id=folder_id,
                label=label.strip(),
                path=folder_path,
                enabled=True,
                include_subfolders=True,
            )
        )
        self._persist_config()
        self._refresh_folder_tree()
        self.log(f"[FOLDER] Added '{label.strip()}' -> {folder_path}")

    def _get_selected_index(self) -> int | None:
        sel = self.tree.selection()
        if not sel:
            messagebox.showwarning("No Selection", "Please select a folder row first.")
            return None
        return int(sel[0])

    def edit_folder_label(self) -> None:
        idx = self._get_selected_index()
        if idx is None:
            return
        folder = self.config.folders[idx]
        new_label = simpledialog.askstring(
            "Edit Folder Label",
            "New label:",
            initialvalue=folder.label,
            parent=self.root,
        )
        if new_label and new_label.strip():
            folder.label = new_label.strip()
            self._persist_config()
            self._refresh_folder_tree()

    def toggle_folder(self) -> None:
        idx = self._get_selected_index()
        if idx is None:
            return
        self.config.folders[idx].enabled = not self.config.folders[idx].enabled
        self._persist_config()
        self._refresh_folder_tree()

    def toggle_subfolders(self) -> None:
        idx = self._get_selected_index()
        if idx is None:
            return
        self.config.folders[idx].include_subfolders = not self.config.folders[idx].include_subfolders
        self._persist_config()
        self._refresh_folder_tree()

    def remove_folder(self) -> None:
        idx = self._get_selected_index()
        if idx is None:
            return
        removed = self.config.folders.pop(idx)
        self._persist_config()
        self._refresh_folder_tree()
        self.log(f"[FOLDER] Removed '{removed.label}'")

    def start_sync(self) -> None:
        if self.is_syncing:
            return
        self._persist_config()
        write_web_config(
            self.config.supabase_url,
            self.config.supabase_key,
            self.config.bucket_name,
            self.config.table_name,
        )
        if not self.config.supabase_url or not self.config.supabase_key:
            messagebox.showerror("Missing Credentials", "Please enter your Supabase URL and Key first.")
            return
        if not any(f.enabled for f in self.config.folders):
            messagebox.showerror("No Folders", "Please add and enable at least one PDF folder location.")
            return

        self.is_syncing = True
        self.sync_btn.configure(state="disabled")
        self.progress["value"] = 0

        def _worker() -> None:
            try:
                def _on_progress(current: int, total: int) -> None:
                    pct = (current / total * 100) if total else 100
                    self.root.after(0, lambda p=pct: self.progress.configure(value=p))

                sync_to_supabase(self.config, log=self.log, progress=_on_progress, cache_path=CACHE_PATH)
            except Exception as exc:
                self.log(f"[ERROR] Sync failed: {exc}")
                self.root.after(0, lambda e=str(exc): messagebox.showerror("Sync Error", e))
            finally:
                self.is_syncing = False
                self.root.after(0, lambda: self.sync_btn.configure(state="normal"))

        threading.Thread(target=_worker, daemon=True).start()

    def open_web_preview(self) -> None:
        if not WEB_DIR.exists():
            messagebox.showerror("Missing Web Folder", f"Web directory not found: {WEB_DIR}")
            return
        if self.server_thread is None:
            handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(WEB_DIR))
            socketserver.TCPServer.allow_reuse_address = True
            self.httpd = socketserver.TCPServer(("127.0.0.1", 8765), handler)
            self.server_thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
            self.server_thread.start()
            self.log("[WEB] Local preview server started at http://127.0.0.1:8765")
        webbrowser.open("http://127.0.0.1:8765")


def run_cli_sync() -> int:
    config = SyncConfig.load(CONFIG_PATH)
    write_web_config(config.supabase_url, config.supabase_key, config.bucket_name, config.table_name)
    summary = sync_to_supabase(config, log=print, cache_path=CACHE_PATH)
    return 1 if summary["failed"] > 0 else 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Spool Drawings Laptop Sync")
    parser.add_argument("--sync", action="store_true", help="Run headless CLI sync using sync_config.json")
    args = parser.parse_args()

    if args.sync:
        return run_cli_sync()

    root = Tk()
    SpoolSyncGUI(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
