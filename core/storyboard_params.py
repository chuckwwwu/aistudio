"""Pure storyboard parameter and duration-hint calculation helpers (zero Streamlit)."""

from pathlib import Path
import re
from typing import Any

from core.protocols import AIEngineProtocol


def resolve_asset_selection(
    characters: list[dict[str, Any]],
    saved_sel: set[int] | list[int],
) -> dict[str, Any]:
    """依資產類型分離場景與角色/道具，並計算預設勾選清單。"""
    saved_set = set(saved_sel or [])
    loc_assets = [c for c in characters if (c.get("asset_type") or "character") == "location"]
    actor_assets = [c for c in characters if (c.get("asset_type") or "character") != "location"]

    loc_opts = [f"{c['id']}: {c['name']}" for c in loc_assets]
    actor_opts = [f"{c['id']}: {c['name']}" for c in actor_assets]

    default_loc_opts = (
        [f"{c['id']}: {c['name']}" for c in loc_assets if c["id"] in saved_set]
        if saved_set
        else loc_opts
    )
    default_actor_opts = (
        [f"{c['id']}: {c['name']}" for c in actor_assets if c["id"] in saved_set]
        if saved_set
        else actor_opts
    )

    return {
        "loc_assets": loc_assets,
        "actor_assets": actor_assets,
        "loc_opts": loc_opts,
        "actor_opts": actor_opts,
        "default_loc_opts": default_loc_opts,
        "default_actor_opts": default_actor_opts,
    }


def compute_recommended_shots_for_preset(
    ai_engine: AIEngineProtocol,
    story_text: str,
    preset_key: str | None,
) -> tuple[dict[str, Any], int]:
    """依選擇的單鏡時長 preset 與劇本內容，透過 AI 引擎計算建議分鏡數。"""
    preset_cfg = ai_engine.get_clip_duration_preset(preset_key)
    rec_shots = ai_engine.estimate_recommended_shots(
        story_text,
        target_clip_sec=int(preset_cfg["target_sec"]),
    )
    return preset_cfg, rec_shots


def compute_partial_scene_shot_default(target_sec: float) -> int:
    """依單鏡目標秒數計算局部重拆單一場次的預設分鏡數。"""
    return max(1, min(20, round(5 * 5.0 / max(5.0, float(target_sec)))))


def build_duration_hints(dur_sec: float) -> dict[str, Any]:
    """依單鏡秒數產生各生影平台（Omni / Veo / 即夢）秒數設定提示文字。"""
    dur_int = int(round(dur_sec))
    omni_hint = (
        f"Omni 1.2 Flash 可設 {max(3, dur_int)}s"
        if dur_int <= 15
        else "⚠️ 超過 Omni 1.2 Flash 上限 15s"
    )
    if dur_int <= 4:
        veo_hint = "Veo 3.1 可選 4s"
    elif dur_int <= 6:
        veo_hint = "Veo 3.1 可選 6s"
    elif dur_int <= 8:
        veo_hint = "Veo 3.1 可選 8s"
    else:
        veo_hint = "⚠️ 超過 Veo 3.1 上限 8s（照 8s 生會截斷後半段）"

    if dur_int <= 5:
        jimeng_hint = "即夢/可靈可選 5s"
    elif dur_int <= 10:
        jimeng_hint = "即夢/可靈可選 10s"
    elif dur_int <= 12:
        jimeng_hint = "即夢/可靈需選 12s 模式"
    else:
        jimeng_hint = "⚠️ 超過即夢常見 10~12s 上限"

    if dur_sec >= 7.0:
        caption = (
            f"⏱️ 本鏡建議時長：**{dur_int} 秒**（請在生影平台手動設定秒數｜"
            f"{omni_hint}｜{veo_hint}｜{jimeng_hint}）"
        )
    else:
        caption = (
            f"⏱️ 本鏡建議時長：**{dur_sec:.0f} 秒**（請在生影平台手動設定秒數｜"
            f"{omni_hint}｜{veo_hint}）"
        )

    return {
        "dur_int": dur_int,
        "omni_hint": omni_hint,
        "veo_hint": veo_hint,
        "jimeng_hint": jimeng_hint,
        "caption": caption,
    }


SHOT_DIALOGUE_MODES = ("global", "on_screen", "off_screen", "mute")


def resolve_shot_dialogue_mode(
    shot_dialogue_mode: str | None,
    global_dlg_mode: str,
    source_ai: str = "Google Flow",
) -> tuple[bool, bool]:
    """依單鏡覆蓋設定與專案全域對白模式，回傳 (include_dialogue, offscreen_dialogue)。"""
    mode = (shot_dialogue_mode or "global").strip()
    if mode == "on_screen":
        return True, False
    if mode == "off_screen":
        return True, True
    if mode == "mute":
        return False, False

    if (global_dlg_mode or "").startswith("智慧"):
        return (source_ai == "Google Flow"), False
    if global_dlg_mode == "全部鏡頭附帶":
        return True, False
    if global_dlg_mode == "全部改畫外音 (off-screen)":
        return True, True
    return False, False


def _is_asset_mentioned_in_text(asset: dict[str, Any], text_lower: str) -> bool:
    """檢查資產英文代稱或中文名稱是否出現在指定提示詞文字中。"""
    if not text_lower:
        return False
    alias = (asset.get("en_alias") or "").strip().lower()
    if alias:
        if alias in text_lower:
            return True
        words = alias.split()
        if len(words) >= 2 and " ".join(words[-2:]) in text_lower:
            return True
    name = (asset.get("name") or "").strip().lower()
    if name:
        if name in text_lower:
            return True
        base_name = re.split(r"[（(]", name, maxsplit=1)[0].strip()
        if base_name and base_name in text_lower:
            return True
    return False


def prioritize_keyframe_refs(
    shot: dict[str, Any],
    char_map: dict[int, dict[str, Any]],
    max_refs: int = 4,
    check_exists: bool = True,
    continuity_ref_path: str | None = None,
) -> dict[str, Any]:
    """依「固定場景 → 本鏡發話者 → 首幀提及主體 → 其餘角色」排序參考圖並防靜默截斷。"""
    candidate_ids: list[int] = []
    seen: set[int] = set()
    raw_ids = [shot.get("location_id"), shot.get("speaker_id"), *(shot.get("character_ids") or [])]
    for cid in raw_ids:
        if cid is None or cid not in char_map or cid in seen:
            continue
        asset = char_map[cid]
        imgs = asset.get("ref_images") or []
        if not imgs or not imgs[0]:
            continue
        if check_exists and not Path(imgs[0]).exists():
            continue
        candidate_ids.append(cid)
        seen.add(cid)

    loc_id = shot.get("location_id")
    speaker_id = shot.get("speaker_id")
    sf_lower = (shot.get("start_frame_prompt") or "").lower()

    ranked_pairs: list[tuple[tuple[int, int], dict[str, Any]]] = []
    for orig_idx, cid in enumerate(candidate_ids):
        asset = char_map[cid]
        if cid == loc_id or (asset.get("asset_type") or "character") == "location":
            tier = 0
        elif speaker_id is not None and cid == speaker_id:
            tier = 1
        elif _is_asset_mentioned_in_text(asset, sf_lower):
            tier = 2
        else:
            tier = 3
        ranked_pairs.append(((tier, orig_idx), asset))

    ranked_pairs.sort(key=lambda item: item[0])
    ranked_assets = [item[1] for item in ranked_pairs]

    valid_cont: str | None = None
    if continuity_ref_path:
        cont_str = str(continuity_ref_path).strip()
        if cont_str and (not check_exists or Path(cont_str).exists()):
            valid_cont = cont_str

    asset_limit = max(0, max_refs - (1 if valid_cont else 0))
    selected_assets = ranked_assets[:asset_limit]
    dropped_assets = ranked_assets[asset_limit:]
    ref_paths = ([valid_cont] if valid_cont else []) + [str(a["ref_images"][0]) for a in selected_assets]

    return {
        "selected_assets": selected_assets,
        "dropped_assets": dropped_assets,
        "continuity_ref_path": valid_cont,
        "ref_paths": ref_paths,
        "truncated": len(dropped_assets) > 0,
        "total_candidates": len(ranked_assets) + (1 if valid_cont else 0),
    }
