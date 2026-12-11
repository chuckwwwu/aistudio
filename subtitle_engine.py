import functools
import json
from pathlib import Path
import re

_PUNCT_CHARS = set("，。！？、；：,.!?;:」』）】》")


@functools.lru_cache(maxsize=2)
def _load_whisper_model(model_size: str):
    from faster_whisper import WhisperModel

    return WhisperModel(model_size, device="cpu", compute_type="int8")


def is_subtitle_engine_available() -> bool:
    try:
        import faster_whisper  # noqa: F401
        import opencc  # noqa: F401
        return True
    except ImportError:
        return False


def _fmt_srt_time(seconds: float) -> str:
    ms = max(0, int(round(seconds * 1000)))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _srt_to_ass_time(srt_t: str) -> str:
    h, m, rest = srt_t.strip().split(":")
    s, ms = re.split(r"[,.]", rest)
    cs = int(ms[:3].ljust(3, "0")) // 10
    return f"{int(h)}:{m}:{s}.{cs:02d}"


def _build_initial_prompt(character_names: list[str] | None, dialogue_hints: str | None) -> str:
    parts = ["以下是台灣繁體中文影片對白，請保留正確人名與自然標點。"]
    if character_names:
        uniq_names = list(dict.fromkeys(n.strip() for n in character_names if n.strip()))
        if uniq_names:
            parts.append(f"出場角色與專有名詞：{'、'.join(uniq_names)}。")
    if dialogue_hints and dialogue_hints.strip():
        remaining = max(0, 210 - sum(len(p) for p in parts))
        if remaining > 15:
            parts.append(f"台詞參考：{dialogue_hints.strip()[:remaining]}")
    return " ".join(parts)


def wrap_chinese_text(text: str, max_chars: int = 17) -> str:
    """為無空白的中文長句主動斷行，優先在標點符號後切分，避免 libass 擠出畫面。"""
    if not text:
        return ""

    out_lines: list[str] = []
    for raw_line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw_line.strip()
        if not line:
            continue
        while len(line) > max_chars:
            lo = max(4, max_chars - 5)
            hi = min(len(line) - 1, max_chars + 1)
            split_idx = -1
            for i in range(hi, lo - 1, -1):
                if line[i - 1] in _PUNCT_CHARS:
                    split_idx = i
                    break
            if split_idx == -1:
                split_idx = max_chars
                if 0 < len(line) - split_idx <= 3 and split_idx > 6:
                    split_idx = max(6, len(line) - 4)
            chunk = line[:split_idx].strip()
            if chunk:
                out_lines.append(chunk)
            line = line[split_idx:].strip()
        if line:
            out_lines.append(line)

    return "\n".join(out_lines)


def generate_script_aligned_srt(
    master_video_path: Path,
    timeline_path: Path,
    model_size: str = "small",
    language: str = "zh",
    character_names: list[str] | None = None,
    use_whisper_timing: bool = True,
) -> str:
    """
    模式一：以 shot_timeline.json 的分鏡時間為基準，可選用 Whisper 抓取每鏡實際開口時間，
    並直接填入劇本裡正確的繁體台詞（零錯字）。
    """
    if not timeline_path.exists():
        raise FileNotFoundError(f"找不到時間軸檔案：{timeline_path}")

    timeline = json.loads(timeline_path.read_text(encoding="utf-8"))
    shot_segs = [
        seg for seg in timeline.get("segments", [])
        if seg.get("kind") == "shot" and (seg.get("dialogue") or "").strip()
    ]
    if not shot_segs:
        return ""

    whisper_segs: list[tuple[float, float]] = []
    if use_whisper_timing and is_subtitle_engine_available() and master_video_path.exists():
        try:
            dialogue_hints = " ".join(seg["dialogue"].strip() for seg in shot_segs)
            hint = _build_initial_prompt(character_names, dialogue_hints)
            model = _load_whisper_model(model_size)
            segments, _ = model.transcribe(
                str(master_video_path),
                language=language,
                initial_prompt=hint,
                vad_filter=True,
                vad_parameters={"min_silence_duration_ms": 350},
            )
            whisper_segs = [(float(s.start), float(s.end)) for s in segments]
        except Exception:
            whisper_segs = []

    srt_blocks: list[str] = []
    for idx, seg in enumerate(shot_segs, start=1):
        s_start = float(seg["start"])
        s_end = float(seg["end"])
        fallback_start = s_start + 0.1
        fallback_end = max(fallback_start + 0.4, s_end - 0.1)

        sub_start, sub_end = fallback_start, fallback_end
        if whisper_segs:
            matched = []
            for ws, we in whisper_segs:
                ov = min(we, s_end) - max(ws, s_start)
                seg_len = max(we - ws, 0.01)
                if ov >= 0.20 or (ov > 0.05 and (ov / seg_len) >= 0.4):
                    matched.append((ws, we))
            if matched:
                cand_start = max(s_start, min(ws for ws, _ in matched))
                cand_end = min(s_end, max(we for _, we in matched))
                if cand_end - cand_start >= 0.35:
                    sub_start, sub_end = cand_start, cand_end

        text = seg["dialogue"].strip()
        srt_blocks.append(f"{idx}\n{_fmt_srt_time(sub_start)} --> {_fmt_srt_time(sub_end)}\n{text}\n")

    return "\n".join(srt_blocks)


def transcribe_video_to_srt(
    video_path: Path,
    model_size: str = "small",
    language: str = "zh",
    character_names: list[str] | None = None,
    dialogue_hints: str | None = None,
) -> str:
    """模式二：使用 Faster-Whisper (CPU int8) 辨識純人聲母帶，優先保護角色名並轉為台灣繁體"""
    from opencc import OpenCC

    cc = OpenCC("s2twp")
    model = _load_whisper_model(model_size)
    hint = _build_initial_prompt(character_names, dialogue_hints)

    segments, _ = model.transcribe(
        str(video_path),
        language=language,
        initial_prompt=hint,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 400},
    )

    srt_blocks = []
    for idx, seg in enumerate(segments, start=1):
        text = cc.convert(seg.text.strip())
        if not text:
            continue
        start_str = _fmt_srt_time(seg.start)
        end_str = _fmt_srt_time(seg.end)
        srt_blocks.append(f"{idx}\n{start_str} --> {end_str}\n{text}\n")

    return "\n".join(srt_blocks)


def srt_text_to_ass_file(
    srt_text: str,
    ass_path: Path,
    aspect_ratio: str = "16:9",
    font_size: int | None = None,
    margin_v: int | None = None,
    fade_ms: int = 120,
    max_chars_per_line: int | None = None,
):
    """將校對好的 SRT 文字轉成自動斷行＋柔順淡入淡出的微軟正黑體 .ass 字幕檔"""
    if aspect_ratio == "9:16":
        play_x, play_y = 1080, 1920
        eff_font_size = font_size if font_size is not None else 52
        eff_margin_v = margin_v if margin_v is not None else 220
        eff_max_chars = max_chars_per_line if max_chars_per_line is not None else 13
    else:
        play_x, play_y = 1920, 1080
        eff_font_size = font_size if font_size is not None else 56
        eff_margin_v = margin_v if margin_v is not None else 65
        eff_max_chars = max_chars_per_line if max_chars_per_line is not None else 17

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {play_x}
PlayResY: {play_y}
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Microsoft JhengHei,{eff_font_size},&H00FFFFFF,&H000000FF,&H00000000,&H80000000,-1,0,0,0,100,100,1,0,1,4,2,2,50,50,{eff_margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    normalized_srt = srt_text.replace("\r\n", "\n").replace("\r", "\n").strip()
    pattern = re.compile(
        r"\d+\s*\n(\d{2}:\d{2}:\d{2}[,.]\d{3})\s*-->\s*(\d{2}:\d{2}:\d{2}[,.]\d{3})\s*\n(.*?)(?=\n\s*\n|\Z)",
        re.DOTALL,
    )
    fade_tag = f"{{\\fad({int(fade_ms)},{int(fade_ms)})}}" if fade_ms > 0 else ""

    events = []
    for m in pattern.finditer(normalized_srt):
        start = _srt_to_ass_time(m.group(1))
        end = _srt_to_ass_time(m.group(2))
        wrapped = wrap_chinese_text(m.group(3).strip(), max_chars=eff_max_chars)
        safe_wrapped = wrapped.replace("\\", "＼").replace("{", "｛").replace("}", "｝")
        text = safe_wrapped.replace("\n", "\\N")
        if text:
            events.append(f"Dialogue: 0,{start},{end},Default,,0,0,0,,{fade_tag}{text}")

    ass_path.write_text(header + "\n".join(events) + "\n", encoding="utf-8")
