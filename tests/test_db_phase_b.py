"""SQLite persistence tests for Stage 4 Phase B (isolated via tmp_path, never touches studio.db)."""

from pathlib import Path

import db


def _setup_isolated_db(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test_studio.db")
    monkeypatch.setattr(db, "CHAR_DIR", tmp_path / "assets" / "characters")
    monkeypatch.setattr(db, "PROJ_DIR", tmp_path / "projects")
    db.CHAR_DIR.mkdir(parents=True, exist_ok=True)
    db.PROJ_DIR.mkdir(parents=True, exist_ok=True)
    db.init_db()


def test_copy_characters_preserves_voice_profile_and_shot_dialogue_mode(tmp_path: Path, monkeypatch):
    _setup_isolated_db(tmp_path, monkeypatch)

    p1 = db.add_project("EP01", "Anime", "Story 1")
    p2 = db.add_project("EP02", "Anime", "Story 2")

    cid = db.add_character(
        name="阿傑",
        visual_anchor="tired Taiwanese office worker",
        visual_anchor_zh="疲憊台灣上班族",
        asset_type="character",
        en_alias="tired office worker",
        short_anchor="messy black hair, blue shirt",
        voice_profile="hoarse, exhausted gravelly voice",
        project_id=p1,
    )

    chars_p1 = db.list_characters(project_id=p1)
    assert len(chars_p1) == 1
    assert chars_p1[0]["voice_profile"] == "hoarse, exhausted gravelly voice"

    # Update voice_profile via update_character (_CHARACTER_ALLOWED_COLS check)
    db.update_character(cid, voice_profile="low, weary baritone voice")
    assert db.list_characters(project_id=p1)[0]["voice_profile"] == "low, weary baritone voice"

    # Cross-project copy MUST preserve voice_profile
    res = db.copy_characters_to_project([cid], target_project_id=p2)
    assert res["copied"] == ["阿傑"]
    chars_p2 = db.list_characters(project_id=p2)
    assert len(chars_p2) == 1
    assert chars_p2[0]["voice_profile"] == "low, weary baritone voice"

    # Shot dialogue_mode persistence across add_single_shot, update_shot, replace_project_shots
    sid = db.add_single_shot(p2, dialogue="測試", dialogue_mode="off_screen")
    assert db.get_shot(sid)["dialogue_mode"] == "off_screen"

    db.update_shot(sid, dialogue_mode="mute")
    assert db.get_shot(sid)["dialogue_mode"] == "mute"

    db.replace_project_shots(
        p2,
        [{"action_prompt": "test", "dialogue": "你好", "dialogue_mode": "on_screen"}],
    )
    shots_p2 = db.list_shots(p2)
    assert len(shots_p2) == 1
    assert shots_p2[0]["dialogue_mode"] == "on_screen"
