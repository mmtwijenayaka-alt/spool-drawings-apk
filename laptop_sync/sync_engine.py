"""Multi-folder PDF scanner and Supabase sync engine for Spool Drawings."""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from supabase import Client, create_client

DEFAULT_BUCKET = "spool-pdfs"
DEFAULT_TABLE = "spool_drawings"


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

        pattern = "**/*.pdf" if folder.include_subfolders else "*.pdf"
        pdf_files = sorted(
            p for p in root.glob(pattern) if p.is_file() and p.suffix.lower() == ".pdf"
        )
        if log:
            log(f"[SCAN] {folder.label}: found {len(pdf_files)} PDF(s) in {folder.path}")

        for pdf_path in pdf_files:
            rel_path = pdf_path.relative_to(root).as_posix()
            stat = pdf_path.stat()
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
                }
            )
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


def sync_to_supabase(
    config: SyncConfig,
    log: Optional[Callable[[str], None]] = None,
    progress: Optional[Callable[[int, int], None]] = None,
) -> dict:
    """Sync all enabled local PDF folders to Supabase Storage and Database."""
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

    emit(f"[CLOUD] Fetching existing drawing index from '{config.table_name}'...")
    existing_map = fetch_all_existing(client, config.table_name, emit)
    emit(f"[CLOUD] Found {len(existing_map)} existing record(s) in cloud.")

    uploaded = 0
    skipped = 0
    failed = 0
    total = len(local_items)
    now_iso = datetime.now(timezone.utc).isoformat()

    for idx, item in enumerate(local_items, start=1):
        if progress:
            progress(idx, total)

        local_path: Path = item["local_path"]
        try:
            file_hash = compute_sha256(local_path)
            existing = existing_map.get(item["id"])

            if existing and existing.get("file_hash") == file_hash:
                skipped += 1
                continue

            emit(f"[UPLOAD {idx}/{total}] {item['folder_label']} / {item['relative_path']}")
            with local_path.open("rb") as f:
                pdf_bytes = f.read()

            client.storage.from_(config.bucket_name).upload(
                path=item["storage_path"],
                file=pdf_bytes,
                file_options={
                    "content-type": "application/pdf",
                    "upsert": "true",
                },
            )

            row_payload = {
                "id": item["id"],
                "spool_name": item["spool_name"],
                "folder_id": item["folder_id"],
                "folder_label": item["folder_label"],
                "relative_path": item["relative_path"],
                "storage_path": item["storage_path"],
                "file_hash": file_hash,
                "file_size": item["file_size"],
                "updated_at": now_iso,
            }
            # Upsert preserves status, remarks, checked_by, checked_at on existing rows
            client.table(config.table_name).upsert(row_payload, on_conflict="id").execute()
            uploaded += 1
        except Exception as exc:
            failed += 1
            emit(f"[ERROR] Failed {item['relative_path']}: {exc}")

    deleted = 0
    if config.delete_missing_from_cloud:
        local_ids = {item["id"] for item in local_items}
        stale_ids = [row_id for row_id in existing_map if row_id not in local_ids]
        for stale_id in stale_ids:
            try:
                stale_path = existing_map[stale_id].get("storage_path")
                if stale_path:
                    client.storage.from_(config.bucket_name).remove([stale_path])
                client.table(config.table_name).delete().eq("id", stale_id).execute()
                deleted += 1
            except Exception as exc:
                emit(f"[WARN] Could not remove stale record {stale_id}: {exc}")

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
