from functools import lru_cache
import mimetypes
from pathlib import Path
import re

from core.storyboard_params import prioritize_keyframe_refs
from core.subtitle_params import parse_dialogue_beats, parse_timecode_range

AI_PLATFORMS = [
    "Google Flow",
    "Runway",
    "Sora",
    "即夢 / Dreamina",
    "可靈 Kling",
    "海螺 Hailuo",
    "其他",
]

ZH_DEFAULT_PLATFORMS = {"即夢 / Dreamina", "可靈 Kling", "海螺 Hailuo"}

IMAGE_GEN_MODELS = [
    "gemini-3.1-flash-image",
    "gemini-3-pro-image",
    "gemini-2.5-flash-image",
    "gemini-nano-banana-2.1",
]

PROMPT_MODES = {
    "keyframe_image": "首幀生圖（文生圖 / 多圖合成）",
    "i2v_motion": "首幀圖生影（Frames to Video 極簡動態）",
    "ingredients_video": "多元件參考生影（Google Flow Ingredients）",
    "text_only": "純文字生影（無參考圖）",
}

CLIP_DURATION_PRESETS = {
    "short_4_5s": {
        "label": "標準短鏡 (4~5s・單鏡單句，最高可控性)",
        "target_sec": 5,
        "min_sec": 3,
        "max_sec": 6,
        "pack_mode": False,
        "hint": "傳統一鏡一動作/一句話拆法，適合複雜動作或需要逐句精細對齊配音的段落。",
    },
    "veo_8s": {
        "label": "Veo 3.1 滿載 (6~8s・單鏡打包 2 節拍)",
        "target_sec": 8,
        "min_sec": 6,
        "max_sec": 8,
        "pack_mode": True,
        "hint": "將同場連續動作或短對話打包進 6~8 秒，完美對齊 Veo 3.1 - Lite 的 6s/8s 檔位。",
    },
    "long_10_12s": {
        "label": "即夢 / 可靈長鏡 (10~12s・時間軸多鏡打包)",
        "target_sec": 10,
        "min_sec": 8,
        "max_sec": 12,
        "pack_mode": True,
        "hint": "以時間軸分段打包 2~3 個連續鏡頭，適合即夢 / Dreamina 與可靈 10~12 秒長片模式。",
    },
    "omni_15s": {
        "label": "Omni 1.2 Flash 滿載 (12~15s・最省點數多鏡打包)",
        "target_sec": 15,
        "min_sec": 10,
        "max_sec": 15,
        "pack_mode": True,
        "hint": "將同場 3~4 個節拍打包進 12~15 秒時間軸腳本，大幅減少首幀生圖次數與跨鏡重抽損耗。",
    },
}

_TIMECODE_RE = re.compile(r"\[\s*\d+(?:\.\d+)?\s*[-~～]\s*\d+(?:\.\d+)?\s*[s秒]")
_TIMECODE_EXTRACT_RE = re.compile(r"\[\s*(\d+(?:\.\d+)?\s*[-~～]\s*\d+(?:\.\d+)?)\s*[s秒]")


def get_clip_duration_preset(preset_key: str | None) -> dict:
    if preset_key in CLIP_DURATION_PRESETS:
        return CLIP_DURATION_PRESETS[preset_key]
    return CLIP_DURATION_PRESETS["short_4_5s"]

_TEXT_PROP_KEYWORDS = (
    "reading ",
    "showing ",
    "text ",
    "written ",
    "note ",
    "sticky note",
    "a4 paper",
    "phone screen",
    "smartphone screen",
    "字樣",
    "寫著",
    "顯示",
    "貼著",
    "便利貼",
    "螢幕跳出",
)
_PROP_ANTHROPOMORPHIC_RE = re.compile(
    r"\b(?:eyes|eyebrows?|eyelids?|mouth|lips|smile[sd]?|smiling|frown(?:s|ed|ing)?|glaring|squinting|smirk(?:s|ed|ing)?|grin(?:s|ned|ning)?|scowl(?:s|ed|ing)?|wink(?:s|ed|ing)?|pout(?:s|ed|ing)?)\b|瞇眼|瞪眼|眨眼|微笑|冷笑|皺眉|嘴角|嘟嘴",
    re.IGNORECASE,
)
_START_FRAME_TEXT_PROP_RE = re.compile(
    r"\b(?:paper|note|sticky\s+note|screen|sign|text|board|phone|smartphone|monitor|display|card|letter|label|poster|banner|receipt|clipboard)\b|紙條|便利貼|螢幕|字樣|看板|告示",
    re.IGNORECASE,
)
_CAMERA_QUALITY_TAIL_RE = re.compile(
    r"\b(?:depth of field|dof|bokeh|\d+fps|cinematic|4k|8k|film grain|anamorphic|sharp focus|crisp focus|natural lighting|lighting|color grading|hdr|\d+mm|lens)\b",
    re.IGNORECASE,
)


def _extract_camera_quality_tail(cam_en: str) -> str:
    """從 camera_movement 保留畫質／景深結尾詞，濾除重複的景別與運鏡詞。"""
    if not cam_en:
        return ""
    kept = [part.strip() for part in cam_en.split(",") if part.strip() and _CAMERA_QUALITY_TAIL_RE.search(part)]
    return ", ".join(kept)


def _format_actor_roster_line(c: dict) -> str:
    """格式化角色與道具名冊單行，補上精簡外型與道具擬人禁忌。"""
    atype = c.get("asset_type", "character")
    parts = [
        f"ID: {c['id']}",
        f"類型: {atype}",
        f"名稱: {c['name']}",
        f"英文代稱: {_resolve_en_alias(c)}",
    ]
    short_desc = _resolve_short_anchor(c)
    if short_desc:
        parts.append(f"特徵: {short_desc}")
    if atype == "prop":
        parts.append("禁忌: 非生物道具嚴禁眼神/嘴部/臉部表情/肢體擬人，僅能用 LED 燈色閃爍、震動、蒸汽、門縫開合與音效表現情緒")
    return "- " + " | ".join(parts)


@lru_cache(maxsize=1)
def _get_storyboard_response_model():
    from pydantic import BaseModel, Field

    class ShotItem(BaseModel):
        scene_id: str = Field(
            default="S01",
            description="場景編號，同一個連續場景共用相同編號（例如：S01、S02）",
        )
        location_id: int | None = Field(
            default=None,
            description="本鏡頭所在的固定場景資產 ID（必須從【固定場景名冊】挑選，同場次共用同一場景 ID；無則填 null）",
        )
        duration_sec: float = Field(
            default=5.0,
            description="預估本鏡頭秒數（需落在指定的目標時長區間內，填寫整數或 0.5 倍數）",
        )
        character_ids: list[int] = Field(
            description="本鏡頭畫面中有出現的角色或道具 ID 列表（只能填寫【角色與道具名冊】的 ID，不要放入場景 ID，無則填 []）"
        )
        speaker_id: int | None = Field(
            default=None,
            description="本鏡實際發話的角色或家電資產 ID（必須從【角色與道具名冊】挑選；若無台詞則填 null）",
        )
        scene_setting: str = Field(
            description="純英文場景環境、空間方位、天氣與光線描述（嚴禁出現中文字，需符合固定場景的空間配置）"
        )
        start_frame_prompt: str = Field(
            default="",
            description="純英文第 0 秒首幀靜止起始畫面（動作尚未發生前的站位、畫面左右方位、身體/視線朝向與構圖，嚴禁畫出動作結束後的結果，供生圖用）",
        )
        action_prompt: str = Field(
            description="純英文開拍後的物理動作、承接首幀站位與方向的單一順暢移動路徑，以及具體微表情變化。嚴禁使用中文名稱、空泛情緒副詞或重複描述外貌服裝，請一律使用英文代稱（en_alias）"
        )
        action_prompt_zh: str = Field(
            description="繁體中文角色動作、移動方向與具體微表情動態描述（畫面方位須與 action_prompt 一致，供即夢/可靈/海螺等中文平台使用，同樣嚴禁重複描述角色外貌或服裝）"
        )
        camera_movement: str = Field(
            description="英文運鏡與構圖指令（例如：Medium close-up, slow dolly-in, shallow depth of field, cinematic 24fps）"
        )
        dialogue: str = Field(
            description="本鏡繁體中文口語台詞（無台詞留空字串）。標準短鏡模式：只寫純台詞，不加角色前綴；長鏡打包模式：每句寫成 `[起-迄s] 角色名：台詞`，用 `／` 分隔，角色名必須是名冊裡的名稱"
        )

    class StoryboardResponse(BaseModel):
        shots: list[ShotItem] = Field(
            description="依照故事順序拆解出的連續分鏡清單，每顆鏡頭長度依指定的目標時長與打包模式編排"
        )

    return StoryboardResponse


@lru_cache(maxsize=1)
def _get_asset_metadata_response_model():
    from pydantic import BaseModel, Field

    class AssetMetadataResponse(BaseModel):
        en_alias: str = Field(
            description="簡短自然的英文代稱（3~8個英文單字，如 'tired male office worker' 或 'matte black robotic vacuum'，嚴禁包含 Pixar/3D style 等畫風詞或鏡頭景別詞）"
        )
        short_anchor: str = Field(
            description="精簡英文外貌或場景核心鎖定詞（15~30個英文單字，只保留最關鍵辨識特徵與配色/空間配置，嚴禁包含畫風詞或 medium shot / low angle 等鏡頭機位詞，供附圖時點名使用）"
        )
        visual_anchor: str = Field(
            description="完整英文外貌/材質/空間鎖定詞（純英文單段，適合無參考圖時使用）"
        )
        visual_anchor_zh: str = Field(
            description="完整繁體中文外貌/材質/空間鎖定詞（純繁體中文單段，供即夢/可靈/海螺使用）"
        )
        voice_profile: str = Field(
            default="",
            description="角色或發聲家電的英文聲音與語氣描述（如 'hoarse, exhausted gravelly voice' 或 'cheerful synthetic female voice'；固定場景請留空字串）",
        )

    return AssetMetadataResponse


STORYBOARD_SYSTEM_PROMPT = """
你是一位精通 AI 影片生成（Google Flow / Veo / Runway / Sora / 即夢 / 可靈 / 海螺）的專業電影分鏡導演。
你的任務是將使用者的故事拆解成一連串可直接拍成影片、且畫面高度連貫的分鏡（Shots）。

【最高鐵則 - 絕對不可違反】
1. 場景與角色分離鎖定：
   - `location_id` 必須從使用者提供的「固定場景名冊」中挑選，同一個連續場次（相同 `scene_id`）應共用同一個 `location_id`。
   - `character_ids` 只能從「角色與道具名冊」中挑選，絕對不可捏造未登記的 ID，也不要把場景 ID 放進 `character_ids`。
2. 起點與動態分離（極重要・防瞬移與圖生影打架）：
   - `start_frame_prompt` 只寫動作發生「前」第 0 秒的起始姿勢、畫面方位（左/中/右、前景/背景）、身體與視線朝向，**嚴禁提前畫出動作結束後的結果**（例如下一鏡要跌倒，首幀必須是正要往後坐的站姿，不可直接畫已經坐在地上）。
   - `action_prompt` 寫開拍後的物理動態變化過程，移動起點與方向必須嚴格承接 `start_frame_prompt` 的站位與朝向（圖生影模式僅送出動態指令，方位不一致會導致動作與首幀打架）。
3. 純台詞輸出規範：
   - `dialogue` 只寫口語台詞，不加 `阿傑：` 這類劇本標記；**長鏡打包模式例外，依下方第 10 條逐句標註時間軸與角色名**。發話者另外填寫 `speaker_id`。
4. 鄰鏡景別錯開（防跳接 Jump Cut）：
   - 相鄰兩鏡除非延續上一鏡尾幀，否則應主動錯開景別與機位（例如：全景 → 特寫 → 反打中景 → 俯拍），避免連續兩鏡都是相同全景導致接起來像瞬移。
5. 純英文動作與空間方位：
   - `scene_setting`、`start_frame_prompt`、`action_prompt`、`camera_movement` 必須是 **100% 純英文**，絕對不可夾雜中文角色名，並遵守固定場景的空間配置。
6. 嚴禁覆寫外貌：
   - 不要長篇重複髮型服裝與整間屋子的家具清單，請一律使用英文代稱（`en_alias`）與簡潔繁體中文 `action_prompt_zh`。
7. 動線方向、微表情具象化與動作節制：
   - **明確動線與軸線/視線一致**：當劇本有移動或轉向時，寫明「起點 → 畫面方向/路徑（如由左向右、朝右側門口）→ 停點」；同一連續場次（相同 `scene_id`）內維持角色與主要物件的相對左右方位連貫，切單人特寫或正反打時維持視線朝向連戲（如左方角色看向畫面右方、右方角色看向畫面左方），避免跨鏡左右翻轉或眼神看錯邊（越軸）。
   - **情緒轉具體微表情**：避免只寫抽象情緒副詞（如 `in disbelief`、`in confusion`、`bewildered`、`無奈`、`錯愕`），改以 **1 個具體可拍的臉部或肢體微動作** 呈現（如皺眉瞇眼、眼神下移、嘴角微張、垂肩嘆氣、僵住停步）。
   - **精簡節制（相容長鏡打包）**：每段維持單一順暢路徑，避免塞入多重複合移動；靜態對話或反應鏡只寫眼神、微表情與小幅手勢，**不可硬加多餘走位**；長鏡打包模式下每個時間段限精簡的「1 個主動作＋1 個關鍵微表情」，避免 2~4 秒節拍過載。
   - **中文對白語速上限**：中文口語正常語速為每秒 3.5~4.5 字（含換氣停頓），撰寫 `dialogue` 時每段對白字數嚴格控制在 **每秒約 4 字以內**（例如 4 秒不超過 16 字），避免語速過快或截斷尾音。

【道具擬人禁忌與文字一致性】
- **非生物道具嚴禁擬人五官**：凡 `asset_type == 'prop'` 的家電／物件，**嚴禁出現眼睛（eyes）、眉毛、嘴巴（mouth）、微笑／皺眉／瞪眼（smile / frown / glaring / squinting）或擬人肢體動作**。道具的情緒與反應僅能透過 **LED 燈色／閃爍頻率、機身震動、蒸汽、門縫開合、指示燈與音效** 表現。
- **文字道具前後一致**：凡畫面中出現螢幕訊息、紙條、便利貼、看板等文字道具，必須寫明實際顯示字樣（或明確標註留白供後製）；且只要 `action_prompt` 提到文字道具，`start_frame_prompt` 就必須同步出現該道具（不可開拍後憑空長出來）。
"""


def estimate_recommended_shots(story_text: str, target_clip_sec: int = 5) -> int:
    """依劇本對話列數、字數與單鏡目標秒數估算建議拆解分鏡數（短鏡限制 6~50、長鏡打包限制 3~50）。"""
    scale = 5.0 / max(5.0, float(target_clip_sec))
    is_short = target_clip_sec <= 5
    min_shots = 6 if is_short else 3
    text = (story_text or "").strip()
    if not text:
        return 8 if is_short else max(3, round(8 * scale))
    lines = [
        ln.strip()
        for ln in text.splitlines()
        if ln.strip() and not ln.strip().startswith(("#", "---", "|"))
    ]
    dlg_lines = sum(1 for ln in lines if "：" in ln or ":" in ln)
    base_est = max(dlg_lines, len(lines) // 2, len(text) // 90)
    return max(min_shots, min(50, round(base_est * scale)))


def default_prompt_lang(source_ai: str) -> str:
    return "zh" if source_ai in ZH_DEFAULT_PLATFORMS else "en"


_STYLE_BOILERPLATE_RE = re.compile(
    r"(?:,\s*|\s+\bin\s+)(?:stylized\s+)?(?:pixar(?:[- ]inspired)?|disney|ghibli|anime|cartoon|2d|3d|cgi|photorealistic|cinematic\s+animation)(?:[\s\-]+(?:inspired|stylized|2d|3d|cgi|animation|animated|render|cartoon))*[\s\-]*\bstyle\b",
    re.IGNORECASE,
)
_STYLE_PREFIX_RE = re.compile(
    r"^(?:stylized\s+)?(?:pixar(?:[- ]inspired)?|anime|2d|3d|cgi)(?:[\s\-]+(?:inspired|2d|3d|cgi|animation))*[\s\-]+\bstyle\b(?:\s+(?:2d|3d|cgi))?\s+",
    re.IGNORECASE,
)
_SHOT_PREFIX_RE = re.compile(
    r"^(?:(?:dramatic|cinematic|wide|tight|static|dynamic)\s+)*(?:(?:eye[- ]level|low[- ]angle|low\s+angle|high[- ]angle|high\s+angle|floor[- ]level|overhead|top[- ]down)\s+)*(?:(?:extreme|medium|wide|full|long|tight|establishing)\s+)*(?:close[- ]up|shot)\s+(?:of|facing(?:\s+straight\s+into)?|angled\s+toward|looking(?:\s+[^\s,]+)*\s+toward)\s+(?:a\s+|an\s+|the\s+)?",
    re.IGNORECASE,
)
_TRAILING_CLAUSE_RE = re.compile(
    r"\s+\b(?:with|featuring|fitted|holding|wearing|encircled|tucked)\b.*$",
    re.IGNORECASE,
)
_DANGLING_TAIL_WORDS = {
    "the", "a", "an", "with", "in", "on", "at", "of", "for", "to",
    "and", "or", "by", "right", "outside", "inside", "near",
}


def _strip_style_boilerplate(text: str) -> str:
    cleaned = (text or "").strip()
    cleaned = _STYLE_BOILERPLATE_RE.sub("", cleaned)
    cleaned = _STYLE_PREFIX_RE.sub("", cleaned)
    cleaned = _SHOT_PREFIX_RE.sub("", cleaned)
    cleaned = _STYLE_PREFIX_RE.sub("", cleaned)
    cleaned = re.sub(r"\s+,", ",", cleaned)
    cleaned = re.sub(r"\s*,\s*,+", ", ", cleaned)
    cleaned = re.sub(r"\s+\.", ".", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned)
    return cleaned.strip(" ,;.")


def _resolve_en_alias(asset: dict) -> str:
    alias = (asset.get("en_alias") or "").strip()
    if alias:
        cleaned_alias = _strip_style_boilerplate(alias)
        if cleaned_alias:
            return cleaned_alias
    anchor = _strip_style_boilerplate((asset.get("visual_anchor") or "").strip())
    if anchor:
        first = re.split(r"[,;.]", anchor, maxsplit=1)[0].strip()
        first = _TRAILING_CLAUSE_RE.sub("", first).strip()
        words = first.split()
        if len(words) > 8:
            words = words[:8]
        while words and words[-1].lower().strip(",;.") in _DANGLING_TAIL_WORDS:
            words.pop()
        candidate = " ".join(words).strip(" ,;.")
        if candidate and re.search(r"[A-Za-z]", candidate):
            return candidate
    name = (asset.get("name") or "").strip()
    return name or "the subject"


def _resolve_short_anchor(asset: dict) -> str:
    short = (asset.get("short_anchor") or "").strip()
    if short:
        cleaned_short = _strip_style_boilerplate(short)
        if cleaned_short:
            return cleaned_short
    anchor = _strip_style_boilerplate((asset.get("visual_anchor") or "").strip())
    if len(anchor) <= 160:
        return anchor
    cut = anchor[:160]
    last_comma = cut.rfind(",")
    if last_comma >= 60:
        return cut[:last_comma].strip(" ,;")
    last_space = cut.rfind(" ")
    if last_space >= 60:
        return cut[:last_space].strip(" ,;")
    return cut.strip(" ,;")


def _distinct_short_cue(asset: dict, alias: str) -> str:
    cue = _resolve_short_anchor(asset)
    if not cue:
        return ""
    if alias and cue.lower().startswith(alias.lower()):
        cue = cue[len(alias):].lstrip(" ,;:-")
    return cue.strip(" ,;")


def _clean_en_names(text: str, char_map: dict[int, dict]) -> str:
    if not text:
        return ""
    out = text
    # Sort longer names first so full names with parenthetical notes are replaced before base names
    assets = sorted(char_map.values(), key=lambda c: len(c.get("name") or ""), reverse=True)
    for asset in assets:
        full_name = (asset.get("name") or "").strip()
        if not full_name:
            continue
        alias = _resolve_en_alias(asset)
        raw_alias = (asset.get("en_alias") or "").strip()
        if raw_alias and raw_alias.lower() != alias.lower():
            out = re.sub(rf"\b{re.escape(raw_alias)}\b", alias, out, flags=re.IGNORECASE)
        candidates = [full_name]
        base_name = re.split(r"[（(]", full_name, maxsplit=1)[0].strip()
        if base_name and base_name != full_name:
            candidates.append(base_name)
        for cand in candidates:
            if cand and re.search(r"[\u4e00-\u9fff]", cand):
                out = out.replace(cand, alias)
    out = re.sub(r"\b(the|a|an|in)\s+\1\b", r"\1", out, flags=re.IGNORECASE)
    out = re.sub(r"\s{2,}", " ", out).strip()
    return out


def get_recommended_refs(shot: dict, char_map: dict[int, dict]) -> list[dict]:
    """回傳本鏡建議上傳的參考圖資產列表（固定場景優先，其次為出場角色與道具，自動去重）。"""
    refs: list[dict] = []
    seen: set[int] = set()
    loc_id = shot.get("location_id")
    if loc_id is not None and loc_id in char_map:
        refs.append(char_map[loc_id])
        seen.add(loc_id)
    for cid in shot.get("character_ids", []):
        if cid in char_map and cid not in seen:
            refs.append(char_map[cid])
            seen.add(cid)
    return refs


def _count_spoken_chars(text: str) -> int:
    """估算中文口語台詞字數（中文字數＋英數詞數，排除標點與空白）。"""
    cjk = len(re.findall(r"[\u4e00-\u9fff]", text or ""))
    latin = len(re.findall(r"[A-Za-z0-9]+", text or ""))
    return cjk + latin


def _format_voice_clause(asset: dict | None) -> str:
    """將資產的英文 voice_profile 轉成可接在 'says in Mandarin' 後的語句片段。"""
    if not asset:
        return ""
    vp = (asset.get("voice_profile") or "").strip().rstrip(".,;")
    if not vp:
        return ""
    low = vp.lower()
    if low.startswith("with "):
        return f" {vp}"
    if low.startswith(("a ", "an ")):
        return f" with {vp}"
    return f" with a {vp}"


def detect_shot_warnings(shot: dict, char_map: dict[int, dict], include_dialogue: bool) -> list[str]:
    """偵測容易讓影片模型跑偏的風險（文字道具、遠景/無臉開口台詞、缺場景綁定）。"""
    warnings: list[str] = []
    act_en = (shot.get("action_prompt") or "").lower()
    act_zh = (shot.get("action_prompt_zh") or "").lower()
    combined = f"{act_en} {act_zh}"

    has_quoted_zh = bool(re.search(r"['\"「『][^'\"」』]*[\u4e00-\u9fff]+[^'\"」』]*['\"」』]", combined))
    has_text_kw = any(kw in combined for kw in _TEXT_PROP_KEYWORDS)
    if has_quoted_zh or has_text_kw:
        warnings.append("⚠️ 偵測到文字道具/螢幕字樣：建議先「生成或上傳首幀圖」鎖定文字，再用「圖生影」模式，避免動態生影出現亂碼。")
        sf_prompt = (shot.get("start_frame_prompt") or "").strip()
        if sf_prompt and not _START_FRAME_TEXT_PROP_RE.search(sf_prompt):
            warnings.append("⚠️ 動作描述提到文字道具，但首幀提示詞（start_frame_prompt）未出現該道具，建議同步補上以免開拍後憑空出現。")

    actors = [char_map[cid] for cid in shot.get("character_ids", []) if cid in char_map]
    has_prop = any((a.get("asset_type") or "character") == "prop" for a in actors)
    if has_prop:
        prop_check_text = f"{act_en} {act_zh} {(shot.get('start_frame_prompt') or '').lower()}"
        hits = list(dict.fromkeys(m.group(0) for m in _PROP_ANTHROPOMORPHIC_RE.finditer(prop_check_text)))
        if hits:
            hit_str = " / ".join(hits[:4])
            warnings.append(
                f"⚠️ 偵測到道具鏡含擬人五官／表情詞（{hit_str}）：非生物道具嚴禁眼神、嘴部或表情，建議改用 LED 燈色／閃爍、震動、蒸汽、門縫開合與音效表現。"
            )

    dlg = (shot.get("dialogue") or "").strip()
    is_timecoded_long = (float(shot.get("duration_sec") or 5.0) >= 7.0) and bool(_TIMECODE_RE.search(combined))
    if dlg:
        speaker_prefixes = re.findall(r"(?:^|[／/\n])\s*([^\s：:／/]{1,12})[：:]", dlg)
        if "／" in dlg or len(speaker_prefixes) >= 2:
            if is_timecoded_long:
                warnings.append("ℹ️ 本鏡為時間軸打包長鏡（含多段對白）：建議使用支援多鏡頭/時間軸的模型（如 Omni 1.2 Flash、Veo 3.1、即夢）生成，或改用後製配音以避免錯嘴。")
            else:
                warnings.append("⚠️ 本鏡包含多人來回對白或「／」分隔，容易造成人物錯嘴或動作跳接，建議拆成兩鏡（一鏡一人發話）。")

        beats = parse_dialogue_beats(dlg)
        overloaded: list[str] = []
        has_timed_beat = False
        for b in beats:
            tc_rng = parse_timecode_range(b["timecode"]) if b["timecode"] else None
            if tc_rng is not None:
                has_timed_beat = True
                b_dur = tc_rng[1] - tc_rng[0]
                cnt = _count_spoken_chars(b["text"])
                if b_dur > 0 and cnt >= 6 and (cnt / b_dur) > 4.5:
                    overloaded.append(f"[{b['timecode']}s] {cnt}字/{b_dur:.1f}s≈{cnt / b_dur:.1f}字/秒")
        if not has_timed_beat and beats:
            shot_dur = max(float(shot.get("duration_sec") or 5.0), 0.5)
            total_cnt = sum(_count_spoken_chars(b["text"]) for b in beats)
            if total_cnt >= 6 and (total_cnt / shot_dur) > 4.5:
                overloaded.append(f"全鏡 {total_cnt}字/{shot_dur:.1f}s≈{total_cnt / shot_dur:.1f}字/秒")
        if overloaded:
            warnings.append(
                f"⚠️ 語速超載警示（{'；'.join(overloaded)}，正常建議 3.5–4.5 字/秒）：台詞過密容易唸太快或截斷尾音，建議精簡台詞或延長秒數。"
            )

    if include_dialogue and dlg:
        cam = (shot.get("camera_movement") or "").lower()
        if "wide" in cam or "establishing" in cam:
            warnings.append("⚠️ 遠景/廣角鏡附帶台詞：影片模型常會為了拍對嘴而自動切近景，建議改用「畫外音 (off-screen)」或隱藏台詞。")
        actors = [char_map[cid] for cid in shot.get("character_ids", []) if cid in char_map]
        has_human_char = any((a.get("asset_type") or "character") == "character" for a in actors)
        if actors and not has_human_char:
            warnings.append("⚠️ 本鏡只有家電/道具無人類角色，若直接附帶台詞可能導致物件長出人臉或亂動，建議改為「畫外音」或隱藏台詞。")

    return warnings


def _strip_speaker_prefixes(dialogue: str) -> tuple[str, list[str]]:
    """移除『小圓：』『沙發：』與『／』等劇本標記，並回傳偵測到的發話者名稱。"""
    raw = (dialogue or "").strip()
    if not raw:
        return "", []
    speakers: list[str] = []
    cleaned_parts: list[str] = []
    for seg in re.split(r"[／/\n]+", raw):
        part = seg.strip()
        if not part:
            continue
        m = re.match(r"^([^\s：:]{1,12})[：:]\s*(.+)$", part)
        if m:
            speakers.append(m.group(1).strip())
            cleaned_parts.append(m.group(2).strip())
        else:
            cleaned_parts.append(part)
    return " ".join(cleaned_parts).strip(), speakers


def _match_asset_by_name(speaker: str, char_map: dict[int, dict]) -> dict | None:
    sp = (speaker or "").strip()
    if not sp:
        return None
    for asset in char_map.values():
        full_name = (asset.get("name") or "").strip()
        base_name = re.split(r"[（(]", full_name, maxsplit=1)[0].strip()
        if sp == full_name or sp == base_name:
            return asset
    return None


_parse_dialogue_beats = parse_dialogue_beats


def _is_nonhuman_speaker(shot: dict, char_map: dict[int, dict], speakers: list[str]) -> bool:
    sp_id = shot.get("speaker_id")
    if sp_id is not None and sp_id in char_map:
        return (char_map[sp_id].get("asset_type") or "character") != "character"
    if not speakers:
        return False
    for sp in speakers:
        asset = _match_asset_by_name(sp, char_map)
        if asset and (asset.get("asset_type") or "character") != "character":
            return True
    return False


_ACTION_SEGMENT_RE = re.compile(r"\[\s*(\d+(?:\.\d+)?\s*[-~～]\s*\d+(?:\.\d+)?)\s*[s秒][^\]]*\]")
_NONHUMAN_SPEECH_RE = re.compile(r"\b(?:beep|beeps|speak|speaks|say|says|talk|talks|voice|announce|announces)\b", re.IGNORECASE)


def _find_best_segment_for_tc(tc: str, segs: list[dict]) -> dict | None:
    """依時間區間最大重疊度找出最接近的動作段落（相同重疊時取中心點最接近者）。"""
    if not tc or not segs:
        return None
    for s in segs:
        if s.get("tc") == tc:
            return s
    item_rng = parse_timecode_range(tc)
    if item_rng is None:
        return None
    i_start, i_end = item_rng
    i_mid = (i_start + i_end) / 2.0

    best_seg: dict | None = None
    best_score: tuple[float, float] | None = None
    for s in segs:
        seg_rng = parse_timecode_range(s.get("tc") or "")
        if seg_rng is None:
            continue
        s_start, s_end = seg_rng
        ov = min(i_end, s_end) - max(i_start, s_start)
        if ov <= 0:
            continue
        s_mid = (s_start + s_end) / 2.0
        score = (ov, -abs(i_mid - s_mid))
        if best_score is None or score > best_score:
            best_score = score
            best_seg = s
    return best_seg


def _normalize_tc(tc: str) -> str:
    return re.sub(r"\s+", "", tc or "").replace("~", "-").replace("～", "-")


def _parse_action_segments(text: str) -> list[dict]:
    """拆解含時間標記的動作描述，保留各段 header、body 與原始位置。"""
    raw = text or ""
    matches = list(_ACTION_SEGMENT_RE.finditer(raw))
    if not matches:
        return []
    segments: list[dict] = []
    for idx, m in enumerate(matches):
        body_start = m.end()
        body_end = matches[idx + 1].start() if idx + 1 < len(matches) else len(raw)
        raw_body = raw[body_start:body_end]
        # 去掉頭尾空白與分隔符，並精確計算 body 在原文的結尾位置
        trimmed_end = len(raw_body.rstrip(" \t\r\n;；,，."))
        body_text = raw_body[:trimmed_end].lstrip(" \t\r\n;；,，.")
        segments.append(
            {
                "tc": _normalize_tc(m.group(1)),
                "start": m.start(),
                "end": body_start + trimmed_end,
                "header": m.group(0),
                "body": body_text,
            }
        )
    return segments


def _infer_speaker_from_segment(seg_en: str, seg_zh: str, shot: dict, char_map: dict[int, dict]) -> dict | None:
    """依動作段落出現的角色英文代稱或中文名稱推斷說話者。"""
    en_lower = (seg_en or "").lower()
    zh_text = seg_zh or ""
    hits: list[dict] = []
    for cid in shot.get("character_ids", []):
        if cid not in char_map:
            continue
        asset = char_map[cid]
        alias = _resolve_en_alias(asset).lower()
        full_name = (asset.get("name") or "").strip()
        base_name = re.split(r"[（(]", full_name, maxsplit=1)[0].strip()
        en_hit = bool(alias and alias in en_lower)
        zh_hit = bool((full_name and full_name in zh_text) or (base_name and base_name in zh_text))
        if en_hit or zh_hit:
            hits.append(asset)
    if len(hits) == 1:
        return hits[0]
    if len(hits) > 1:
        nonhumans = [a for a in hits if (a.get("asset_type") or "character") != "character"]
        if len(nonhumans) == 1 and _NONHUMAN_SPEECH_RE.search(seg_en or ""):
            return nonhumans[0]
    return None


def _build_dialogue_items(
    dialogue: str,
    shot: dict,
    char_map: dict[int, dict],
    offscreen_dialogue: bool,
    lang: str,
) -> list[dict]:
    beats = _parse_dialogue_beats(dialogue)
    if not beats:
        return []

    en_segs = _parse_action_segments(_clean_en_names((shot.get("action_prompt") or "").strip(), char_map))
    zh_segs = _parse_action_segments((shot.get("action_prompt_zh") or "").strip())

    actors = [char_map[cid] for cid in shot.get("character_ids", []) if cid in char_map]
    has_human_on_screen = any((a.get("asset_type") or "character") == "character" for a in actors)
    sp_id = shot.get("speaker_id")
    fallback_asset = char_map[sp_id] if (sp_id is not None and sp_id in char_map and len(beats) == 1) else None

    items: list[dict] = []
    for idx, beat in enumerate(beats):
        tc = beat["timecode"]
        if not tc:
            if idx < len(en_segs):
                tc = en_segs[idx]["tc"]
            elif idx < len(zh_segs):
                tc = zh_segs[idx]["tc"]

        asset = _match_asset_by_name(beat["speaker"], char_map)
        if asset is None:
            en_match = _find_best_segment_for_tc(tc, en_segs) if tc else None
            zh_match = _find_best_segment_for_tc(tc, zh_segs) if tc else None
            seg_en_body = en_match["body"] if en_match else ""
            seg_zh_body = zh_match["body"] if zh_match else ""
            if not seg_en_body and idx < len(en_segs):
                seg_en_body = en_segs[idx]["body"]
            if not seg_zh_body and idx < len(zh_segs):
                seg_zh_body = zh_segs[idx]["body"]
            asset = _infer_speaker_from_segment(seg_en_body, seg_zh_body, shot, char_map)
        if asset is None:
            asset = fallback_asset

        is_nonhuman = bool(asset and (asset.get("asset_type") or "character") != "character")
        voice_clause = _format_voice_clause(asset)
        txt = beat["text"]

        if lang == "en":
            if is_nonhuman and has_human_on_screen:
                body = (
                    f'off-screen voice ({_resolve_en_alias(asset)}) says in Mandarin{voice_clause} '
                    f'while the human character keeps mouth closed: "{txt}"'
                )
            elif offscreen_dialogue or is_nonhuman:
                body = f'off-screen voice says in Mandarin{voice_clause}: "{txt}"'
            elif asset:
                body = f'{_resolve_en_alias(asset)} says in Mandarin{voice_clause}: "{txt}"'
            else:
                body = f'speaking in Mandarin: "{txt}"'
        else:
            sp_label = beat["speaker"] or (asset["name"] if asset else "")
            offscreen_note = "（畫外音）" if (offscreen_dialogue or is_nonhuman) else ""
            if sp_label:
                body = f"{sp_label}{offscreen_note}：「{txt}」"
            else:
                body = f"{offscreen_note}「{txt}」"

        items.append({"tc": tc, "body": body})
    return items


def _format_dialogue_items(items: list[dict], lang: str) -> str:
    if not items:
        return ""
    if lang == "en":
        return "; ".join(f"[{it['tc']}s] {it['body']}" if it["tc"] else it["body"] for it in items)
    return "；".join(f"[{it['tc']}秒] {it['body']}" if it["tc"] else it["body"] for it in items)


def _merge_dialogue_into_action(action_text: str, items: list[dict], lang: str) -> tuple[str, list[dict]]:
    """將對白依時間區間最大重疊度併入對應動作段落，回傳 (合併後動作文字, 未對上的對白)。"""
    segs = _parse_action_segments(action_text)
    if not segs or not items:
        return action_text, items

    appends: dict[int, list[str]] = {}
    leftover: list[dict] = []
    for it in items:
        tc = it.get("tc") or ""
        target_seg = _find_best_segment_for_tc(tc, segs) if tc else None
        if target_seg is not None:
            appends.setdefault(target_seg["start"], []).append(it["body"])
        else:
            leftover.append(it)

    if not appends:
        return action_text, items

    joiner = ", " if lang == "en" else "，"
    result = action_text
    for s in sorted(segs, key=lambda x: x["start"], reverse=True):
        extra = appends.get(s["start"])
        if not extra:
            continue
        merged_body = f"{s['body']}{joiner}{joiner.join(extra)}" if s["body"] else joiner.join(extra)
        prefix = f"{s['header']} " if s["header"] else ""
        result = result[: s["start"]] + prefix + merged_body + result[s["end"] :]

    return result, leftover


def _format_dialogue_for_prompt(
    dialogue: str,
    shot: dict,
    char_map: dict[int, dict],
    offscreen_dialogue: bool,
) -> str:
    beats = _parse_dialogue_beats(dialogue)
    if not beats:
        return ""

    en_segs = _parse_action_segments(_clean_en_names((shot.get("action_prompt") or "").strip(), char_map))
    if len(beats) == 1 and not beats[0]["timecode"] and not beats[0]["speaker"] and not en_segs:
        txt = beats[0]["text"]
        actors = [char_map[cid] for cid in shot.get("character_ids", []) if cid in char_map]
        has_human_on_screen = any((a.get("asset_type") or "character") == "character" for a in actors)
        nonhuman_speaking = _is_nonhuman_speaker(shot, char_map, [])
        sp_id = shot.get("speaker_id")
        sp_asset = char_map[sp_id] if (sp_id is not None and sp_id in char_map) else None
        voice_clause = _format_voice_clause(sp_asset)
        if nonhuman_speaking and has_human_on_screen:
            return (
                "The human character keeps their mouth closed silently while an off-screen voice "
                f'speaks in Mandarin{voice_clause}: "{txt}"'
            )
        if offscreen_dialogue or nonhuman_speaking:
            return f'Off-screen voice in Mandarin{voice_clause}: "{txt}"'
        return f'Speaking in Mandarin{voice_clause}: "{txt}"'

    items = _build_dialogue_items(dialogue, shot, char_map, offscreen_dialogue, "en")
    return _format_dialogue_items(items, "en")


def _format_dialogue_for_prompt_zh(
    dialogue: str,
    shot: dict,
    char_map: dict[int, dict],
    offscreen_dialogue: bool,
) -> str:
    beats = _parse_dialogue_beats(dialogue)
    if not beats:
        return ""

    zh_segs = _parse_action_segments((shot.get("action_prompt_zh") or "").strip())
    if len(beats) == 1 and not beats[0]["timecode"] and not beats[0]["speaker"] and not zh_segs:
        return f"「{beats[0]['text']}」"

    items = _build_dialogue_items(dialogue, shot, char_map, offscreen_dialogue, "zh")
    return _format_dialogue_items(items, "zh")


def generate_storyboard(
    api_key: str,
    model_name: str,
    story_text: str,
    selected_characters: list[dict],
    target_shot_count: int = 8,
    duration_preset: str = "short_4_5s",
) -> list[dict]:
    from google import genai
    from google.genai import types

    StoryboardResponse = _get_storyboard_response_model()
    client = genai.Client(api_key=api_key)
    preset = get_clip_duration_preset(duration_preset)
    min_sec = preset["min_sec"]
    max_sec = preset["max_sec"]
    target_sec = preset["target_sec"]

    if preset["pack_mode"]:
        packing_rules = f"""
【單鏡時長與省點數長鏡打包規則（目前模式：{preset['label']}）】
8. 同場多節拍打包（省點數核心）：
   - 請將**同一場次（相同 `location_id`）內連續的動作、反應與 2~4 句對白**打包成一支 {min_sec}~{max_sec} 秒（目標約 {target_sec} 秒）的長鏡，充分利用影片生成軟體的最長時長，避免拆成一堆 3 秒碎鏡。
9. 時間軸分段腳本格式（極重要）：
   - `action_prompt`（純英文）必須使用時間軸分段格式標明節拍與鏡頭切換，例如：`[0-4s] Medium shot, ...; [4-9s, Cut to close-up] ...; [9-14s, Reaction shot] ...`。
   - `action_prompt_zh`（繁體中文）必須同步使用對應時間軸，例如：`[0-4秒] ...；[4-9秒，切特寫] ...`。
   - `start_frame_prompt` 依然嚴格只描述 **第 0 秒**（第一段動作開始前）的靜止構圖，且站位與朝向須與第 1 時間段動作對齊。
10. 風險控管與秒數填寫：
   - 若本鏡包含極高難度複雜手部/打鬥/螢幕文字特寫，可適度縮短為 4~6 秒以降低抽卡重抽風險；其餘穩定演出鏡頭應盡量填滿 {min_sec}~{max_sec} 秒。
   - `duration_sec` 請填寫該鏡建議在影片生成軟體選擇的整數秒數（如 Veo 3.1 選 6 或 8；Omni 1.2 Flash 選 10~15）。
   - `dialogue` 每句一定要寫 `[起-迄s] 角色名：台詞`，時間段必須跟 `action_prompt` 的時間段一模一樣，例如 `[0-4s] 阿傑：早安／[4-10s] 小圓：電力不足`；就算只有一句，在打包模式也要標時間與角色名。角色名必須是名冊裡的名稱。
"""
    else:
        packing_rules = f"""
【單鏡時長與短鏡規則（目前模式：{preset['label']}）】
8. 一鏡一發話者、單鏡單動作（防錯嘴）：
   - **絕對不可把兩人或多個家電的來回對白硬塞進同一鏡**！一句對白或一個反應就獨立拆一鏡，`dialogue` 嚴禁包含 `／` 分隔。
   - 每鏡只安排 1~2 個清晰連貫的物理動作，`duration_sec` 通常落在 {min_sec}~{max_sec} 秒（預設約 {target_sec} 秒）。
"""

    system_instruction = STORYBOARD_SYSTEM_PROMPT.strip() + "\n" + packing_rules.strip()

    locations = [c for c in selected_characters if (c.get("asset_type") or "character") == "location"]
    actors = [c for c in selected_characters if (c.get("asset_type") or "character") != "location"]

    loc_roster = "\n".join(
        f"- ID: {c['id']} | 名稱: {c['name']} | 英文代稱: {_resolve_en_alias(c)} | 空間特徵: {_resolve_short_anchor(c)}"
        for c in locations
    ) or "（本集無指定固定場景）"

    actor_roster = "\n".join(
        _format_actor_roster_line(c) for c in actors
    ) or "（本集無指定固定角色或道具）"

    user_prompt = f"""
【固定場景名冊（供 location_id 選擇）】
{loc_roster}

【角色與道具名冊（供 character_ids 選擇，action_prompt 請一律使用英文代稱）】
{actor_roster}

【目標分鏡數與時長】
大約拆解為 {target_shot_count} 顆鏡頭（可視劇情節奏微調），單鏡目標時長：{min_sec}~{max_sec} 秒（目標約 {target_sec} 秒）。

【故事劇本】
{story_text}
"""
    response = client.models.generate_content(
        model=model_name,
        contents=user_prompt,
        config=types.GenerateContentConfig(
            system_instruction=system_instruction,
            response_mime_type="application/json",
            response_schema=StoryboardResponse,
            temperature=0.4,
        ),
    )
    parsed = StoryboardResponse.model_validate_json(response.text)
    return [shot.model_dump() for shot in parsed.shots]


def optimize_character_anchor(api_key: str, model_name: str, zh_desc: str) -> str:
    from google import genai

    client = genai.Client(api_key=api_key)
    prompt = (
        "將以下角色、道具或場景描述轉換成一段精簡、具體、適合 AI 影片生成的英文鎖定詞"
        "（只描述核心外貌、服裝配色、材質外型或空間方位，不要加畫風詞（如 Pixar/3D style）、鏡頭景別機位詞（如 medium shot / low angle）或動作劇情，純英文單段輸出）：\n"
        f"{zh_desc}"
    )
    resp = client.models.generate_content(model=model_name, contents=prompt)
    return resp.text.strip()


def optimize_asset_metadata(
    api_key: str,
    model_name: str,
    name: str,
    zh_desc: str,
    visual_anchor: str = "",
    asset_type: str = "character",
) -> dict:
    from google import genai
    from google.genai import types

    AssetMetadataResponse = _get_asset_metadata_response_model()
    client = genai.Client(api_key=api_key)
    type_hint = {"character": "角色", "prop": "道具/家電", "location": "固定場景環境"}.get(asset_type, "角色")
    prompt = f"""
請根據以下資產資訊（類型：{type_hint}），補齊並最佳化四個欄位，確保英文與繁體中文完全一致：
- 資產名稱：{name}
- 中文描述：{zh_desc or '（未提供，請依英文鎖定詞翻譯成自然台灣繁體中文）'}
- 現有英文鎖定詞：{visual_anchor or '（未提供，請依中文描述生成）'}

規則：
1. `en_alias`：3~8 個字的精簡英文名詞片語（不含標點，例如 "tired male office worker in blue shirt" 或 "dim late-night Taiwanese apartment living room"），嚴禁包含畫風詞（如 Pixar/3D/CGI style，畫風由全域設定負責）與鏡頭景別/機位詞（如 medium shot / low angle，運鏡由單鏡負責）。
2. `short_anchor`：15~30 個字的精簡英文辨識特徵（附圖時點名用），嚴禁包含畫風詞（如 Pixar/3D/CGI style，畫風由全域設定負責）與鏡頭景別/機位詞（如 medium shot / low angle，運鏡由單鏡負責）。
3. `visual_anchor`：完整英文鎖定詞（純英文單段）。
4. `visual_anchor_zh`：完整繁體中文鎖定詞（純台灣繁體中文單段）。
5. `voice_profile`：角色或發聲家電的英文聲音與語氣描述（如 "hoarse, exhausted gravelly male voice" 或 "cheerful synthetic female voice"）；若為固定場景 (`location`) 請留空字串。
"""
    resp = client.models.generate_content(
        model=model_name,
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=AssetMetadataResponse,
            temperature=0.2,
        ),
    )
    parsed = AssetMetadataResponse.model_validate_json(resp.text)
    data = parsed.model_dump()
    for field in ("en_alias", "short_anchor"):
        cleaned = _strip_style_boilerplate(data.get(field) or "")
        if cleaned:
            data[field] = cleaned
    if asset_type == "location":
        data["voice_profile"] = ""
    else:
        data["voice_profile"] = (data.get("voice_profile") or "").strip()
    return data


def _split_assets_for_shot(shot: dict, char_map: dict[int, dict]) -> tuple[dict | None, list[dict]]:
    loc_asset = None
    loc_id = shot.get("location_id")
    if loc_id is not None and loc_id in char_map:
        loc_asset = char_map[loc_id]

    actors: list[dict] = []
    for cid in shot.get("character_ids", []):
        if loc_id is not None and cid == loc_id:
            continue
        if cid not in char_map:
            continue
        asset = char_map[cid]
        if (asset.get("asset_type") or "character") == "location":
            if loc_asset is None:
                loc_asset = asset
        else:
            actors.append(asset)
    return loc_asset, actors


def build_platform_prompt(
    style_prompt: str,
    shot: dict,
    char_map: dict[int, dict],
    source_ai: str = "Google Flow",
    lang: str | None = None,
    include_dialogue: bool = False,
    aspect_ratio: str = "16:9",
    prompt_mode: str = "ingredients_video",
    offscreen_dialogue: bool = False,
) -> str:
    eff_lang = lang if lang in ("en", "zh") else default_prompt_lang(source_ai)
    shot_dmode = (shot.get("dialogue_mode") or "global").strip()
    if shot_dmode == "mute":
        include_dialogue = False
        offscreen_dialogue = False
    elif shot_dmode == "on_screen":
        include_dialogue = True
        offscreen_dialogue = False
    elif shot_dmode == "off_screen":
        include_dialogue = True
        offscreen_dialogue = True
    style = (style_prompt or "").strip()
    loc_asset, actors = _split_assets_for_shot(shot, char_map)

    cam_en = _clean_en_names((shot.get("camera_movement") or "").strip(), char_map)
    if prompt_mode == "keyframe_image" and cam_en:
        cam_en = re.sub(r",?\s*\b(?:cinematic\s+)?24fps\b", "", cam_en, flags=re.IGNORECASE).strip(" ,.")
    scene_en = _clean_en_names((shot.get("scene_setting") or "").strip(), char_map)
    start_frame_en = _clean_en_names((shot.get("start_frame_prompt") or "").strip(), char_map)
    action_en = _clean_en_names((shot.get("action_prompt") or "").strip(), char_map)
    action_zh = (shot.get("action_prompt_zh") or "").strip() or (shot.get("action_prompt") or "").strip()
    dlg = (shot.get("dialogue") or "").strip()
    clean_dlg_zh, _ = _strip_speaker_prefixes(dlg)
    dur_sec = float(shot.get("duration_sec") or 5.0)
    is_long_clip = (prompt_mode != "keyframe_image") and (
        dur_sec >= 7.0 or bool(_TIMECODE_RE.search(f"{action_en} {action_zh}"))
    )
    dur_hint_zh = f"【建議時長】約 {int(round(dur_sec))} 秒（請依時間軸分段依序演出）"
    dur_hint_en = f"Total clip duration: ~{int(round(dur_sec))}s, following the timecoded beats smoothly"

    if eff_lang == "zh":
        parts: list[str] = []
        ratio_note = "" if (not style or aspect_ratio in style) else f"，畫面比例 {aspect_ratio}"

        zh_leftover_str = ""
        if include_dialogue and dlg and prompt_mode != "keyframe_image":
            items_zh = _build_dialogue_items(dlg, shot, char_map, offscreen_dialogue, "zh")
            if _parse_action_segments(action_zh) and any(it["tc"] for it in items_zh):
                action_zh, leftover_zh = _merge_dialogue_into_action(action_zh, items_zh, "zh")
                zh_leftover_str = _format_dialogue_items(leftover_zh, "zh")
            else:
                zh_leftover_str = _format_dialogue_for_prompt_zh(dlg, shot, char_map, offscreen_dialogue)

        if prompt_mode == "i2v_motion":
            has_timed_action = bool(_parse_action_segments(action_zh))
            if cam_en and not has_timed_action:
                parts.append(f"【運鏡】{cam_en}")
            if action_zh:
                parts.append(f"【動態動作】基於首幀畫面，{action_zh}")
            if zh_leftover_str:
                prefix = "畫外音對白" if offscreen_dialogue else "角色口語對白"
                parts.append(f"【{prefix}】{zh_leftover_str}")
            if cam_en and has_timed_action:
                cam_tail = _extract_camera_quality_tail(cam_en)
                if cam_tail:
                    parts.append(f"【畫質與景深】{cam_tail}")
            if is_long_clip:
                parts.append(dur_hint_zh)
            return "\n".join(parts)

        if cam_en:
            parts.append(f"【構圖與運鏡】{cam_en}")
        if loc_asset:
            loc_zh = (loc_asset.get("visual_anchor_zh") or "").strip() or _resolve_short_anchor(loc_asset)
            parts.append(f"【固定場景】{loc_asset['name']}（{loc_zh}）")
        if scene_en:
            parts.append(f"【環境光影】{scene_en}")
        if actors:
            actor_strs = []
            for a in actors:
                zh_a = (a.get("visual_anchor_zh") or "").strip()
                desc = zh_a if zh_a else (_resolve_short_anchor(a) if prompt_mode != "text_only" else a.get("visual_anchor", ""))
                actor_strs.append(f"{a['name']}（{desc}）")
            parts.append(f"【出場角色與物件】{'；'.join(actor_strs)}")
        if prompt_mode == "keyframe_image":
            if start_frame_en:
                parts.append(f"【第 0 秒首幀畫面】{start_frame_en}")
            elif action_zh:
                parts.append(f"【第 0 秒起始畫面】動作發生前的起始站位：{action_zh}")
        elif action_zh:
            parts.append(f"【畫面與動作】{action_zh}")
        if style:
            parts.append(f"【畫風】{style}{ratio_note}")
        if prompt_mode == "keyframe_image":
            parts.append("【生成要求】靜態電影關鍵幀畫面，構圖精準無動態模糊。")
        elif zh_leftover_str:
            prefix = "畫外音對白" if offscreen_dialogue else "對白"
            parts.append(f"【{prefix}】{zh_leftover_str}")
        if is_long_clip:
            parts.append(dur_hint_zh)
        return "\n".join(parts)

    # English narrative templates optimized per workflow mode
    segments: list[str] = []
    en_leftover_str = ""
    if include_dialogue and dlg and prompt_mode != "keyframe_image":
        items_en = _build_dialogue_items(dlg, shot, char_map, offscreen_dialogue, "en")
        if _parse_action_segments(action_en) and any(it["tc"] for it in items_en):
            action_en, leftover_en = _merge_dialogue_into_action(action_en, items_en, "en")
            en_leftover_str = _format_dialogue_items(leftover_en, "en")
        else:
            en_leftover_str = _format_dialogue_for_prompt(dlg, shot, char_map, offscreen_dialogue)

    if prompt_mode == "i2v_motion":
        has_timed_action = bool(_parse_action_segments(action_en))
        if cam_en and not has_timed_action:
            segments.append(cam_en.rstrip("."))
        if action_en:
            segments.append(f"From the starting frame, {action_en.rstrip('.')}")
        if scene_en:
            segments.append(f"Subtle ambient lighting: {scene_en.rstrip('.')}")
        if en_leftover_str:
            segments.append(en_leftover_str)
        if cam_en and has_timed_action:
            cam_tail = _extract_camera_quality_tail(cam_en)
            if cam_tail:
                segments.append(cam_tail.rstrip("."))
        if is_long_clip:
            segments.append(dur_hint_en)
        return ". ".join(s for s in segments if s) + "."

    if prompt_mode == "keyframe_image":
        if cam_en:
            segments.append(cam_en.rstrip("."))
        if style:
            style_line = style if aspect_ratio in style else f"{style}, aspect ratio {aspect_ratio}"
            segments.append(style_line.rstrip("."))
        if loc_asset:
            segments.append(f"Setting: {_resolve_short_anchor(loc_asset).rstrip('.')}")
        if scene_en:
            segments.append(scene_en.rstrip("."))
        if actors:
            actor_cues = []
            for a in actors:
                alias = _resolve_en_alias(a)
                cue = _distinct_short_cue(a, alias)
                actor_cues.append(f"{alias} ({cue})" if cue else alias)
            segments.append(f"Subjects: {'; '.join(actor_cues)}")
        if start_frame_en:
            segments.append(start_frame_en.rstrip("."))
        elif action_en:
            segments.append(f"Starting frame composition before the action unfolds: {action_en.rstrip('.')}")
        segments.append("Still cinematic film frame, crisp focus, no motion blur")
        return ". ".join(s for s in segments if s) + "."

    if prompt_mode == "ingredients_video":
        if cam_en:
            segments.append(cam_en.rstrip("."))
        if style:
            style_line = style if aspect_ratio in style else f"{style}, aspect ratio {aspect_ratio}"
            segments.append(style_line.rstrip("."))
        if loc_asset:
            loc_alias = _resolve_en_alias(loc_asset)
            loc_cue = _distinct_short_cue(loc_asset, loc_alias)
            loc_phrase = f"In the {loc_alias} from the reference image ({loc_cue})" if loc_cue else f"In the {loc_alias} from the reference image"
            if scene_en:
                segments.append(f"{loc_phrase}, {scene_en.rstrip('.')}")
            else:
                segments.append(loc_phrase)
        elif scene_en:
            segments.append(scene_en.rstrip("."))
        if actors:
            actor_cues = []
            for a in actors:
                alias = _resolve_en_alias(a)
                cue = _distinct_short_cue(a, alias)
                actor_cues.append(f"{alias} ({cue})" if cue else alias)
            segments.append(f"Featuring {'; '.join(actor_cues)}")
        if action_en:
            segments.append(action_en.rstrip("."))
        if en_leftover_str:
            segments.append(en_leftover_str)
        if is_long_clip:
            segments.append(dur_hint_en)
        return ". ".join(s for s in segments if s) + "."

    # text_only fallback (no reference images)
    if cam_en:
        segments.append(cam_en.rstrip("."))
    if style:
        style_line = style if aspect_ratio in style else f"{style}, aspect ratio {aspect_ratio}"
        segments.append(style_line.rstrip("."))
    if loc_asset:
        segments.append(f"Location: {loc_asset.get('visual_anchor', '').rstrip('.')}")
    if scene_en:
        segments.append(scene_en.rstrip("."))
    if actors:
        actor_cues = [f"{_resolve_en_alias(a)} ({a.get('visual_anchor', '')})" for a in actors]
        segments.append(f"Characters & props: {'; '.join(actor_cues)}")
    if action_en:
        segments.append(action_en.rstrip("."))
    if en_leftover_str:
        segments.append(en_leftover_str)
    if is_long_clip:
        segments.append(dur_hint_en)
    return ". ".join(s for s in segments if s) + "."


def build_flow_prompt(
    style_prompt: str,
    shot: dict,
    char_map: dict[int, dict],
    include_dialogue: bool = False,
) -> str:
    return build_platform_prompt(
        style_prompt=style_prompt,
        shot=shot,
        char_map=char_map,
        source_ai="Google Flow",
        lang="en",
        include_dialogue=include_dialogue,
        prompt_mode="ingredients_video",
    )


def generate_keyframe_image(
    api_key: str,
    image_model: str,
    prompt_text: str,
    ref_image_paths: list[str],
    aspect_ratio: str = "16:9",
    output_path: Path | None = None,
    shot: dict | None = None,
    char_map: dict[int, dict] | None = None,
    continuity_ref_path: str | None = None,
) -> bytes:
    """使用 Gemini 影像生成模型，結合參考圖（優先序防截斷＋同場連戲參考）與首幀生圖 Prompt 產出靜態關鍵幀圖。"""
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key)
    contents: list = []

    valid_cont = (
        Path(continuity_ref_path)
        if continuity_ref_path and Path(continuity_ref_path).exists()
        else None
    )
    if shot is not None and char_map is not None:
        plan = prioritize_keyframe_refs(
            shot,
            char_map,
            max_refs=4,
            check_exists=True,
            continuity_ref_path=str(valid_cont) if valid_cont else None,
        )
        valid_paths = [Path(p) for p in plan["ref_paths"]]
    else:
        ordered_paths: list[Path] = []
        seen_resolved: set[Path] = set()
        if valid_cont is not None:
            ordered_paths.append(valid_cont)
            seen_resolved.add(valid_cont.resolve())
        for raw_p in ref_image_paths:
            if not raw_p:
                continue
            p = Path(raw_p)
            if not p.exists():
                continue
            res = p.resolve()
            if res not in seen_resolved:
                ordered_paths.append(p)
                seen_resolved.add(res)
        valid_paths = ordered_paths[:4]

    if valid_paths:
        contents.append(
            "Use the attached reference images strictly to preserve the exact character faces, "
            "outfits, appliance designs, and room layout/materials:\n"
        )
        if valid_cont is not None:
            contents.append(
                "Continuity reference (first attached image from the previous shot in the same scene): "
                "preserve lighting, color temperature, and prop placement from the previous shot, "
                "while switching camera angle and shot scale strictly per this shot's composition prompt. "
                "延續前鏡光影、色溫與道具陳設位置，但依本鏡構圖切換機位與景別。\n"
            )
        for p in valid_paths:
            mime, _ = mimetypes.guess_type(str(p))
            contents.append(types.Part.from_bytes(data=p.read_bytes(), mime_type=mime or "image/jpeg"))

    contents.append(prompt_text)

    resp = client.models.generate_content(
        model=image_model,
        contents=contents,
        config=types.GenerateContentConfig(
            response_modalities=["IMAGE"],
            image_config=types.ImageConfig(aspect_ratio=aspect_ratio),
        ),
    )

    image_bytes: bytes | None = None
    for cand in getattr(resp, "candidates", []) or []:
        content = getattr(cand, "content", None)
        for part in getattr(content, "parts", []) or []:
            inline = getattr(part, "inline_data", None)
            if inline and getattr(inline, "data", None):
                image_bytes = inline.data
                break
        if image_bytes:
            break

    if not image_bytes:
        raise RuntimeError("Gemini 未回傳圖片內容（可能是模型不支援生圖、配額限制或內容被安全政策過濾）。")

    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(image_bytes)

    return image_bytes
