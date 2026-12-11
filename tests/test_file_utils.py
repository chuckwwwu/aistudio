"""Unit tests for core.file_utils."""

import os
from pathlib import Path

from core.file_utils import (
    clear_saved_api_key,
    extract_shot_number,
    find_latest_downloaded_video,
    format_file_age,
    load_saved_api_key,
    safe_unlink_file,
    save_api_key_to_env,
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
