from contextlib import contextmanager
import json
import shutil
import sqlite3
from pathlib import Path

BASE_DIR = Path(__file__).parent
DB_PATH = BASE_DIR / "studio.db"
CHAR_DIR = BASE_DIR / "assets" / "characters"
PROJ_DIR = BASE_DIR / "projects"

CHAR_DIR.mkdir(parents=True, exist_ok=True)
PROJ_DIR.mkdir(parents=True, exist_ok=True)

_MIGRATIONS = {
    "characters": [
        ("visual_anchor_zh", "TEXT DEFAULT ''"),
        ("asset_type", "TEXT DEFAULT 'character'"),
        ("en_alias", "TEXT DEFAULT ''"),
        ("short_anchor", "TEXT DEFAULT ''"),
        ("voice_profile", "TEXT DEFAULT ''"),
        ("project_id", "INTEGER DEFAULT NULL"),
    ],
    "projects": [
        ("aspect_ratio", "TEXT DEFAULT '16:9'"),
        ("default_tail_cut", "REAL DEFAULT 0.0"),
        ("bgm_path", "TEXT DEFAULT ''"),
        ("intro_path", "TEXT DEFAULT ''"),
        ("outro_path", "TEXT DEFAULT ''"),
        ("logo_path", "TEXT DEFAULT ''"),
        ("color_preset", "TEXT DEFAULT 'none'"),
        ("transition_sec", "REAL DEFAULT 0.0"),
        ("audio_ducking", "INTEGER DEFAULT 1"),
        ("denoise_enabled", "INTEGER DEFAULT 0"),
        ("selected_char_ids", "TEXT DEFAULT '[]'"),
        ("clip_duration_preset", "TEXT DEFAULT 'short_4_5s'"),
    ],
    "shots": [
        ("source_ai", "TEXT DEFAULT 'Google Flow'"),
        ("crop_zoom", "REAL DEFAULT 1.0"),
        ("keyframe_path", "TEXT DEFAULT ''"),
        ("action_prompt_zh", "TEXT DEFAULT ''"),
        ("scene_id", "TEXT DEFAULT ''"),
        ("duration_sec", "REAL DEFAULT 5.0"),
        ("location_id", "INTEGER DEFAULT NULL"),
        ("voice_path", "TEXT DEFAULT ''"),
        ("voice_mode", "TEXT DEFAULT 'replace'"),
        ("start_frame_prompt", "TEXT DEFAULT ''"),
        ("speaker_id", "INTEGER DEFAULT NULL"),
        ("dialogue_mode", "TEXT DEFAULT 'global'"),
    ],
}

_CHARACTER_ALLOWED_COLS = {
    "name",
    "visual_anchor",
    "visual_anchor_zh",
    "asset_type",
    "en_alias",
    "short_anchor",
    "voice_profile",
    "ref_images",
    "project_id",
}

_PROJECT_ALLOWED_COLS = {
    "title",
    "style_prompt",
    "story_text",
    "aspect_ratio",
    "default_tail_cut",
    "bgm_path",
    "intro_path",
    "outro_path",
    "logo_path",
    "color_preset",
    "transition_sec",
    "audio_ducking",
    "denoise_enabled",
    "selected_char_ids",
    "clip_duration_preset",
}

_SHOT_ALLOWED_COLS = {
    "order_index",
    "character_ids",
    "scene_setting",
    "action_prompt",
    "action_prompt_zh",
    "camera_movement",
    "dialogue",
    "clip_path",
    "trim_start",
    "trim_end",
    "source_ai",
    "crop_zoom",
    "keyframe_path",
    "scene_id",
    "duration_sec",
    "location_id",
    "voice_path",
    "voice_mode",
    "start_frame_prompt",
    "speaker_id",
    "dialogue_mode",
}


@contextmanager
def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _migrate_legacy_json(conn: sqlite3.Connection):
    """將舊版 project_media.json 與 shot_extras.json 的資料安全匯入 SQLite"""
    projects = conn.execute("SELECT id, bgm_path, intro_path, outro_path, logo_path FROM projects").fetchall()
    for p in projects:
        pid = p["id"]
        proj_dir = PROJ_DIR / f"proj_{pid}"

        media_json = proj_dir / "project_media.json"
        if media_json.exists():
            try:
                media = json.loads(media_json.read_text(encoding="utf-8"))
                updates = {}
                for key in ("bgm_path", "intro_path", "outro_path", "logo_path"):
                    val = str(media.get(key, "") or "").strip()
                    if val and not (p[key] or "").strip():
                        updates[key] = val
                if updates:
                    cols = ", ".join(f"{k} = ?" for k in updates)
                    conn.execute(f"UPDATE projects SET {cols} WHERE id = ?", list(updates.values()) + [pid])
            except Exception:
                pass

        extras_json = proj_dir / "shot_extras.json"
        if extras_json.exists():
            try:
                extras = json.loads(extras_json.read_text(encoding="utf-8"))
                shots = conn.execute(
                    "SELECT id, source_ai, crop_zoom, keyframe_path FROM shots WHERE project_id = ?",
                    (pid,),
                ).fetchall()
                for s in shots:
                    meta = extras.get(str(s["id"]))
                    if not isinstance(meta, dict):
                        continue
                    s_updates = {}
                    src_ai = str(meta.get("source_ai", "") or "").strip()
                    if src_ai and (not s["source_ai"] or s["source_ai"] == "Google Flow") and src_ai != "Google Flow":
                        s_updates["source_ai"] = src_ai
                    if "crop_zoom" in meta:
                        try:
                            cz = float(meta["crop_zoom"])
                            if abs(float(s["crop_zoom"] or 1.0) - 1.0) < 1e-4 and abs(cz - 1.0) > 1e-4:
                                s_updates["crop_zoom"] = cz
                        except (TypeError, ValueError):
                            pass
                    kf = str(meta.get("keyframe_path", "") or "").strip()
                    if kf and not (s["keyframe_path"] or "").strip():
                        s_updates["keyframe_path"] = kf
                    if s_updates:
                        cols = ", ".join(f"{k} = ?" for k in s_updates)
                        conn.execute(f"UPDATE shots SET {cols} WHERE id = ?", list(s_updates.values()) + [s["id"]])
            except Exception:
                pass


def get_asset_dir(char_id: int, project_id: int | None = None) -> Path:
    """依資產是否綁定專案回傳對應的實體圖檔資料夾。"""
    if project_id is not None:
        return PROJ_DIR / f"proj_{int(project_id)}" / "assets" / f"char_{char_id}"
    return CHAR_DIR / f"char_{char_id}"


def _migrate_assets_to_projects(conn: sqlite3.Connection):
    """一次性無損遷移：將舊版全域資產歸屬到對應專案並搬移參考圖至 proj_{id}/assets/。"""
    proj_rows = conn.execute("SELECT id FROM projects ORDER BY id DESC").fetchall()
    if not proj_rows:
        return
    fallback_pid = int(proj_rows[0]["id"])

    shot_rows = conn.execute("SELECT project_id, location_id, character_ids FROM shots").fetchall()
    char_to_pid: dict[int, int] = {}
    for sr in shot_rows:
        pid = int(sr["project_id"])
        loc_id = sr["location_id"]
        if loc_id is not None and int(loc_id) not in char_to_pid:
            char_to_pid[int(loc_id)] = pid
        for cid in _parse_int_list(sr["character_ids"]):
            if cid not in char_to_pid:
                char_to_pid[cid] = pid

    char_rows = conn.execute("SELECT id, ref_images, project_id FROM characters").fetchall()
    for cr in char_rows:
        if cr["project_id"] is not None:
            continue
        cid = int(cr["id"])
        target_pid = char_to_pid.get(cid, fallback_pid)
        dest_dir = get_asset_dir(cid, target_pid)
        dest_dir.mkdir(parents=True, exist_ok=True)

        old_imgs = json.loads(cr["ref_images"] or "[]")
        new_imgs: list[str] = []
        legacy_root = CHAR_DIR.resolve()
        for idx, p_str in enumerate(old_imgs, start=1):
            p = Path(p_str)
            if not p.exists():
                continue
            dest_file = dest_dir / (p.name or f"ref_{idx}{p.suffix or '.png'}")
            try:
                if p.resolve() != dest_file.resolve():
                    shutil.copy2(p, dest_file)
                    try:
                        if legacy_root in p.resolve().parents and dest_file.exists():
                            p.unlink(missing_ok=True)
                    except OSError:
                        pass
                new_imgs.append(str(dest_file))
            except OSError:
                new_imgs.append(p_str)

        conn.execute(
            "UPDATE characters SET project_id = ?, ref_images = ? WHERE id = ?",
            (target_pid, json.dumps(new_imgs, ensure_ascii=False), cid),
        )
        legacy_char_dir = CHAR_DIR / f"char_{cid}"
        try:
            if legacy_char_dir.exists() and not any(legacy_char_dir.iterdir()):
                legacy_char_dir.rmdir()
        except OSError:
            pass


def init_db():
    with get_conn() as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS characters (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                visual_anchor TEXT NOT NULL,
                visual_anchor_zh TEXT DEFAULT '',
                asset_type TEXT DEFAULT 'character',
                en_alias TEXT DEFAULT '',
                short_anchor TEXT DEFAULT '',
                voice_profile TEXT DEFAULT '',
                ref_images TEXT DEFAULT '[]',
                project_id INTEGER DEFAULT NULL
            );
            CREATE TABLE IF NOT EXISTS projects (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                style_prompt TEXT NOT NULL,
                story_text TEXT DEFAULT '',
                aspect_ratio TEXT DEFAULT '16:9',
                default_tail_cut REAL DEFAULT 0.0,
                bgm_path TEXT DEFAULT '',
                intro_path TEXT DEFAULT '',
                outro_path TEXT DEFAULT '',
                logo_path TEXT DEFAULT '',
                color_preset TEXT DEFAULT 'none',
                transition_sec REAL DEFAULT 0.0,
                audio_ducking INTEGER DEFAULT 1,
                denoise_enabled INTEGER DEFAULT 0,
                selected_char_ids TEXT DEFAULT '[]',
                clip_duration_preset TEXT DEFAULT 'short_4_5s'
            );
            CREATE TABLE IF NOT EXISTS shots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                project_id INTEGER NOT NULL,
                order_index INTEGER NOT NULL,
                character_ids TEXT DEFAULT '[]',
                scene_setting TEXT DEFAULT '',
                action_prompt TEXT NOT NULL,
                action_prompt_zh TEXT DEFAULT '',
                camera_movement TEXT DEFAULT '',
                dialogue TEXT DEFAULT '',
                clip_path TEXT DEFAULT '',
                trim_start REAL DEFAULT 0.0,
                trim_end REAL DEFAULT 0.0,
                source_ai TEXT DEFAULT 'Google Flow',
                crop_zoom REAL DEFAULT 1.0,
                keyframe_path TEXT DEFAULT '',
                scene_id TEXT DEFAULT '',
                duration_sec REAL DEFAULT 5.0,
                location_id INTEGER DEFAULT NULL,
                voice_path TEXT DEFAULT '',
                voice_mode TEXT DEFAULT 'replace',
                start_frame_prompt TEXT DEFAULT '',
                speaker_id INTEGER DEFAULT NULL,
                dialogue_mode TEXT DEFAULT 'global'
            );
        """)

        added_cols: dict[str, set[str]] = {}
        for table, columns in _MIGRATIONS.items():
            existing = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
            added_cols[table] = set()
            for col_name, col_def in columns:
                if col_name not in existing:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_def}")
                    added_cols[table].add(col_name)

        _migrate_legacy_json(conn)
        if "project_id" in added_cols.get("characters", set()):
            _migrate_assets_to_projects(conn)


def add_character(
    name: str,
    visual_anchor: str,
    visual_anchor_zh: str = "",
    asset_type: str = "character",
    en_alias: str = "",
    short_anchor: str = "",
    voice_profile: str = "",
    project_id: int | None = None,
) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            """INSERT INTO characters
               (name, visual_anchor, visual_anchor_zh, asset_type, en_alias, short_anchor, voice_profile, project_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                name.strip(),
                visual_anchor.strip(),
                visual_anchor_zh.strip(),
                (asset_type or "character").strip(),
                en_alias.strip(),
                short_anchor.strip(),
                voice_profile.strip(),
                int(project_id) if project_id is not None else None,
            ),
        )
        char_id = cur.lastrowid
    get_asset_dir(char_id, project_id).mkdir(parents=True, exist_ok=True)
    return char_id


def update_character(char_id: int, **kwargs):
    clean = {}
    for k, v in kwargs.items():
        if k not in _CHARACTER_ALLOWED_COLS:
            continue
        if k == "ref_images" and isinstance(v, list):
            clean[k] = json.dumps(v, ensure_ascii=False)
        elif isinstance(v, str):
            clean[k] = v.strip()
        else:
            clean[k] = v
    if not clean:
        return
    cols = ", ".join(f"{k} = ?" for k in clean)
    vals = list(clean.values()) + [char_id]
    with get_conn() as conn:
        conn.execute(f"UPDATE characters SET {cols} WHERE id = ?", vals)


def update_character_images(char_id: int, image_paths: list[str]):
    update_character(char_id, ref_images=image_paths)


def list_characters(project_id: int | None = None, include_global: bool = False) -> list[dict]:
    with get_conn() as conn:
        if project_id is None:
            rows = conn.execute("SELECT * FROM characters ORDER BY id DESC").fetchall()
        elif include_global:
            rows = conn.execute(
                "SELECT * FROM characters WHERE project_id = ? OR project_id IS NULL ORDER BY id DESC",
                (int(project_id),),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM characters WHERE project_id = ? ORDER BY id DESC",
                (int(project_id),),
            ).fetchall()
    result = []
    for r in rows:
        d = dict(r)
        d["ref_images"] = json.loads(d["ref_images"])
        result.append(d)
    return result


def copy_characters_to_project(
    source_char_ids: list[int],
    target_project_id: int,
    skip_same_name: bool = True,
) -> dict:
    """將多個來源資產（連同鎖定詞、代稱與實體參考圖）批次複製到指定專案資料夾。"""
    copied: list[str] = []
    skipped: list[str] = []
    if not source_char_ids:
        return {"copied": copied, "skipped": skipped}

    target_pid = int(target_project_id)
    with get_conn() as conn:
        existing_names = {
            (r["name"] or "").strip()
            for r in conn.execute(
                "SELECT name FROM characters WHERE project_id = ?", (target_pid,)
            ).fetchall()
        }
        placeholders = ", ".join("?" for _ in source_char_ids)
        src_rows = conn.execute(
            f"SELECT * FROM characters WHERE id IN ({placeholders}) ORDER BY id ASC",
            [int(cid) for cid in source_char_ids],
        ).fetchall()

        for sr in src_rows:
            name = (sr["name"] or "").strip()
            if skip_same_name and name in existing_names:
                skipped.append(name)
                continue

            cur = conn.execute(
                """INSERT INTO characters
                   (name, visual_anchor, visual_anchor_zh, asset_type, en_alias, short_anchor, voice_profile, project_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    name,
                    sr["visual_anchor"],
                    sr["visual_anchor_zh"] or "",
                    sr["asset_type"] or "character",
                    sr["en_alias"] or "",
                    sr["short_anchor"] or "",
                    (sr["voice_profile"] or "") if "voice_profile" in sr.keys() else "",
                    target_pid,
                ),
            )
            new_cid = cur.lastrowid
            dest_dir = get_asset_dir(new_cid, target_pid)
            dest_dir.mkdir(parents=True, exist_ok=True)

            new_paths: list[str] = []
            for idx, p_str in enumerate(json.loads(sr["ref_images"] or "[]"), start=1):
                src_p = Path(p_str)
                if not src_p.exists():
                    continue
                dest_file = dest_dir / (src_p.name or f"ref_{idx}{src_p.suffix or '.png'}")
                shutil.copy2(src_p, dest_file)
                new_paths.append(str(dest_file))

            conn.execute(
                "UPDATE characters SET ref_images = ? WHERE id = ?",
                (json.dumps(new_paths, ensure_ascii=False), new_cid),
            )
            existing_names.add(name)
            copied.append(name)

    return {"copied": copied, "skipped": skipped}


def delete_character(char_id: int):
    with get_conn() as conn:
        conn.execute("DELETE FROM characters WHERE id = ?", (char_id,))
        conn.execute("UPDATE shots SET location_id = NULL WHERE location_id = ?", (char_id,))
        for row in conn.execute("SELECT id, character_ids FROM shots").fetchall():
            cids = _parse_int_list(row["character_ids"])
            if char_id in cids:
                new_cids = [x for x in cids if x != char_id]
                conn.execute("UPDATE shots SET character_ids = ? WHERE id = ?", (json.dumps(new_cids), row["id"]))
        for row in conn.execute("SELECT id, selected_char_ids FROM projects").fetchall():
            sids = _parse_int_list(row["selected_char_ids"])
            if char_id in sids:
                new_sids = [x for x in sids if x != char_id]
                conn.execute("UPDATE projects SET selected_char_ids = ? WHERE id = ?", (json.dumps(new_sids), row["id"]))


def add_project(
    title: str,
    style_prompt: str,
    story_text: str = "",
    aspect_ratio: str = "16:9",
    default_tail_cut: float = 0.0,
) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            """INSERT INTO projects (title, style_prompt, story_text, aspect_ratio, default_tail_cut)
               VALUES (?, ?, ?, ?, ?)""",
            (title.strip(), style_prompt.strip(), story_text.strip(), aspect_ratio, float(default_tail_cut)),
        )
        proj_id = cur.lastrowid
    (PROJ_DIR / f"proj_{proj_id}" / "clips").mkdir(parents=True, exist_ok=True)
    return proj_id


def _parse_int_list(raw) -> list[int]:
    if isinstance(raw, list):
        return [int(x) for x in raw if (isinstance(x, int) and not isinstance(x, bool)) or str(x).strip().isdigit()]
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return [int(x) for x in parsed if (isinstance(x, int) and not isinstance(x, bool)) or str(x).strip().isdigit()]
    except Exception:
        pass
    return []


def list_projects() -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM projects ORDER BY id DESC").fetchall()
    result = []
    for r in rows:
        d = dict(r)
        d["selected_char_ids"] = _parse_int_list(d.get("selected_char_ids"))
        result.append(d)
    return result


def get_project(proj_id: int) -> dict | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM projects WHERE id = ?", (proj_id,)).fetchone()
    if not row:
        return None
    d = dict(row)
    d["selected_char_ids"] = _parse_int_list(d.get("selected_char_ids"))
    return d


def update_project(proj_id: int, **kwargs):
    clean = {}
    for k, v in kwargs.items():
        if k not in _PROJECT_ALLOWED_COLS:
            continue
        if k == "selected_char_ids" and isinstance(v, list):
            clean[k] = json.dumps([int(x) for x in v])
        elif isinstance(v, bool) and k in {"audio_ducking", "denoise_enabled"}:
            clean[k] = 1 if v else 0
        elif isinstance(v, str):
            clean[k] = v.strip() if k in {"title", "style_prompt", "story_text"} else v
        else:
            clean[k] = v
    if not clean:
        return
    cols = ", ".join(f"{k} = ?" for k in clean)
    vals = list(clean.values()) + [proj_id]
    with get_conn() as conn:
        conn.execute(f"UPDATE projects SET {cols} WHERE id = ?", vals)


def update_project_story(proj_id: int, style_prompt: str, story_text: str):
    update_project(proj_id, style_prompt=style_prompt, story_text=story_text)


def delete_project(proj_id: int, remove_files: bool = True):
    """刪除專案及其分鏡、專案專屬資產（保留全域共用資產），並可選一併移除專案實體資料夾。"""
    pid = int(proj_id)
    with get_conn() as conn:
        conn.execute("DELETE FROM shots WHERE project_id = ?", (pid,))
        conn.execute("DELETE FROM characters WHERE project_id = ?", (pid,))
        conn.execute("DELETE FROM projects WHERE id = ?", (pid,))
    if remove_files:
        proj_dir = PROJ_DIR / f"proj_{pid}"
        if proj_dir.exists():
            shutil.rmtree(proj_dir, ignore_errors=True)


def count_project_clips(proj_id: int) -> int:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT COUNT(*) FROM shots WHERE project_id = ? AND TRIM(COALESCE(clip_path, '')) != ''",
            (proj_id,),
        ).fetchone()
    return int(row[0]) if row else 0


def project_has_clips(proj_id: int) -> bool:
    return count_project_clips(proj_id) > 0


def replace_project_shots(proj_id: int, shots: list[dict]):
    with get_conn() as conn:
        conn.execute("DELETE FROM shots WHERE project_id = ?", (proj_id,))
        for idx, s in enumerate(shots, start=1):
            conn.execute(
                """INSERT INTO shots
                   (project_id, order_index, character_ids, scene_setting,
                    action_prompt, action_prompt_zh, camera_movement, dialogue,
                    scene_id, duration_sec, source_ai, location_id, voice_path, voice_mode,
                    start_frame_prompt, speaker_id, dialogue_mode)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    proj_id,
                    idx,
                    json.dumps(s.get("character_ids", [])),
                    s.get("scene_setting", ""),
                    s.get("action_prompt", ""),
                    s.get("action_prompt_zh", ""),
                    s.get("camera_movement", ""),
                    s.get("dialogue", ""),
                    s.get("scene_id", f"S{idx:02d}"),
                    float(s.get("duration_sec", 5.0)),
                    s.get("source_ai", "Google Flow"),
                    s.get("location_id"),
                    s.get("voice_path", ""),
                    s.get("voice_mode", "replace"),
                    s.get("start_frame_prompt", ""),
                    s.get("speaker_id"),
                    s.get("dialogue_mode", "global") or "global",
                ),
            )


def _renumber_shots(conn: sqlite3.Connection, proj_id: int):
    remaining = conn.execute(
        "SELECT id FROM shots WHERE project_id = ? ORDER BY order_index ASC, id ASC",
        (proj_id,),
    ).fetchall()
    for new_idx, r in enumerate(remaining, start=1):
        conn.execute("UPDATE shots SET order_index = ? WHERE id = ?", (new_idx, r["id"]))


def replace_scene_shots(proj_id: int, scene_id: str, new_shots: list[dict]):
    """只替換指定 scene_id 的分鏡，保留其他場次的鏡頭與收片進度。"""
    target_scene = scene_id.strip()
    with get_conn() as conn:
        existing = conn.execute(
            "SELECT id, order_index, scene_id FROM shots WHERE project_id = ? ORDER BY order_index ASC, id ASC",
            (proj_id,),
        ).fetchall()
        matched_indices = [r["order_index"] for r in existing if (r["scene_id"] or "").strip() == target_scene]
        insert_pos = min(matched_indices) if matched_indices else (len(existing) + 1)

        if matched_indices:
            conn.execute(
                "DELETE FROM shots WHERE project_id = ? AND TRIM(COALESCE(scene_id, '')) = ?",
                (proj_id, target_scene),
            )
            conn.execute(
                "UPDATE shots SET order_index = order_index + ? WHERE project_id = ? AND order_index >= ?",
                (len(new_shots), proj_id, insert_pos),
            )

        for offset, s in enumerate(new_shots):
            conn.execute(
                """INSERT INTO shots
                   (project_id, order_index, character_ids, scene_setting,
                    action_prompt, action_prompt_zh, camera_movement, dialogue,
                    scene_id, duration_sec, source_ai, location_id, voice_path, voice_mode,
                    start_frame_prompt, speaker_id, dialogue_mode)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    proj_id,
                    insert_pos + offset,
                    json.dumps(s.get("character_ids", [])),
                    s.get("scene_setting", ""),
                    s.get("action_prompt", ""),
                    s.get("action_prompt_zh", ""),
                    s.get("camera_movement", ""),
                    s.get("dialogue", ""),
                    (s.get("scene_id") or target_scene),
                    float(s.get("duration_sec", 5.0)),
                    s.get("source_ai", "Google Flow"),
                    s.get("location_id"),
                    s.get("voice_path", ""),
                    s.get("voice_mode", "replace"),
                    s.get("start_frame_prompt", ""),
                    s.get("speaker_id"),
                    s.get("dialogue_mode", "global") or "global",
                ),
            )
        _renumber_shots(conn, proj_id)


def add_single_shot(proj_id: int, order_index: int | None = None, **kwargs) -> int:
    with get_conn() as conn:
        if order_index is None:
            row = conn.execute(
                "SELECT COALESCE(MAX(order_index), 0) FROM shots WHERE project_id = ?",
                (proj_id,),
            ).fetchone()
            target_idx = int(row[0]) + 1
        else:
            target_idx = max(1, int(order_index))
            conn.execute(
                "UPDATE shots SET order_index = order_index + 1 WHERE project_id = ? AND order_index >= ?",
                (proj_id, target_idx),
            )

        char_ids = kwargs.get("character_ids", [])
        if isinstance(char_ids, list):
            char_ids = json.dumps(char_ids)

        cur = conn.execute(
            """INSERT INTO shots
               (project_id, order_index, character_ids, scene_setting,
                action_prompt, action_prompt_zh, camera_movement, dialogue,
                source_ai, crop_zoom, keyframe_path, scene_id, duration_sec,
                location_id, voice_path, voice_mode, start_frame_prompt, speaker_id, dialogue_mode)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                proj_id,
                target_idx,
                char_ids,
                kwargs.get("scene_setting", ""),
                kwargs.get("action_prompt", "Character stands in frame, subtle natural breathing"),
                kwargs.get("action_prompt_zh", "角色站在畫面中，自然呼吸微動"),
                kwargs.get("camera_movement", "Medium shot, static camera, cinematic 24fps"),
                kwargs.get("dialogue", ""),
                kwargs.get("source_ai", "Google Flow"),
                float(kwargs.get("crop_zoom", 1.0)),
                kwargs.get("keyframe_path", ""),
                kwargs.get("scene_id", f"S{target_idx:02d}"),
                float(kwargs.get("duration_sec", 5.0)),
                kwargs.get("location_id"),
                kwargs.get("voice_path", ""),
                kwargs.get("voice_mode", "replace"),
                kwargs.get("start_frame_prompt", ""),
                kwargs.get("speaker_id"),
                kwargs.get("dialogue_mode", "global") or "global",
            ),
        )
        _renumber_shots(conn, proj_id)
        return cur.lastrowid


def delete_shot(shot_id: int):
    with get_conn() as conn:
        row = conn.execute("SELECT project_id FROM shots WHERE id = ?", (shot_id,)).fetchone()
        if not row:
            return
        proj_id = row["project_id"]
        conn.execute("DELETE FROM shots WHERE id = ?", (shot_id,))
        _renumber_shots(conn, proj_id)


def move_shot(shot_id: int, direction: int) -> bool:
    """將分鏡上移 (-1) 或下移 (+1)，與相鄰分鏡交換 order_index。"""
    if direction not in (-1, 1):
        return False
    with get_conn() as conn:
        cur = conn.execute("SELECT id, project_id, order_index FROM shots WHERE id = ?", (shot_id,)).fetchone()
        if not cur:
            return False
        proj_id = cur["project_id"]
        cur_idx = cur["order_index"]
        if direction == -1:
            adj = conn.execute(
                "SELECT id, order_index FROM shots WHERE project_id = ? AND order_index < ? ORDER BY order_index DESC LIMIT 1",
                (proj_id, cur_idx),
            ).fetchone()
        else:
            adj = conn.execute(
                "SELECT id, order_index FROM shots WHERE project_id = ? AND order_index > ? ORDER BY order_index ASC LIMIT 1",
                (proj_id, cur_idx),
            ).fetchone()
        if not adj:
            return False
        conn.execute("UPDATE shots SET order_index = ? WHERE id = ?", (adj["order_index"], cur["id"]))
        conn.execute("UPDATE shots SET order_index = ? WHERE id = ?", (cur_idx, adj["id"]))
        return True


def batch_assign_location_by_scene(proj_id: int, scene_id: str, location_id: int | None) -> int:
    """依場次編號批次設定固定場景 ID（若 scene_id == '__ALL__' 則套用至全專案），並同步清除重複的 character_ids。"""
    with get_conn() as conn:
        if location_id is not None:
            conn.execute(
                "UPDATE characters SET asset_type = 'location' WHERE id = ? AND (asset_type IS NULL OR asset_type = 'character')",
                (location_id,),
            )

        if scene_id == "__ALL__":
            cur = conn.execute(
                "UPDATE shots SET location_id = ? WHERE project_id = ?",
                (location_id, proj_id),
            )
            rows = conn.execute("SELECT id, character_ids FROM shots WHERE project_id = ?", (proj_id,)).fetchall()
        else:
            sc = scene_id.strip()
            cur = conn.execute(
                "UPDATE shots SET location_id = ? WHERE project_id = ? AND TRIM(COALESCE(scene_id, '')) = ?",
                (location_id, proj_id, sc),
            )
            rows = conn.execute(
                "SELECT id, character_ids FROM shots WHERE project_id = ? AND TRIM(COALESCE(scene_id, '')) = ?",
                (proj_id, sc),
            ).fetchall()

        if location_id is not None:
            for r in rows:
                cids = _parse_int_list(r["character_ids"])
                if location_id in cids:
                    new_cids = [x for x in cids if x != location_id]
                    conn.execute("UPDATE shots SET character_ids = ? WHERE id = ?", (json.dumps(new_cids), r["id"]))
        return cur.rowcount


def get_shot(shot_id: int) -> dict | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM shots WHERE id = ?", (shot_id,)).fetchone()
    if not row:
        return None
    d = dict(row)
    d["character_ids"] = _parse_int_list(d.get("character_ids"))
    return d


def get_previous_shot(proj_id: int, order_index: int) -> dict | None:
    """取得同專案中緊鄰上一顆分鏡（order_index 小於目前鏡號的最大值）。"""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM shots WHERE project_id = ? AND order_index < ? ORDER BY order_index DESC LIMIT 1",
            (int(proj_id), int(order_index)),
        ).fetchone()
    if not row:
        return None
    d = dict(row)
    d["character_ids"] = _parse_int_list(d.get("character_ids"))
    return d


def list_shots(proj_id: int) -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM shots WHERE project_id = ? ORDER BY order_index ASC",
            (proj_id,),
        ).fetchall()
    result = []
    for r in rows:
        d = dict(r)
        d["character_ids"] = _parse_int_list(d.get("character_ids"))
        result.append(d)
    return result


def update_shot(shot_id: int, **kwargs):
    clean = {}
    for k, v in kwargs.items():
        if k not in _SHOT_ALLOWED_COLS:
            continue
        if k == "character_ids" and isinstance(v, list):
            clean[k] = json.dumps(v)
        else:
            clean[k] = v
    if not clean:
        return
    cols = ", ".join(f"{k} = ?" for k in clean)
    vals = list(clean.values()) + [shot_id]
    with get_conn() as conn:
        conn.execute(f"UPDATE shots SET {cols} WHERE id = ?", vals)
