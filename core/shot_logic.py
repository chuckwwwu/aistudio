"""Shot & project media file-and-DB operations (zero Streamlit dependency)."""

from collections.abc import MutableMapping
import json
import os
from pathlib import Path
import shutil
from typing import Any, Callable

from core.file_utils import ScannedVideoFile, safe_unlink_file
from core.protocols import AIEngineProtocol, DBProtocol, VideoEngineProtocol
from core.storyboard_params import prioritize_keyframe_refs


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


def should_default_scene_continuity(
    shot: dict[str, Any],
    prev_shot: dict[str, Any] | None,
) -> bool:
    """同 scene_id 且上一鏡有尾幀（clip_path）或首幀（keyframe_path）時預設開啟同場連戲參考。"""
    if not prev_shot:
        return False
    cur_sc = (shot.get("scene_id") or "").strip()
    prev_sc = (prev_shot.get("scene_id") or "").strip()
    if not cur_sc or cur_sc != prev_sc:
        return False
    prev_clip = (prev_shot.get("clip_path") or "").strip()
    if prev_clip and Path(prev_clip).exists():
        return True
    prev_kf = (prev_shot.get("keyframe_path") or "").strip()
    return bool(prev_kf and Path(prev_kf).exists())


def sync_continuity_checkbox_state(
    state: MutableMapping[str, Any],
    shot_id: int,
    has_prev_visual: bool,
    default_enabled: bool,
) -> str:
    """同步同場連戲勾選框的 session_state 預設值，保留使用者手動選擇。"""
    key = f"kf_cont_{shot_id}"
    default_sig_key = f"_kf_cont_default_{shot_id}"
    target = bool(default_enabled) if has_prev_visual else False

    if not has_prev_visual:
        state[key] = False
        state[default_sig_key] = False
        return key

    if key not in state:
        state[key] = target
        state[default_sig_key] = target
        return key

    prev_default = state.get(default_sig_key)
    if prev_default != target:
        if prev_default is None or bool(state[key]) == bool(prev_default):
            state[key] = target
        state[default_sig_key] = target

    return key


def resolve_continuity_ref_image(
    prev_shot: dict[str, Any] | None,
    kf_dir: Path,
    video_engine: VideoEngineProtocol | None = None,
    default_tail_cut: float = 0.0,
) -> str | None:
    """取得上一鏡連戲參考圖：優先擷取上一鏡尾幀，無則退回上一鏡首幀圖。"""
    if not prev_shot:
        return None
    prev_clip = (prev_shot.get("clip_path") or "").strip()
    if prev_clip and Path(prev_clip).exists() and video_engine is not None:
        clip_p = Path(prev_clip)
        kf_dir.mkdir(parents=True, exist_ok=True)
        cont_path = kf_dir / f"_cont_prev_{prev_shot['id']}.jpg"
        try:
            need_extract = not cont_path.exists() or cont_path.stat().st_mtime_ns < clip_p.stat().st_mtime_ns
            if need_extract:
                video_engine.extract_last_frame(
                    video_path=clip_p,
                    output_image_path=cont_path,
                    trim_start=float(prev_shot.get("trim_start") or 0.0),
                    trim_end=float(prev_shot.get("trim_end") or 0.0),
                    default_tail_cut=default_tail_cut,
                )
            if cont_path.exists():
                return str(cont_path)
        except Exception:
            pass
    prev_kf = (prev_shot.get("keyframe_path") or "").strip()
    if prev_kf and Path(prev_kf).exists():
        return prev_kf
    return None


def batch_generate_missing_keyframes(
    db: DBProtocol,
    ai_engine: AIEngineProtocol,
    video_engine: VideoEngineProtocol | None,
    shots: list[dict[str, Any]],
    char_map: dict[int, dict[str, Any]],
    kf_dir: Path,
    api_key: str,
    image_model: str,
    style_prompt: str,
    aspect_ratio: str = "16:9",
    scene_filter: str = "__ALL__",
    use_scene_continuity: bool = True,
    default_tail_cut: float = 0.0,
    progress_cb: Callable[[int, int, str], None] | None = None,
) -> dict[str, Any]:
    """循序批次補齊未生成首幀圖的分鏡，已生成者略過、單鏡失敗跳過不中斷。"""
    ordered = [dict(s) for s in sorted(shots, key=lambda item: int(item.get("order_index") or 0))]
    kf_dir.mkdir(parents=True, exist_ok=True)

    targets: list[tuple[int, dict[str, Any]]] = []
    skipped_count = 0
    for idx, s in enumerate(ordered):
        sc = (s.get("scene_id") or "").strip()
        if scene_filter != "__ALL__" and sc != scene_filter:
            continue
        kf = (s.get("keyframe_path") or "").strip()
        if kf and Path(kf).exists():
            skipped_count += 1
            continue
        targets.append((idx, s))

    total_missing = len(targets)
    generated_shot_ids: list[int] = []
    errors: list[str] = []

    for step_idx, (orig_pos, shot) in enumerate(targets, start=1):
        shot_id = int(shot["id"])
        order_idx = int(shot.get("order_index") or step_idx)
        if progress_cb is not None:
            progress_cb(step_idx - 1, total_missing, f"正在生成第 {order_idx:02d} 鏡首幀圖（{step_idx}/{total_missing}）...")

        prev_shot = ordered[orig_pos - 1] if orig_pos > 0 else None
        cont_path: str | None = None
        if use_scene_continuity and should_default_scene_continuity(shot, prev_shot):
            cont_path = resolve_continuity_ref_image(
                prev_shot,
                kf_dir=kf_dir,
                video_engine=video_engine,
                default_tail_cut=default_tail_cut,
            )

        ref_plan = prioritize_keyframe_refs(
            shot,
            char_map,
            max_refs=4,
            check_exists=True,
            continuity_ref_path=cont_path,
        )
        kf_prompt = ai_engine.build_platform_prompt(
            style_prompt=style_prompt,
            shot=shot,
            char_map=char_map,
            source_ai="Google Flow",
            lang="en",
            include_dialogue=False,
            aspect_ratio=aspect_ratio,
            prompt_mode="keyframe_image",
        )
        dest_kf = kf_dir / f"shot_{order_idx:03d}_id{shot_id}.png"
        try:
            ai_engine.generate_keyframe_image(
                api_key=api_key,
                image_model=image_model,
                prompt_text=kf_prompt,
                ref_image_paths=ref_plan["ref_paths"],
                aspect_ratio=aspect_ratio,
                output_path=dest_kf,
                continuity_ref_path=cont_path,
            )
            db.update_shot(shot_id, keyframe_path=str(dest_kf))
            ordered[orig_pos]["keyframe_path"] = str(dest_kf)
            generated_shot_ids.append(shot_id)
        except Exception as exc:
            errors.append(f"第 {order_idx:02d} 鏡失敗：{exc}")

    if progress_cb is not None and total_missing > 0:
        progress_cb(total_missing, total_missing, f"批次首幀補齊完成（成功 {len(generated_shot_ids)} / {total_missing}）")

    return {
        "generated_count": len(generated_shot_ids),
        "generated_shot_ids": generated_shot_ids,
        "skipped_count": skipped_count,
        "failed_count": len(errors),
        "errors": errors,
    }
