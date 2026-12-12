"""Shot & project media file-and-DB operations (zero Streamlit dependency)."""

import json
import os
from pathlib import Path
import shutil
from typing import Any

from core.file_utils import ScannedVideoFile, safe_unlink_file
from core.protocols import DBProtocol


def delete_shot_keyframe(db: DBProtocol, shot_id: int, kf_path: str) -> bool:
    """刪除分鏡首幀圖實體檔並清空資料庫 keyframe_path。"""
    removed = safe_unlink_file(kf_path)
    db.update_shot(shot_id, keyframe_path="")
    return removed


def delete_shot_voice(db: DBProtocol, shot_id: int, voice_path: str) -> bool:
    """刪除分鏡配音實體檔並清空資料庫 voice_path。"""
    removed = safe_unlink_file(voice_path)
    db.update_shot(shot_id, voice_path="")
    return removed


def delete_shot_clip(db: DBProtocol, shot_id: int, clip_path: str) -> bool:
    """刪除分鏡影片實體檔並重設資料庫 clip_path 與裁切時間。"""
    removed = safe_unlink_file(clip_path)
    db.update_shot(shot_id, clip_path="", trim_start=0.0, trim_end=0.0)
    return removed


def delete_shot_with_files(db: DBProtocol, shot_id: int) -> dict[str, Any]:
    """刪除分鏡資料列並一併清理 clip_path / keyframe_path / voice_path 實體檔，避免孤兒檔。"""
    shot = db.get_shot(shot_id)
    if not shot:
        return {"deleted": False, "removed_files": []}

    removed_files: list[str] = []
    for field in ("clip_path", "keyframe_path", "voice_path"):
        raw_path = (shot.get(field) or "").strip()
        if raw_path and safe_unlink_file(raw_path):
            removed_files.append(raw_path)

    db.delete_shot(shot_id)
    return {"deleted": True, "removed_files": removed_files}


def persist_project_media_file(
    db: DBProtocol,
    proj_id: int,
    field_name: str,
    filename: str,
    data: bytes,
    subdir: str = "media",
) -> Path:
    """將專案媒體位元組寫入專案資料夾並更新 SQLite 欄位。"""
    proj_dir = db.PROJ_DIR / f"proj_{proj_id}"
    media_dir = proj_dir / subdir
    media_dir.mkdir(parents=True, exist_ok=True)
    ext = Path(filename).suffix or ".bin"
    dest = media_dir / f"{field_name}{ext}"
    dest.write_bytes(data)
    db.update_project(proj_id, **{field_name: str(dest)})
    return dest


def get_project_inbox_dir(db: DBProtocol, proj_id: int) -> Path:
    """回傳指定專案的收件匣目錄路徑。"""
    return db.PROJ_DIR / f"proj_{proj_id}" / "inbox"


def get_imported_downloads_path(db: DBProtocol, proj_id: int) -> Path:
    """回傳指定專案的 Downloads 已匯入指紋紀錄檔路徑。"""
    return db.PROJ_DIR / f"proj_{proj_id}" / "imported_downloads.json"


def load_imported_download_fingerprints(db: DBProtocol, proj_id: int) -> set[tuple[str, int, int]]:
    """讀取專案已匯入的 Downloads 影片指紋 (name, size, mtime_ns)。"""
    fp_path = get_imported_downloads_path(db, proj_id)
    if not fp_path.exists():
        return set()
    try:
        raw = json.loads(fp_path.read_text(encoding="utf-8"))
        if not isinstance(raw, list):
            return set()
        result: set[tuple[str, int, int]] = set()
        for item in raw:
            if (
                isinstance(item, dict)
                and isinstance(item.get("name"), str)
                and isinstance(item.get("size"), int)
                and isinstance(item.get("mtime_ns"), int)
            ):
                result.add((item["name"], item["size"], item["mtime_ns"]))
        return result
    except (OSError, ValueError, TypeError):
        return set()


def save_imported_download_fingerprints(
    db: DBProtocol,
    proj_id: int,
    fingerprints: set[tuple[str, int, int]],
) -> Path:
    """儲存專案已匯入的 Downloads 影片指紋至 JSON。"""
    fp_path = get_imported_downloads_path(db, proj_id)
    fp_path.parent.mkdir(parents=True, exist_ok=True)
    payload = [
        {"name": name, "size": size, "mtime_ns": mtime_ns}
        for name, size, mtime_ns in sorted(fingerprints)
    ]
    fp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return fp_path


def record_imported_download_fingerprints(
    db: DBProtocol,
    proj_id: int,
    new_fingerprints: list[tuple[str, int, int]],
) -> set[tuple[str, int, int]]:
    """合併並寫回新增的 Downloads 已匯入指紋。"""
    existing = load_imported_download_fingerprints(db, proj_id)
    existing.update(new_fingerprints)
    save_imported_download_fingerprints(db, proj_id, existing)
    return existing


def save_shot_clip(
    db: DBProtocol,
    proj_id: int,
    shot: dict[str, Any],
    filename: str,
    *,
    source_path: Path | None = None,
    data: bytes | None = None,
) -> Path:
    """寫入分鏡影片至 clips/（強制刷新 mtime）、清理不同副檔名舊檔並更新 DB。"""
    if source_path is None and data is None:
        raise ValueError("必須提供 source_path 或 data")

    clips_dir = db.PROJ_DIR / f"proj_{proj_id}" / "clips"
    clips_dir.mkdir(parents=True, exist_ok=True)
    ext = Path(filename).suffix.lower() or ".mp4"
    order_index = int(shot["order_index"])
    shot_id = int(shot["id"])
    dest = clips_dir / f"shot_{order_index:03d}_id{shot_id}{ext}"

    if data is not None:
        dest.write_bytes(data)
    elif source_path is not None:
        shutil.copyfile(source_path, dest)
        os.utime(dest, None)

    safe_unlink_file(shot.get("clip_path"), keep_path=dest)
    db.update_shot(shot_id, clip_path=str(dest))
    return dest


def _move_inbox_file_to_imported(src_path: Path, inbox_dir: Path) -> Path:
    """將已消費的收件匣檔案移至 inbox/_imported/（撞名時自動附加流水號）。"""
    imported_dir = inbox_dir / "_imported"
    imported_dir.mkdir(parents=True, exist_ok=True)
    target = imported_dir / src_path.name
    if target.exists():
        stem = src_path.stem
        suffix = src_path.suffix
        idx = 1
        while True:
            candidate = imported_dir / f"{stem}_{idx}{suffix}"
            if not candidate.exists():
                target = candidate
                break
            idx += 1
    shutil.move(str(src_path), str(target))
    return target


def commit_batch_clip_imports(
    db: DBProtocol,
    proj_id: int,
    assignments: list[tuple[ScannedVideoFile, dict[str, Any]]],
) -> dict[str, Any]:
    """批次寫入已確認配對的分鏡影片，並依來源執行檔案消費生命週期（Downloads 記指紋／inbox 移出）。"""
    seen_shot_ids: set[int] = set()
    seen_order_indices: set[int] = set()
    for _, shot in assignments:
        sid = int(shot["id"])
        oidx = int(shot["order_index"])
        if sid in seen_shot_ids or oidx in seen_order_indices:
            raise ValueError(f"不允許將多支影片指派給同一鏡號（第 {oidx:02d} 鏡）")
        seen_shot_ids.add(sid)
        seen_order_indices.add(oidx)

    imported_shot_ids: list[int] = []
    imported_paths: list[str] = []
    moved_inbox_files: list[str] = []
    errors: list[str] = []
    new_download_fps: list[tuple[str, int, int]] = []

    for cand, shot in assignments:
        try:
            if cand.source in ("downloads", "inbox") and cand.path is not None:
                dest = save_shot_clip(db, proj_id, shot, cand.name, source_path=cand.path)
            elif cand.payload is not None:
                raw_bytes = (
                    cand.payload
                    if isinstance(cand.payload, (bytes, bytearray))
                    else cand.payload.getvalue()
                )
                dest = save_shot_clip(db, proj_id, shot, cand.name, data=bytes(raw_bytes))
            else:
                raise ValueError(f"找不到 {cand.name} 的來源檔案或位元組內容")

            imported_shot_ids.append(int(shot["id"]))
            imported_paths.append(str(dest))

            if cand.source == "downloads":
                new_download_fps.append(cand.fingerprint)
            elif cand.source == "inbox" and cand.path is not None:
                try:
                    moved = _move_inbox_file_to_imported(
                        cand.path, get_project_inbox_dir(db, proj_id)
                    )
                    moved_inbox_files.append(str(moved))
                except OSError as exc:
                    errors.append(f"{cand.name} 已匯入但無法移至 _imported/：{exc}")
        except (OSError, ValueError) as exc:
            errors.append(f"{cand.name} 匯入失敗：{exc}")

    if new_download_fps:
        record_imported_download_fingerprints(db, proj_id, new_download_fps)

    return {
        "imported_count": len(imported_shot_ids),
        "imported_shot_ids": imported_shot_ids,
        "imported_paths": imported_paths,
        "moved_inbox_files": moved_inbox_files,
        "errors": errors,
    }
