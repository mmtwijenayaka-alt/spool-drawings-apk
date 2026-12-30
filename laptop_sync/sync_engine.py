"""Multi-folder PDF scanner and high-speed Supabase sync engine for 200,000+ Spool Drawings."""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from supabase import Client, create_client

DEFAULT_BUCKET = "spool-pdfs"
DEFAULT_TABLE = "spool_drawings"
UPLOAD_WORKERS = 8
DB_BATCH_SIZE = 500


@dataclass
class FolderSource:
    """Represents a single local folder location to sync PDFs from."""

    id: str
    label: str
    path: str
    enabled: bool = True
    include_subfolders: bool = True


@dataclass
class SyncConfig:
    """Persistent configuration for the laptop sync tool."""

    supabase_url: str = ""
    supabase_key: str = ""
    bucket_name: str = DEFAULT_BUCKET
    table_name: str = DEFAULT_TABLE
    delete_missing_from_cloud: bool = False
    folders: list[FolderSource] = field(default_factory=list)

    @classmethod
    def load(cls, config_path: Path) -> "SyncConfig":
        if not config_path.exists():
            return cls()
        data = json.loads(config_path.read_text(encoding="utf-8"))
        folders = [FolderSource(**f) for f in data.get("folders", [])]
        return cls(
            supabase_url=data.get("supabase_url", "").strip(),
            supabase_key=data.get("supabase_key", "").strip(),
            bucket_name=data.get("bucket_name", DEFAULT_BUCKET).strip() or DEFAULT_BUCKET,
            table_name=data.get("table_name", DEFAULT_TABLE).strip() or DEFAULT_TABLE,
            delete_missing_from_cloud=bool(data.get("delete_missing_from_cloud", False)),
            folders=folders,
        )

    def save(self, config_path: Path) -> None:
        payload = {
            "supabase_url": self.supabase_url.strip(),
            "supabase_key": self.supabase_key.strip(),
            "bucket_name": self.bucket_name.strip() or DEFAULT_BUCKET,
            "table_name": self.table_name.strip() or DEFAULT_TABLE,
            "delete_missing_from_cloud": self.delete_missing_from_cloud,
            "folders": [asdict(f) for f in self.folders],
        }
        config_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def slugify_id(text: str) -> str:
    """Create a safe ASCII identifier from a folder label or path."""
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "-", text.strip().lower()).strip("-")
    return cleaned or "folder"


def compute_sha256(file_path: Path) -> str:
    """Compute SHA-256 hex digest of a file in chunks."""
    h = hashlib.sha256()
    with file_path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def make_record_id(folder_id: str, relative_path: str) -> str:
    """Deterministic ID for a drawing based on folder_id and relative path."""
    raw = f"{folder_id}::{relative_path.replace(os.sep, '/').lower()}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:24]


def _walk_pdfs(root: Path, recursive: bool):
    """Fast os.scandir-based PDF walker for 200,000+ files."""
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    if entry.is_dir(follow_symlinks=False):
                        if recursive:
                            stack.append(Path(entry.path))
                    elif entry.is_file(follow_symlinks=False) and entry.name.lower().endswith(".pdf"):
                        yield Path(entry.path), entry.stat(follow_symlinks=False)
        except OSError:
            continue


def scan_folders(
    folders: list[FolderSource],
    log: Optional[Callable[[str], None]] = None,
) -> list[dict]:
    """Scan all enabled folder locations for PDF files."""
    items: list[dict] = []
    for folder in folders:
        if not folder.enabled:
            continue
        root = Path(folder.path)
        if not root.exists() or not root.is_dir():
            if log:
                log(f"[WARN] Folder not found, skipping: {folder.label} ({folder.path})")
            continue

        folder_count = 0
        for pdf_path, stat in _walk_pdfs(root, folder.include_subfolders):
            rel_path = pdf_path.relative_to(root).as_posix()
            storage_path = f"{folder.id}/{rel_path}"
            items.append(
                {
                    "id": make_record_id(folder.id, rel_path),
                    "spool_name": pdf_path.stem,
                    "folder_id": folder.id,
                    "folder_label": folder.label,
                    "relative_path": rel_path,
                    "storage_path": storage_path,
                    "local_path": pdf_path,
                    "file_size": stat.st_size,
                    "mtime_ns": stat.st_mtime_ns,
                }
            )
            folder_count += 1
        if log:
            log(f"[SCAN] {folder.label}: found {folder_count} PDF(s) in {folder.path}")
    return items


def fetch_all_existing(client: Client, table_name: str, emit: Callable[[str], None]) -> dict[str, dict]:
    """Fetch all existing drawing records from Supabase using 1,000-row pagination."""
    existing_map: dict[str, dict] = {}
    page_size = 1000
    offset = 0
    while True:
        resp = (
            client.table(table_name)
            .select("id,file_hash,storage_path")
            .range(offset, offset + page_size - 1)
            .execute()
        )
        rows = resp.data or []
        for row in rows:
            existing_map[row["id"]] = row
        if len(rows) < page_size:
            break
        offset += page_size
        if offset % 10000 == 0:
            emit(f"[CLOUD] Loaded {offset} existing records...")
    return existing_map


def _load_local_cache(cache_path: Optional[Path]) -> dict[str, dict]:
    if not cache_path or not cache_path.exists():
        return {}
    try:
        return json.loads(cache_path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_local_cache(cache_path: Optional[Path], cache: dict[str, dict]) -> None:
    if not cache_path:
        return
    try:
        cache_path.write_text(json.dumps(cache), encoding="utf-8")
    except Exception:
        pass


def sync_to_supabase(
    config: SyncConfig,
    log: Optional[Callable[[str], None]] = None,
    progress: Optional[Callable[[int, int], None]] = None,
    cache_path: Optional[Path] = None,
) -> dict:
    """Sync all enabled local PDF folders to Supabase Storage and Database (parallel + resumable)."""
    if not config.supabase_url or not config.supabase_key:
        raise ValueError("Supabase URL and Key are required before syncing.")

    enabled_folders = [f for f in config.folders if f.enabled]
    if not enabled_folders:
        raise ValueError("No enabled folder locations configured.")

    def emit(msg: str) -> None:
        if log:
            log(msg)

    client: Client = create_client(config.supabase_url, config.supabase_key)
    local_items = scan_folders(config.folders, log=emit)
    total = len(local_items)

    emit(f"[CLOUD] Fetching existing drawing index from '{config.table_name}'...")
    existing_map = fetch_all_existing(client, config.table_name, emit)
    emit(f"[CLOUD] Found {len(existing_map)} existing record(s) in cloud.")

    local_cache = _load_local_cache(cache_path)
    to_process: list[dict] = []
    skipped = 0

    for item in local_items:
        rec_id = item["id"]
        existing = existing_map.get(rec_id)
        cached = local_cache.get(rec_id)
        if (
            existing
            and cached
            and cached.get("size") == item["file_size"]
            and cached.get("mtime_ns") == item["mtime_ns"]
            and cached.get("hash") == existing.get("file_hash")
        ):
            skipped += 1
            continue
        to_process.append(item)

    emit(f"[PLAN] Total: {total} | Fast-skipped unchanged: {skipped} | To check/upload: {len(to_process)}")

    thread_local = threading.local()
    lock = threading.Lock()
    uploaded = 0
    failed = 0
    processed = skipped
    pending_db_rows: list[dict] = []
    now_iso = datetime.now(timezone.utc).isoformat()

    def get_worker_client() -> Client:
        c = getattr(thread_local, "client", None)
        if c is None:
            c = create_client(config.supabase_url, config.supabase_key)
            thread_local.client = c
        return c

    def flush_db_batch(force: bool = False) -> None:
        nonlocal pending_db_rows
        if not pending_db_rows:
            return
        if not force and len(pending_db_rows) < DB_BATCH_SIZE:
            return
        batch = pending_db_rows
        pending_db_rows = []
        client.table(config.table_name).upsert(batch, on_conflict="id").execute()
        _save_local_cache(cache_path, local_cache)

    def process_one(item: dict) -> tuple[str, Optional[dict], Optional[str]]:
        local_path: Path = item["local_path"]
        rec_id = item["id"]
        try:
            file_hash = compute_sha256(local_path)
            existing = existing_map.get(rec_id)
            if existing and existing.get("file_hash") == file_hash:
                return ("skipped", {"id": rec_id, "size": item["file_size"], "mtime_ns": item["mtime_ns"], "hash": file_hash}, None)

            wc = get_worker_client()
            with local_path.open("rb") as f:
                pdf_bytes = f.read()

            wc.storage.from_(config.bucket_name).upload(
                path=item["storage_path"],
                file=pdf_bytes,
                file_options={
                    "content-type": "application/pdf",
                    "upsert": "true",
                },
            )
            row_payload = {
                "id": rec_id,
                "spool_name": item["spool_name"],
                "folder_id": item["folder_id"],
                "folder_label": item["folder_label"],
                "relative_path": item["relative_path"],
                "storage_path": item["storage_path"],
                "file_hash": file_hash,
                "file_size": item["file_size"],
                "updated_at": now_iso,
            }
            cache_entry = {"id": rec_id, "size": item["file_size"], "mtime_ns": item["mtime_ns"], "hash": file_hash}
            return ("uploaded", (row_payload, cache_entry), None)
        except Exception as exc:
            return ("failed", None, f"{item['relative_path']}: {exc}")

    if progress:
        progress(processed, total)

    with ThreadPoolExecutor(max_workers=UPLOAD_WORKERS) as pool:
        futures = [pool.submit(process_one, item) for item in to_process]
        for fut in as_completed(futures):
            status, payload, err = fut.result()
            with lock:
                processed += 1
                if status == "skipped" and payload:
                    skipped += 1
                    local_cache[payload["id"]] = {
                        "size": payload["size"],
                        "mtime_ns": payload["mtime_ns"],
                        "hash": payload["hash"],
                    }
                elif status == "uploaded" and payload:
                    row_payload, cache_entry = payload
                    uploaded += 1
                    pending_db_rows.append(row_payload)
                    local_cache[cache_entry["id"]] = {
                        "size": cache_entry["size"],
                        "mtime_ns": cache_entry["mtime_ns"],
                        "hash": cache_entry["hash"],
                    }
                    flush_db_batch(force=False)
                else:
                    failed += 1
                    if err:
                        emit(f"[ERROR] Failed {err}")

                if processed % 100 == 0 or processed == total:
                    if progress:
                        progress(processed, total)
                    emit(f"[PROGRESS] {processed}/{total} processed (Uploaded: {uploaded}, Skipped: {skipped}, Failed: {failed})")

    flush_db_batch(force=True)
    _save_local_cache(cache_path, local_cache)

    deleted = 0
    if config.delete_missing_from_cloud:
        local_ids = {item["id"] for item in local_items}
        stale_ids = [row_id for row_id in existing_map if row_id not in local_ids]
        for i in range(0, len(stale_ids), 100):
            chunk_ids = stale_ids[i : i + 100]
            try:
                paths = [existing_map[sid]["storage_path"] for sid in chunk_ids if existing_map[sid].get("storage_path")]
                if paths:
                    client.storage.from_(config.bucket_name).remove(paths)
                client.table(config.table_name).delete().in_("id", chunk_ids).execute()
                deleted += len(chunk_ids)
            except Exception as exc:
                emit(f"[WARN] Could not remove stale batch: {exc}")

    summary = {
        "total_scanned": total,
        "uploaded": uploaded,
        "skipped_unchanged": skipped,
        "deleted": deleted,
        "failed": failed,
    }
    emit(
        f"[DONE] Scanned: {total} | Uploaded/Updated: {uploaded} | "
        f"Unchanged: {skipped} | Deleted: {deleted} | Failed: {failed}"
    )
    return summary
