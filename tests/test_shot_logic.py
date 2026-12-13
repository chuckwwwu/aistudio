"""Unit tests for core.shot_logic (mocked DB, physical file cleanup verification)."""

import os
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from core.file_utils import ScannedVideoFile, scan_video_candidates
from core.shot_logic import (
    commit_batch_clip_imports,
    delete_shot_clip,
    delete_shot_keyframe,
    delete_shot_voice,
    delete_shot_with_files,
    get_imported_downloads_path,
    get_project_inbox_dir,
    load_imported_download_fingerprints,
    persist_project_media_file,
    save_shot_clip,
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


def test_save_shot_clip_overwrites_different_ext_and_refreshes_mtime(tmp_path: Path):
    mock_db = MagicMock()
    mock_db.PROJ_DIR = tmp_path

    clips_dir = tmp_path / "proj_1" / "clips"
    clips_dir.mkdir(parents=True)
    old_mov = clips_dir / "shot_001_id10.mov"
    old_mov.write_bytes(b"old-mov-data")

    src_mp4 = tmp_path / "downloads" / "flow_new.mp4"
    src_mp4.parent.mkdir()
    src_mp4.write_bytes(b"new-mp4-data")
    # Set very old source mtime to verify copyfile + utime refreshes dest mtime
    os.utime(src_mp4, (1_000_000, 1_000_000))
    old_src_mtime_ns = src_mp4.stat().st_mtime_ns

    shot = {"id": 10, "order_index": 1, "clip_path": str(old_mov)}
    dest = save_shot_clip(mock_db, 1, shot, src_mp4.name, source_path=src_mp4)

    assert dest == clips_dir / "shot_001_id10.mp4"
    assert dest.read_bytes() == b"new-mp4-data"
    assert not old_mov.exists()
    assert dest.stat().st_mtime_ns > old_src_mtime_ns
    mock_db.update_shot.assert_called_once_with(10, clip_path=str(dest))


def test_commit_batch_clip_imports_downloads_and_inbox_lifecycle(tmp_path: Path):
    mock_db = MagicMock()
    mock_db.PROJ_DIR = tmp_path / "projects"

    dl_dir = tmp_path / "Downloads"
    dl_dir.mkdir()
    dl_file = dl_dir / "random_flow_abc.mp4"
    dl_file.write_bytes(b"dl-video")
    dl_stat = dl_file.stat()

    inbox_dir = get_project_inbox_dir(mock_db, 3)
    inbox_dir.mkdir(parents=True)
    in_file = inbox_dir / "jimeng_clip.webm"
    in_file.write_bytes(b"inbox-video")
    in_stat = in_file.stat()
    # Pre-create collision file in _imported/ to test collision-safe renaming
    imported_dir = inbox_dir / "_imported"
    imported_dir.mkdir()
    (imported_dir / "jimeng_clip.webm").write_bytes(b"earlier")

    cand_dl = ScannedVideoFile("random_flow_abc.mp4", dl_file, dl_stat.st_size, dl_stat.st_mtime_ns, "downloads")
    cand_in = ScannedVideoFile("jimeng_clip.webm", in_file, in_stat.st_size, in_stat.st_mtime_ns, "inbox")
    cand_up = ScannedVideoFile("upload.mov", None, 4, 0, "upload", payload=b"up-v")

    s1 = {"id": 11, "order_index": 1, "clip_path": ""}
    s2 = {"id": 12, "order_index": 2, "clip_path": ""}
    s3 = {"id": 13, "order_index": 3, "clip_path": ""}

    res = commit_batch_clip_imports(mock_db, 3, [(cand_dl, s1), (cand_in, s2), (cand_up, s3)])

    assert res["imported_count"] == 3
    assert res["imported_shot_ids"] == [11, 12, 13]
    assert res["errors"] == []

    # Downloads source kept untouched, fingerprint persisted, next scan hides it
    assert dl_file.exists()
    fps = load_imported_download_fingerprints(mock_db, 3)
    assert cand_dl.fingerprint in fps
    dl_after, _ = scan_video_candidates(dl_dir, source="downloads", max_age_seconds=None, exclude_fingerprints=fps)
    assert dl_after == []

    # Inbox source moved to _imported/jimeng_clip_1.webm, next scan hides it
    assert not in_file.exists()
    assert (imported_dir / "jimeng_clip_1.webm").exists()
    in_after, _ = scan_video_candidates(inbox_dir, source="inbox", max_age_seconds=None)
    assert in_after == []


def test_commit_batch_clip_imports_validation_and_error_handling(tmp_path: Path):
    mock_db = MagicMock()
    mock_db.PROJ_DIR = tmp_path / "projects"

    # Corrupt imported_downloads.json degrades safely
    fp_path = get_imported_downloads_path(mock_db, 9)
    fp_path.parent.mkdir(parents=True)
    fp_path.write_text("{corrupt json", encoding="utf-8")
    assert load_imported_download_fingerprints(mock_db, 9) == set()

    # Duplicate targets raise ValueError
    c1 = ScannedVideoFile("a.mp4", None, 1, 1, "upload", payload=b"1")
    c2 = ScannedVideoFile("b.mp4", None, 1, 2, "upload", payload=b"2")
    s1 = {"id": 21, "order_index": 1, "clip_path": ""}
    with pytest.raises(ValueError, match="同一鏡號"):
        commit_batch_clip_imports(mock_db, 9, [(c1, s1), (c2, s1)])

    # Missing source file degrades to per-item error without crashing
    missing_cand = ScannedVideoFile("missing.mp4", tmp_path / "nope.mp4", 10, 1, "downloads")
    res = commit_batch_clip_imports(mock_db, 9, [(missing_cand, s1)])
    assert res["imported_count"] == 0
    assert len(res["errors"]) == 1


def test_continuity_and_batch_generate_missing_keyframes(tmp_path: Path):
    from unittest.mock import MagicMock
    from core.protocols import AIEngineProtocol, DBProtocol, VideoEngineProtocol
    from core.shot_logic import (
        batch_generate_missing_keyframes,
        resolve_continuity_ref_image,
        should_default_scene_continuity,
    )

    kf_dir = tmp_path / "keyframes"
    kf_dir.mkdir()
    existing_kf = kf_dir / "shot_001_id1.png"
    existing_kf.write_bytes(b"kf1")
    prev_clip = tmp_path / "clip1.mp4"
    prev_clip.write_bytes(b"mp4")

    s1 = {"id": 1, "order_index": 1, "scene_id": "S01", "keyframe_path": str(existing_kf), "clip_path": "", "character_ids": []}
    s2 = {"id": 2, "order_index": 2, "scene_id": "S01", "keyframe_path": "", "clip_path": "", "character_ids": []}
    s3 = {"id": 3, "order_index": 3, "scene_id": "S01", "keyframe_path": "", "clip_path": "", "character_ids": []}
    s4 = {"id": 4, "order_index": 4, "scene_id": "S02", "keyframe_path": "", "clip_path": "", "character_ids": []}

    assert should_default_scene_continuity(s2, s1) is True
    assert should_default_scene_continuity(s4, s1) is False
    assert should_default_scene_continuity(s2, None) is False

    # resolve_continuity_ref_image: clip extraction preferred, falls back to keyframe_path on error
    mock_ve = MagicMock(spec=VideoEngineProtocol)
    def _fake_extract(video_path, output_image_path, **kwargs):
        output_image_path.write_bytes(b"last_frame")
        return output_image_path
    mock_ve.extract_last_frame.side_effect = _fake_extract
    s1_with_clip = dict(s1, clip_path=str(prev_clip))
    cont_img = resolve_continuity_ref_image(s1_with_clip, kf_dir, video_engine=mock_ve)
    assert cont_img is not None and Path(cont_img).name == "_cont_prev_1.jpg"

    mock_ve_fail = MagicMock(spec=VideoEngineProtocol)
    mock_ve_fail.extract_last_frame.side_effect = RuntimeError("ffmpeg err")
    assert resolve_continuity_ref_image(s1_with_clip, kf_dir / "sub", video_engine=mock_ve_fail) == str(existing_kf)

    # batch_generate_missing_keyframes: skips s1, generates s2 (with continuity from s1), fails s3, generates s4 (no continuity across scenes)
    mock_db = MagicMock(spec=DBProtocol)
    mock_ai = MagicMock(spec=AIEngineProtocol)
    mock_ai.build_platform_prompt.return_value = "keyframe prompt"
    recorded_conts: list[str | None] = []

    def _fake_gen(api_key, image_model, prompt_text, ref_image_paths, aspect_ratio, output_path, continuity_ref_path=None):
        recorded_conts.append(continuity_ref_path)
        if output_path.name.endswith("id3.png"):
            raise RuntimeError("quota exceeded")
        output_path.write_bytes(b"new_kf")
        return output_path

    mock_ai.generate_keyframe_image.side_effect = _fake_gen
    progress_calls: list[tuple[int, int]] = []

    res = batch_generate_missing_keyframes(
        db=mock_db,
        ai_engine=mock_ai,
        video_engine=mock_ve,
        shots=[s1, s2, s3, s4],
        char_map={},
        kf_dir=kf_dir,
        api_key="k",
        image_model="m",
        style_prompt="Anime",
        scene_filter="__ALL__",
        use_scene_continuity=True,
        progress_cb=lambda d, t, msg: progress_calls.append((d, t)),
    )
    assert res["skipped_count"] == 1
    assert res["generated_shot_ids"] == [2, 4]
    assert res["failed_count"] == 1
    assert len(res["errors"]) == 1
    assert recorded_conts == [str(existing_kf), str(kf_dir / "shot_002_id2.png"), None]
    assert progress_calls[-1] == (3, 3)


def test_continuity_ref_preview_resolution_and_mtime_cache(tmp_path: Path):
    """Verify continuity ref resolution across clip/keyframe/empty states and mtime cache invalidation."""
    from core.protocols import VideoEngineProtocol
    from core.shot_logic import resolve_continuity_ref_image, should_default_scene_continuity
    from core.storyboard_params import prioritize_keyframe_refs

    kf_dir = tmp_path / "keyframes"
    kf_dir.mkdir()
    prev_kf = kf_dir / "shot_001_id1.png"
    prev_kf.write_bytes(b"prev-kf")
    prev_clip = tmp_path / "shot_001_id1.mp4"
    prev_clip.write_bytes(b"prev-mp4-v1")

    extract_payload = b"tail-frame-v1"
    mock_ve = MagicMock(spec=VideoEngineProtocol)

    def _fake_extract(video_path, output_image_path, **kwargs):
        output_image_path.write_bytes(extract_payload)
        return output_image_path

    mock_ve.extract_last_frame.side_effect = _fake_extract

    # 1a. Prev shot with both clip and keyframe -> extracts _cont_prev_{id}.jpg and matches prioritize_keyframe_refs
    prev_with_both = {
        "id": 1,
        "order_index": 1,
        "scene_id": "S01",
        "keyframe_path": str(prev_kf),
        "clip_path": str(prev_clip),
    }
    cur_shot = {"id": 2, "order_index": 2, "scene_id": "S01", "character_ids": []}
    res_both = resolve_continuity_ref_image(prev_with_both, kf_dir, video_engine=mock_ve, default_tail_cut=0.2)
    expected_cache = kf_dir / "_cont_prev_1.jpg"
    assert res_both == str(expected_cache)
    assert expected_cache.read_bytes() == b"tail-frame-v1"
    assert mock_ve.extract_last_frame.call_count == 1

    plan = prioritize_keyframe_refs(cur_shot, {}, max_refs=4, check_exists=True, continuity_ref_path=res_both)
    assert plan["continuity_ref_path"] == str(expected_cache)

    # 4a. Rerun cache hit: repeating without clip update must not re-run extract_last_frame
    res_cached = resolve_continuity_ref_image(prev_with_both, kf_dir, video_engine=mock_ve, default_tail_cut=0.2)
    assert res_cached == str(expected_cache)
    assert mock_ve.extract_last_frame.call_count == 1

    # 4b. Clip updated (newer mtime_ns) -> re-extracts and updates cached tail frame
    extract_payload = b"tail-frame-v2"
    prev_clip.write_bytes(b"prev-mp4-v2")
    newer_ns = expected_cache.stat().st_mtime_ns + 2_000_000_000
    os.utime(prev_clip, ns=(newer_ns, newer_ns))
    res_updated = resolve_continuity_ref_image(prev_with_both, kf_dir, video_engine=mock_ve, default_tail_cut=0.2)
    assert res_updated == str(expected_cache)
    assert mock_ve.extract_last_frame.call_count == 2
    assert expected_cache.read_bytes() == b"tail-frame-v2"

    # 1b. Prev shot with clip ONLY (no keyframe) -> returns extracted jpg, never .mp4
    mock_ve_clip_only = MagicMock(spec=VideoEngineProtocol)
    mock_ve_clip_only.extract_last_frame.side_effect = _fake_extract
    prev_clip_only = {
        "id": 10,
        "order_index": 10,
        "scene_id": "S01",
        "keyframe_path": "",
        "clip_path": str(prev_clip),
    }
    res_clip_only = resolve_continuity_ref_image(prev_clip_only, kf_dir, video_engine=mock_ve_clip_only)
    assert res_clip_only == str(kf_dir / "_cont_prev_10.jpg")
    assert not res_clip_only.endswith(".mp4")

    # 2. Prev shot with keyframe ONLY (no clip) -> returns keyframe_path without calling extract_last_frame
    mock_ve_unused = MagicMock(spec=VideoEngineProtocol)
    prev_kf_only = {
        "id": 11,
        "order_index": 11,
        "scene_id": "S01",
        "keyframe_path": str(prev_kf),
        "clip_path": "",
    }
    assert resolve_continuity_ref_image(prev_kf_only, kf_dir, video_engine=mock_ve_unused) == str(prev_kf)
    assert mock_ve_unused.extract_last_frame.call_count == 0

    # 3. Prev shot with neither clip nor keyframe (or None) -> disabled and returns None without error
    prev_empty = {
        "id": 12,
        "order_index": 12,
        "scene_id": "S01",
        "keyframe_path": str(tmp_path / "missing.png"),
        "clip_path": "",
    }
    assert should_default_scene_continuity(cur_shot, prev_empty) is False
    assert should_default_scene_continuity(cur_shot, None) is False
    assert resolve_continuity_ref_image(prev_empty, kf_dir, video_engine=mock_ve_unused) is None
    assert resolve_continuity_ref_image(None, kf_dir, video_engine=mock_ve_unused) is None
    assert mock_ve_unused.extract_last_frame.call_count == 0


def test_sync_continuity_checkbox_state_transitions_and_manual_override():
    """Verify checkbox default syncs when prev shot gains visuals while preserving manual overrides."""
    from core.shot_logic import sync_continuity_checkbox_state

    # 1. Initial render with no prev visual -> False; then prev gains visual in same scene -> True
    state: dict[str, object] = {}
    key = sync_continuity_checkbox_state(state, shot_id=5, has_prev_visual=False, default_enabled=False)
    assert key == "kf_cont_5"
    assert state[key] is False

    sync_continuity_checkbox_state(state, shot_id=5, has_prev_visual=True, default_enabled=True)
    assert state[key] is True

    # 2. User manually unchecks -> subsequent reruns (e.g. keyframe -> clip) preserve False
    state[key] = False
    sync_continuity_checkbox_state(state, shot_id=5, has_prev_visual=True, default_enabled=True)
    assert state[key] is False

    # 3. Different scene (has_prev_visual=True, default_enabled=False): initializes False, manual True preserved
    diff_state: dict[str, object] = {}
    diff_key = sync_continuity_checkbox_state(diff_state, shot_id=6, has_prev_visual=True, default_enabled=False)
    assert diff_state[diff_key] is False
    diff_state[diff_key] = True
    sync_continuity_checkbox_state(diff_state, shot_id=6, has_prev_visual=True, default_enabled=False)
    assert diff_state[diff_key] is True
    # When prev visual disappears, disabled checkbox resets to False
    sync_continuity_checkbox_state(diff_state, shot_id=6, has_prev_visual=False, default_enabled=False)
    assert diff_state[diff_key] is False

    # 4. Trade-off: prev visual deleted then recreated resets manual uncheck back to default True
    sync_continuity_checkbox_state(state, shot_id=5, has_prev_visual=False, default_enabled=False)
    assert state[key] is False
    sync_continuity_checkbox_state(state, shot_id=5, has_prev_visual=True, default_enabled=True)
    assert state[key] is True

    # 5. Fresh mount with prev visual present -> initializes True; legacy state without default_sig_key syncs
    fresh_state: dict[str, object] = {}
    fresh_key = sync_continuity_checkbox_state(fresh_state, shot_id=7, has_prev_visual=True, default_enabled=True)
    assert fresh_state[fresh_key] is True

    legacy_state: dict[str, object] = {"kf_cont_8": False}
    legacy_key = sync_continuity_checkbox_state(legacy_state, shot_id=8, has_prev_visual=True, default_enabled=True)
    assert legacy_state[legacy_key] is True
