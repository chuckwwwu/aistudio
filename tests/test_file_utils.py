"""Unit tests for core.file_utils."""

import os
from pathlib import Path

from core.file_utils import (
    ScannedVideoFile,
    clear_saved_api_key,
    detect_duplicate_target_orders,
    extract_shot_number,
    find_latest_downloaded_video,
    format_file_age,
    format_file_size,
    load_saved_api_key,
    plan_batch_video_matches,
    safe_unlink_file,
    save_api_key_to_env,
    scan_video_candidates,
)


def test_env_api_key_roundtrip(tmp_path: Path):
    env_file = tmp_path / ".env"
    assert load_saved_api_key(env_file) == ""

    env_file.write_text("OTHER_VAR=123\n", encoding="utf-8")
    save_api_key_to_env("  my-secret-key\n", env_file)
    assert load_saved_api_key(env_file) == "my-secret-key"
    assert "OTHER_VAR=123" in env_file.read_text(encoding="utf-8")

    clear_saved_api_key(env_file)
    assert load_saved_api_key(env_file) == ""
    assert env_file.exists()
    assert env_file.read_text(encoding="utf-8").strip() == "OTHER_VAR=123"

    env_only_key = tmp_path / ".env.only"
    save_api_key_to_env('"quoted-key"', env_only_key)
    assert load_saved_api_key(env_only_key) == "quoted-key"
    clear_saved_api_key(env_only_key)
    assert not env_only_key.exists()


def test_find_latest_downloaded_video(tmp_path: Path):
    assert find_latest_downloaded_video(tmp_path / "missing") is None

    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    assert find_latest_downloaded_video(empty_dir) is None

    (empty_dir / "notes.txt").write_text("ignore", encoding="utf-8")
    older = empty_dir / "old.mp4"
    newer = empty_dir / "new.webm"
    older.write_bytes(b"old")
    newer.write_bytes(b"new")
    os.utime(older, (1000, 1000))
    os.utime(newer, (2000, 2000))

    assert find_latest_downloaded_video(empty_dir) == newer


def test_format_file_age(tmp_path: Path):
    f = tmp_path / "clip.mp4"
    f.write_bytes(b"x")
    os.utime(f, (1000, 1000))

    assert format_file_age(f, now=1030) == "30 秒前"
    assert format_file_age(f, now=1300) == "5 分鐘前"
    assert format_file_age(f, now=1000 + 7200) == "2 小時前"
    assert format_file_age(f, now=1000 + 86400 * 3) == "3 天前"
    assert format_file_age(tmp_path / "nope.mp4") == ""


def test_extract_shot_number():
    assert extract_shot_number("shot_01.mp4") == 1
    assert extract_shot_number("SHOT-12_final.mov") == 12
    assert extract_shot_number("scene_s03_take2.mp4") == 3
    assert extract_shot_number("05_kitchen.webm") == 5
    assert extract_shot_number("render_1080p_abcd1234.mp4") is None


def test_safe_unlink_file(tmp_path: Path):
    f1 = tmp_path / "a.mp4"
    f2 = tmp_path / "b.mp4"
    f1.write_bytes(b"1")
    f2.write_bytes(b"2")

    assert safe_unlink_file(f1, keep_path=f1) is False
    assert f1.exists()

    assert safe_unlink_file(f1, keep_path=f2) is True
    assert not f1.exists()
    assert safe_unlink_file("") is False


def test_format_file_size():
    assert format_file_size(512) == "512 B"
    assert format_file_size(2048) == "2.0 KB"
    assert format_file_size(5 * 1024 * 1024) == "5.0 MB"
    assert format_file_size(2 * 1024 * 1024 * 1024) == "2.00 GB"


def test_scan_video_candidates_filters_and_handles_oserror(tmp_path: Path, monkeypatch):
    missing_items, missing_warns = scan_video_candidates(tmp_path / "nope")
    assert missing_items == []
    assert missing_warns == []

    dl_dir = tmp_path / "Downloads"
    dl_dir.mkdir()
    (dl_dir / "subdir").mkdir()
    (dl_dir / "downloading.mp4.crdownload").write_bytes(b"abc")
    (dl_dir / "partial.part").write_bytes(b"abc")
    (dl_dir / "temp.tmp").write_bytes(b"abc")
    (dl_dir / "empty.mp4").write_bytes(b"")
    (dl_dir / "notes.txt").write_text("hello", encoding="utf-8")

    too_old = dl_dir / "old_clip.mp4"
    too_old.write_bytes(b"old")
    os.utime(too_old, (1000, 1000))

    c1 = dl_dir / "z_random.mp4"
    c2 = dl_dir / "a_random.mov"
    c3 = dl_dir / "locked.webm"
    c1.write_bytes(b"1111")
    c2.write_bytes(b"22222")
    c3.write_bytes(b"333333")
    os.utime(c1, (9000, 9000))
    os.utime(c2, (9500, 9500))
    os.utime(c3, (9600, 9600))

    orig_stat = Path.stat

    def flaky_stat(self: Path, *args, **kwargs):
        if self.name == "locked.webm":
            raise PermissionError("locked by antivirus")
        return orig_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", flaky_stat)

    items, warns = scan_video_candidates(
        dl_dir,
        source="downloads",
        max_age_seconds=7200.0,
        max_count=20,
        now=10000.0,
    )
    assert [i.name for i in items] == ["z_random.mp4", "a_random.mov"]
    assert len(warns) == 1
    assert "locked.webm" in warns[0]

    # Exclude fingerprint hides c1; max_count=1 keeps only newest (c2)
    items_filtered, _ = scan_video_candidates(
        dl_dir,
        source="downloads",
        max_age_seconds=None,
        max_count=1,
        now=10000.0,
        exclude_fingerprints={items[0].fingerprint},
    )
    assert [i.name for i in items_filtered] == ["a_random.mov"]


def test_plan_batch_video_matches_two_stage_mixed_and_boundaries():
    shots = [
        {"id": 101, "order_index": 1, "clip_path": ""},
        {"id": 102, "order_index": 2, "clip_path": "/existing/shot_002.mp4"},
        {"id": 103, "order_index": 3, "clip_path": ""},
        {"id": 104, "order_index": 4, "clip_path": ""},
        {"id": 105, "order_index": 5, "clip_path": ""},
        {"id": 106, "order_index": 6, "clip_path": ""},
    ]
    # 2 explicit (shot_04 newest mtime, shot_01 middle) + 3 random names (oldest..newest)
    cands = [
        ScannedVideoFile("flow_uuid_b.mp4", Path("b.mp4"), 100, 1000),
        ScannedVideoFile("shot_04_final.mp4", Path("s4.mp4"), 100, 5000),
        ScannedVideoFile("flow_uuid_a.mp4", Path("a.mp4"), 100, 1000),  # same mtime as b -> a before b
        ScannedVideoFile("shot_01.mov", Path("s1.mov"), 100, 3000),
        ScannedVideoFile("jimeng_xyz.webm", Path("j.webm"), 100, 2000),
    ]

    items = plan_batch_video_matches(cands, shots)
    by_name = {m.candidate.name: m for m in items}

    # Explicit matches ignore mtime and claim shots 1 and 4
    assert by_name["shot_01.mov"].target_order_index == 1
    assert by_name["shot_01.mov"].match_source == "explicit"
    assert by_name["shot_04_final.mp4"].target_order_index == 4
    assert by_name["shot_04_final.mp4"].match_source == "explicit"

    # Random names fill pending & unclaimed shots [3, 5, 6] (skipping 2 which has clip, and 1, 4)
    # Same mtime_ns=1000 -> flow_uuid_a before flow_uuid_b
    assert by_name["flow_uuid_a.mp4"].target_order_index == 3
    assert by_name["flow_uuid_a.mp4"].match_source == "mtime_queue"
    assert by_name["flow_uuid_b.mp4"].target_order_index == 5
    assert by_name["flow_uuid_b.mp4"].match_source == "mtime_queue"
    assert by_name["jimeng_xyz.webm"].target_order_index == 6
    assert by_name["jimeng_xyz.webm"].match_source == "mtime_queue"
    assert all(not m.will_overwrite and not m.has_conflict for m in items)


def test_plan_batch_video_matches_overflow_conflict_and_overwrite():
    shots = [
        {"id": 1, "order_index": 1, "clip_path": ""},
        {"id": 2, "order_index": 2, "clip_path": "/clips/shot_002.mp4"},
    ]
    cands = [
        ScannedVideoFile("shot_02_take1.mp4", Path("t1.mp4"), 10, 100),
        ScannedVideoFile("shot_02_take2.mp4", Path("t2.mp4"), 10, 200),
        ScannedVideoFile("rand_1.mp4", Path("r1.mp4"), 10, 300),
        ScannedVideoFile("rand_2.mp4", Path("r2.mp4"), 10, 400),
    ]
    items = plan_batch_video_matches(cands, shots)
    by_name = {m.candidate.name: m for m in items}

    assert by_name["shot_02_take1.mp4"].target_order_index == 2
    assert by_name["shot_02_take1.mp4"].will_overwrite is True
    assert by_name["shot_02_take1.mp4"].has_conflict is True
    assert by_name["shot_02_take2.mp4"].has_conflict is True

    assert by_name["rand_1.mp4"].target_order_index == 1
    assert by_name["rand_1.mp4"].match_source == "mtime_queue"

    assert by_name["rand_2.mp4"].target_order_index is None
    assert by_name["rand_2.mp4"].match_source == "overflow"
    assert "未配對" in by_name["rand_2.mp4"].reason

    assert detect_duplicate_target_orders([("a", 1), ("b", 1), ("c", None), ("d", None)]) == {1}
