"""Pure subtitle setting & alignment parameter helpers (zero Streamlit)."""

import re
from typing import Any


_BEAT_TC_PREFIX_RE = re.compile(r"^\[\s*(\d+(?:\.\d+)?\s*[-~～]\s*\d+(?:\.\d+)?)\s*[s秒]\]\s*")
_BEAT_SP_PREFIX_RE = re.compile(r"^([^\s：:]{1,12})[：:]\s*(.+)$")
_TIMECODE_RANGE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*[-~～]\s*(\d+(?:\.\d+)?)")


def parse_dialogue_beats(dialogue: str) -> list[dict[str, str]]:
    """解析多句對白，支援可選開頭時間軸 [0-4s] 與發話者前綴『阿傑：』。"""
    raw = (dialogue or "").strip()
    if not raw:
        return []
    beats: list[dict[str, str]] = []
    for seg in re.split(r"[／/\n]+", raw):
        part = seg.strip()
        if not part:
            continue
        tc = ""
        m_tc = _BEAT_TC_PREFIX_RE.match(part)
        if m_tc:
            tc = re.sub(r"\s+", "", m_tc.group(1)).replace("~", "-").replace("～", "-")
            part = part[m_tc.end():].strip()
        sp = ""
        m_sp = _BEAT_SP_PREFIX_RE.match(part)
        if m_sp:
            sp = m_sp.group(1).strip()
            part = m_sp.group(2).strip()
        if part:
            beats.append({"timecode": tc, "speaker": sp, "text": part})
    return beats


def parse_timecode_range(tc: str) -> tuple[float, float] | None:
    """從時間碼字串解析 (start_sec, end_sec)，無效或起訖反轉時回傳 None。"""
    m = _TIMECODE_RANGE_RE.search(tc or "")
    if not m:
        return None
    start_sec = float(m.group(1))
    end_sec = float(m.group(2))
    if end_sec < start_sec:
        return None
    return start_sec, end_sec


def _refine_subtitle_window(
    win_start: float,
    win_end: float,
    max_end: float,
    whisper_segs: list[tuple[float, float]] | None,
    pad: float = 0.05,
    min_dur: float = 0.30,
    min_ov: float = 0.15,
) -> tuple[float, float]:
    """依時間窗與 Whisper 語音區間微調單條字幕起訖秒數。"""
    fb_start = min(win_end, win_start + pad)
    fb_end = max(fb_start + min_dur, min(max_end, win_end - pad))
    fb_end = min(max_end, fb_end)
    if whisper_segs:
        matched = []
        for ws, we in whisper_segs:
            ov = min(we, win_end) - max(ws, win_start)
            seg_len = max(we - ws, 0.01)
            if ov >= min_ov or (ov > 0.05 and (ov / seg_len) >= 0.4):
                matched.append((ws, we))
        if matched:
            cand_start = max(win_start, min(ws for ws, _ in matched))
            cand_end = min(win_end, max(we for _, we in matched))
            if cand_end - cand_start >= min_dur:
                return cand_start, cand_end
    return fb_start, fb_end


def resolve_shot_subtitle_entries(
    seg: dict[str, Any],
    whisper_segs: list[tuple[float, float]] | None = None,
) -> list[tuple[float, float, str]]:
    """將單鏡對白（含長鏡打包時間軸與 trim_start 偏移）拆成獨立 (start, end, text) 條目。"""
    beats = parse_dialogue_beats(seg.get("dialogue") or "")
    if not beats:
        return []

    s_start = float(seg["start"])
    s_end = float(seg["end"])
    trim_start = max(0.0, float(seg.get("trim_start") or 0.0))

    if len(beats) == 1 and not beats[0]["timecode"]:
        sub_start, sub_end = _refine_subtitle_window(
            s_start,
            s_end,
            s_end,
            whisper_segs,
            pad=0.1,
            min_dur=0.35,
            min_ov=0.20,
        )
        return [(sub_start, sub_end, beats[0]["text"])]

    total_chars = sum(max(len(b["text"]), 1) for b in beats)
    shot_dur = max(s_end - s_start, 0.3)
    cursor = s_start

    raw_windows: list[tuple[float, float, str]] = []
    for beat in beats:
        tc_rng = parse_timecode_range(beat["timecode"]) if beat["timecode"] else None
        if tc_rng is not None:
            b_start, b_end = tc_rng
            rel_start = b_start - trim_start
            rel_end = b_end - trim_start
            if rel_end <= 0.05:
                continue
            win_start = s_start + max(0.0, rel_start)
            win_end = min(s_end, s_start + rel_end)
            if win_start >= s_end - 0.05:
                continue
            if win_end - win_start < 0.2:
                win_end = min(s_end, win_start + 0.4)
            raw_windows.append((win_start, win_end, beat["text"]))
        else:
            weight = max(len(beat["text"]), 1) / max(total_chars, 1)
            win_start = cursor
            win_end = min(s_end, win_start + shot_dur * weight)
            cursor = win_end
            if win_end > win_start:
                raw_windows.append((win_start, win_end, beat["text"]))

    entries: list[tuple[float, float, str]] = []
    prev_end: float | None = None
    for win_start, win_end, text in raw_windows:
        sub_start, sub_end = _refine_subtitle_window(win_start, win_end, s_end, whisper_segs)
        if prev_end is not None and prev_end > sub_start:
            sub_start = prev_end
            sub_end = min(s_end, max(sub_end, sub_start + 0.25))
        if sub_end <= sub_start:
            continue
        entries.append((sub_start, sub_end, text))
        prev_end = sub_end
    return entries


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
