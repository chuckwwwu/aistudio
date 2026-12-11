"""Shot & project media file-and-DB operations (zero Streamlit dependency)."""

from pathlib import Path
from typing import Any

from core.file_utils import safe_unlink_file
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
