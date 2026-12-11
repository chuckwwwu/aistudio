"""Unit tests for core.shot_logic (mocked DB, physical file cleanup verification)."""

from pathlib import Path
from unittest.mock import MagicMock

from core.shot_logic import (
    delete_shot_clip,
    delete_shot_keyframe,
    delete_shot_voice,
    delete_shot_with_files,
    persist_project_media_file,
)


def test_delete_shot_with_files_cleans_db_and_physical_files(tmp_path: Path):
    clip = tmp_path / "shot_01.mp4"
    kf = tmp_path / "shot_01.png"
    voice = tmp_path / "voice_01.mp3"
    clip.write_bytes(b"video")
    kf.write_bytes(b"image")
    voice.write_bytes(b"audio")

    mock_db = MagicMock()
    mock_db.get_shot.return_value = {
        "id": 42,
        "clip_path": str(clip),
        "keyframe_path": str(kf),
        "voice_path": str(voice),
    }

    result = delete_shot_with_files(mock_db, 42)

    assert result["deleted"] is True
    assert len(result["removed_files"]) == 3
    assert not clip.exists()
    assert not kf.exists()
    assert not voice.exists()
    mock_db.get_shot.assert_called_once_with(42)
    mock_db.delete_shot.assert_called_once_with(42)


def test_delete_shot_with_files_handles_missing_shot():
    mock_db = MagicMock()
    mock_db.get_shot.return_value = None

    result = delete_shot_with_files(mock_db, 999)

    assert result == {"deleted": False, "removed_files": []}
    mock_db.delete_shot.assert_not_called()


def test_delete_shot_with_files_ignores_nonexistent_paths(tmp_path: Path):
    mock_db = MagicMock()
    mock_db.get_shot.return_value = {
        "id": 7,
        "clip_path": str(tmp_path / "missing.mp4"),
        "keyframe_path": "",
        "voice_path": None,
    }

    result = delete_shot_with_files(mock_db, 7)

    assert result["deleted"] is True
    assert result["removed_files"] == []
    mock_db.delete_shot.assert_called_once_with(7)


def test_delete_shot_media_helpers(tmp_path: Path):
    kf = tmp_path / "kf.png"
    voice = tmp_path / "v.mp3"
    clip = tmp_path / "c.mp4"
    kf.write_bytes(b"1")
    voice.write_bytes(b"2")
    clip.write_bytes(b"3")

    mock_db = MagicMock()

    assert delete_shot_keyframe(mock_db, 1, str(kf)) is True
    assert not kf.exists()
    mock_db.update_shot.assert_called_with(1, keyframe_path="")

    assert delete_shot_voice(mock_db, 2, str(voice)) is True
    assert not voice.exists()
    mock_db.update_shot.assert_called_with(2, voice_path="")

    assert delete_shot_clip(mock_db, 3, str(clip)) is True
    assert not clip.exists()
    mock_db.update_shot.assert_called_with(3, clip_path="", trim_start=0.0, trim_end=0.0)


def test_persist_project_media_file(tmp_path: Path):
    mock_db = MagicMock()
    mock_db.PROJ_DIR = tmp_path

    dest = persist_project_media_file(
        db=mock_db,
        proj_id=5,
        field_name="bgm_path",
        filename="track.mp3",
        data=b"mp3data",
    )

    assert dest == tmp_path / "proj_5" / "media" / "bgm_path.mp3"
    assert dest.read_bytes() == b"mp3data"
    mock_db.update_project.assert_called_once_with(5, bgm_path=str(dest))
