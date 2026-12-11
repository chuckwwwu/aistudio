"""Pure filesystem and .env helper functions (zero Streamlit dependency)."""

from pathlib import Path
import re
import time
from typing import Any

_VIDEO_EXTENSIONS = {".mp4", ".mov", ".webm"}


def load_saved_api_key(env_path: Path) -> str:
    """從本機 .env 讀取已儲存的 GEMINI_API_KEY。"""
    if not env_path.exists():
        return ""
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or not line.startswith("GEMINI_API_KEY="):
            continue
        val = line.split("=", 1)[1].strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        return val.strip()
    return ""


def save_api_key_to_env(key: str, env_path: Path) -> None:
    """將 GEMINI_API_KEY 寫入本機 .env（保留其他設定列）。"""
    clean = key.strip().replace("\r", "").replace("\n", "")
    lines = []
    if env_path.exists():
        lines = [
            ln
            for ln in env_path.read_text(encoding="utf-8").splitlines()
            if not ln.strip().startswith("GEMINI_API_KEY=")
        ]
    lines.append(f"GEMINI_API_KEY={clean}")
    env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def clear_saved_api_key(env_path: Path) -> None:
    """從本機 .env 移除 GEMINI_API_KEY；若無其他內容則刪除檔案。"""
    if not env_path.exists():
        return
    remaining = [
        ln
        for ln in env_path.read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.strip().startswith("GEMINI_API_KEY=")
    ]
    if remaining:
        env_path.write_text("\n".join(remaining) + "\n", encoding="utf-8")
    else:
        env_path.unlink(missing_ok=True)


def find_latest_downloaded_video(downloads_dir: Path | None = None) -> Path | None:
    """掃描下載資料夾並回傳最新修改的影片檔案路徑。"""
    downloads = downloads_dir if downloads_dir is not None else (Path.home() / "Downloads")
    try:
        if not downloads.exists():
            return None
        vids = [
            p
            for p in downloads.iterdir()
            if p.is_file() and p.suffix.lower() in _VIDEO_EXTENSIONS
        ]
        return max(vids, key=lambda p: p.stat().st_mtime) if vids else None
    except OSError:
        return None


def format_file_age(path: Path, now: float | None = None) -> str:
    """將檔案最後修改時間轉換為相對時間字串。"""
    try:
        current = time.time() if now is None else now
        diff = max(0, int(current - path.stat().st_mtime))
    except OSError:
        return ""
    if diff < 60:
        return f"{diff} 秒前"
    if diff < 3600:
        return f"{diff // 60} 分鐘前"
    if diff < 86400:
        return f"{diff // 3600} 小時前"
    return f"{diff // 86400} 天前"


def extract_shot_number(filename: str) -> int | None:
    """只匹配明確的鏡號命名（shot_01 / s01 / 01_xxx），避免誤抓 1080p 或隨機十六進位 ID。"""
    stem = Path(filename).stem
    m = re.search(r"shot[_\-\s]*(\d+)", stem, re.IGNORECASE)
    if m:
        return int(m.group(1))
    m2 = re.search(r"(?:^|[_\-\s])s(\d{1,3})(?:[_\-\s.]|$)", stem, re.IGNORECASE)
    if m2:
        return int(m2.group(1))
    m3 = re.match(r"^(\d{1,3})(?:[_\-\s.]|$)", stem)
    if m3:
        return int(m3.group(1))
    return None


def safe_unlink_file(file_path: str | Path | None, keep_path: Path | None = None) -> bool:
    """安全刪除實體檔案；若檔案不存在或與 keep_path 相同則略過。"""
    if not file_path:
        return False
    raw = str(file_path).strip()
    if not raw:
        return False
    target = Path(raw)
    try:
        if keep_path is not None and target.resolve() == keep_path.resolve():
            return False
        if target.exists() and target.is_file():
            target.unlink(missing_ok=True)
            return True
    except OSError:
        return False
    return False


def match_batch_video_files(
    file_items: list[tuple[str, Any]],
    shots: list[dict[str, Any]],
) -> tuple[list[tuple[int, Any, dict[str, Any]]], list[str]]:
    """依檔名中的明確鏡號將批量上傳影片配對至對應分鏡。"""
    shot_by_idx = {s["order_index"]: s for s in shots}
    matched: list[tuple[int, Any, dict[str, Any]]] = []
    unmatched: list[str] = []
    for filename, payload in file_items:
        num = extract_shot_number(filename)
        if num and num in shot_by_idx:
            matched.append((num, payload, shot_by_idx[num]))
        else:
            unmatched.append(filename)
    return matched, unmatched
