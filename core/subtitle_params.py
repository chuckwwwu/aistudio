"""Pure subtitle setting & alignment parameter helpers (zero Streamlit)."""

from typing import Any


def default_subtitle_layout(aspect_ratio: str) -> tuple[int, int]:
    """依畫面比例回傳預設字幕 (font_size, margin_v)。"""
    if aspect_ratio == "9:16":
        return 52, 220
    return 56, 65


def collect_used_character_names(
    shots: list[dict[str, Any]],
    char_map: dict[int, dict[str, Any]],
) -> list[str]:
    """依分鏡出現順序蒐集角色名稱清單，供字幕聽寫／對齊保護詞彙使用。"""
    return [
        char_map[cid]["name"]
        for s in shots
        for cid in s.get("character_ids", [])
        if cid in char_map
    ]


def build_dialogue_hints(shots: list[dict[str, Any]]) -> str:
    """串接所有分鏡的非空台詞，作為 Whisper 聽寫初始提示。"""
    return " ".join(s["dialogue"].strip() for s in shots if s.get("dialogue"))


def should_burn_subtitles(edited_srt: str) -> bool:
    """判斷校對區 SRT 內容是否非空，決定預設是否勾選燒錄字幕。"""
    return bool((edited_srt or "").strip())
