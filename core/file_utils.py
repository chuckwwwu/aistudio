"""Pure filesystem and .env helper functions (zero Streamlit dependency)."""

from collections import Counter
from dataclasses import dataclass
import hashlib
from pathlib import Path
import re
import time
from typing import Any

_VIDEO_EXTENSIONS = {".mp4", ".mov", ".webm"}
_TEMP_EXTENSIONS = {".crdownload", ".part", ".tmp"}


@dataclass(frozen=True)
class ScannedVideoFile:
    """Metadata for a candidate video file from Downloads, inbox, or upload."""

    name: str
    path: Path | None
    size: int
    mtime_ns: int
    source: str = "downloads"
    payload: Any = None

    @property
    def fingerprint(self) -> tuple[str, int, int]:
        """Return stable (name, size, mtime_ns) fingerprint tuple."""
        return (self.name, self.size, self.mtime_ns)

    @property
    def fingerprint_id(self) -> str:
        """Return short deterministic hash suitable for widget keys."""
        raw = f"{self.name}|{self.size}|{self.mtime_ns}".encode("utf-8")
        return hashlib.sha1(raw).hexdigest()[:12]


@dataclass(frozen=True)
class BatchMatchItem:
    """Single candidate matching suggestion produced by two-stage matching."""

    candidate: ScannedVideoFile
    target_order_index: int | None
    target_shot: dict[str, Any] | None
    match_source: str  # "explicit" | "mtime_queue" | "overflow"
    will_overwrite: bool
    has_conflict: bool
    reason: str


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


def format_file_size(size_bytes: int) -> str:
    """將位元組大小格式化為易讀字串。"""
    if size_bytes < 1024:
        return f"{size_bytes} B"
    if size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    if size_bytes < 1024 * 1024 * 1024:
        return f"{size_bytes / (1024 * 1024):.1f} MB"
    return f"{size_bytes / (1024 * 1024 * 1024):.2f} GB"


def scan_video_candidates(
    directory: Path,
    source: str = "downloads",
    max_age_seconds: float | None = 7200.0,
    max_count: int = 20,
    now: float | None = None,
    exclude_fingerprints: set[tuple[str, int, int]] | None = None,
) -> tuple[list[ScannedVideoFile], list[str]]:
    """掃描資料夾內的合法影片候選清單（略過暫存檔、0-byte 檔與已匯入指紋，單檔鎖定降級提示）。"""
    warnings: list[str] = []
    try:
        if not directory.exists() or not directory.is_dir():
            return [], warnings
        entries = list(directory.iterdir())
    except OSError as exc:
        warnings.append(f"無法掃描資料夾 {directory}：{exc}")
        return [], warnings

    current = time.time() if now is None else now
    items: list[ScannedVideoFile] = []

    for p in entries:
        try:
            if not p.is_file():
                continue
            suffix = p.suffix.lower()
            if suffix in _TEMP_EXTENSIONS or suffix not in _VIDEO_EXTENSIONS:
                continue
            st_res = p.stat()
        except OSError as exc:
            warnings.append(f"無法讀取檔案 {p.name}（可能正被鎖定）：{exc}")
            continue

        if st_res.st_size <= 0:
            continue
        if max_age_seconds is not None and (current - st_res.st_mtime) > max_age_seconds:
            continue

        fp = (p.name, st_res.st_size, st_res.st_mtime_ns)
        if exclude_fingerprints and fp in exclude_fingerprints:
            continue

        items.append(
            ScannedVideoFile(
                name=p.name,
                path=p,
                size=st_res.st_size,
                mtime_ns=st_res.st_mtime_ns,
                source=source,
            )
        )

    if max_count > 0 and len(items) > max_count:
        items = sorted(items, key=lambda c: (-c.mtime_ns, c.name.lower(), c.name))[:max_count]

    items.sort(key=lambda c: (c.mtime_ns, c.name.lower(), c.name))
    return items, warnings


def detect_duplicate_target_orders(assignments: list[tuple[str, int | None]]) -> set[int]:
    """回傳被兩支以上影片重複指派的鏡號集合。"""
    counts = Counter(order_idx for _, order_idx in assignments if order_idx is not None)
    return {order_idx for order_idx, cnt in counts.items() if cnt > 1}


def plan_batch_video_matches(
    candidates: list[ScannedVideoFile],
    shots: list[dict[str, Any]],
    existing_clip_order_indices: set[int] | None = None,
) -> list[BatchMatchItem]:
    """兩段式純函數配對：1) 明確鏡號優先對齊 order_index；2) 無明確鏡號依 mtime 順序填入待收片鏡頭。"""
    shot_by_order: dict[int, dict[str, Any]] = {int(s["order_index"]): s for s in shots}
    if existing_clip_order_indices is not None:
        has_clip_orders = set(existing_clip_order_indices)
    else:
        has_clip_orders = {
            int(s["order_index"])
            for s in shots
            if (s.get("clip_path") or "").strip()
        }

    sorted_candidates = sorted(candidates, key=lambda c: (c.mtime_ns, c.name.lower(), c.name))
    explicit_targets: dict[int, int] = {}
    explicit_claimed_orders: set[int] = set()

    for idx, cand in enumerate(sorted_candidates):
        num = extract_shot_number(cand.name)
        if num is not None and num in shot_by_order:
            explicit_targets[idx] = num
            explicit_claimed_orders.add(num)

    pending_orders = sorted(
        order_idx
        for order_idx in shot_by_order
        if order_idx not in has_clip_orders and order_idx not in explicit_claimed_orders
    )

    queue_pos = 0
    provisional: list[tuple[ScannedVideoFile, int | None, str]] = []
    for idx, cand in enumerate(sorted_candidates):
        if idx in explicit_targets:
            provisional.append((cand, explicit_targets[idx], "explicit"))
        elif queue_pos < len(pending_orders):
            provisional.append((cand, pending_orders[queue_pos], "mtime_queue"))
            queue_pos += 1
        else:
            provisional.append((cand, None, "overflow"))

    conflict_orders = detect_duplicate_target_orders(
        [(cand.fingerprint_id, tgt) for cand, tgt, _ in provisional]
    )

    results: list[BatchMatchItem] = []
    for cand, tgt, match_source in provisional:
        target_shot = shot_by_order[tgt] if tgt is not None else None
        will_overwrite = tgt is not None and tgt in has_clip_orders
        has_conflict = tgt is not None and tgt in conflict_orders

        if match_source == "explicit" and tgt is not None:
            reason = f"檔名含明確鏡號 {tgt:02d}"
        elif match_source == "mtime_queue" and tgt is not None:
            reason = f"無明確鏡號，依修改時間順序配對第 {tgt:02d} 鏡"
        else:
            reason = "無明確鏡號且待收片鏡頭已滿，未配對（待手動指定）"

        if will_overwrite:
            reason += "（將覆寫已有影片）"
        if has_conflict:
            reason += "（多檔指向同一鏡）"

        results.append(
            BatchMatchItem(
                candidate=cand,
                target_order_index=tgt,
                target_shot=target_shot,
                match_source=match_source,
                will_overwrite=will_overwrite,
                has_conflict=has_conflict,
                reason=reason,
            )
        )
    return results
