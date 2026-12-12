"""Unit tests for expanded core/ logic using in-memory FakeDB & MagicMock(spec=Protocol)."""

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

from core.file_utils import match_batch_video_files
from core.protocols import AIEngineProtocol, DBProtocol
from core.shot_logic import delete_shot_with_files
from core.storyboard_params import (
    build_duration_hints,
    compute_partial_scene_shot_default,
    compute_recommended_shots_for_preset,
    prioritize_keyframe_refs,
    resolve_asset_selection,
    resolve_shot_dialogue_mode,
)
from core.subtitle_params import (
    build_dialogue_hints,
    collect_used_character_names,
    default_subtitle_layout,
    parse_dialogue_beats,
    parse_timecode_range,
    resolve_shot_subtitle_entries,
    should_burn_subtitles,
)


class FakeDB:
    """Lightweight in-memory DBProtocol implementation for unit tests (never touches studio.db)."""

    def __init__(self, proj_dir: Path) -> None:
        self.PROJ_DIR = proj_dir
        self._chars: dict[int, dict[str, Any]] = {}
        self._projects: dict[int, dict[str, Any]] = {}
        self._shots: dict[int, dict[str, Any]] = {}
        self._seq = 0

    def _next_id(self) -> int:
        self._seq += 1
        return self._seq

    def init_db(self) -> None:
        return None

    def get_asset_dir(self, char_id: int, project_id: int | None = None) -> Path:
        base = self.PROJ_DIR / f"proj_{project_id}" / "assets" if project_id else self.PROJ_DIR / "assets"
        return base / str(char_id)

    def add_character(
        self,
        name: str,
        visual_anchor: str,
        visual_anchor_zh: str = "",
        asset_type: str = "character",
        en_alias: str = "",
        short_anchor: str = "",
        voice_profile: str = "",
        project_id: int | None = None,
    ) -> int:
        cid = self._next_id()
        self._chars[cid] = {
            "id": cid,
            "name": name,
            "visual_anchor": visual_anchor,
            "visual_anchor_zh": visual_anchor_zh,
            "asset_type": asset_type,
            "en_alias": en_alias,
            "short_anchor": short_anchor,
            "voice_profile": voice_profile,
            "project_id": project_id,
            "ref_images": [],
        }
        return cid

    def update_character(self, char_id: int, **kwargs: Any) -> None:
        if char_id in self._chars:
            self._chars[char_id].update(kwargs)

    def update_character_images(self, char_id: int, image_paths: list[str]) -> None:
        if char_id in self._chars:
            self._chars[char_id]["ref_images"] = list(image_paths)

    def list_characters(
        self,
        project_id: int | None = None,
        include_global: bool = False,
    ) -> list[dict[str, Any]]:
        return list(self._chars.values())

    def copy_characters_to_project(
        self,
        char_ids: list[int],
        target_project_id: int,
        skip_same_name: bool = True,
    ) -> dict[str, list[str]]:
        return {"copied": [], "skipped": []}

    def delete_character(self, char_id: int) -> None:
        self._chars.pop(char_id, None)

    def add_project(
        self,
        title: str,
        style_prompt: str,
        story_text: str,
        aspect_ratio: str = "16:9",
        default_tail_cut: float = 0.0,
    ) -> int:
        pid = self._next_id()
        self._projects[pid] = {
            "id": pid,
            "title": title,
            "style_prompt": style_prompt,
            "story_text": story_text,
            "aspect_ratio": aspect_ratio,
            "default_tail_cut": default_tail_cut,
        }
        return pid

    def list_projects(self) -> list[dict[str, Any]]:
        return list(self._projects.values())

    def get_project(self, proj_id: int) -> dict[str, Any] | None:
        return self._projects.get(proj_id)

    def update_project(self, proj_id: int, **kwargs: Any) -> None:
        if proj_id in self._projects:
            self._projects[proj_id].update(kwargs)

    def delete_project(self, proj_id: int, remove_files: bool = True) -> None:
        self._projects.pop(proj_id, None)

    def count_project_clips(self, proj_id: int) -> int:
        return sum(
            1 for s in self._shots.values()
            if s.get("project_id") == proj_id and s.get("clip_path")
        )

    def replace_project_shots(self, proj_id: int, shots: list[dict[str, Any]]) -> None:
        self._shots = {k: v for k, v in self._shots.items() if v.get("project_id") != proj_id}
        for idx, s in enumerate(shots, start=1):
            sid = self._next_id()
            self._shots[sid] = {"id": sid, "project_id": proj_id, "order_index": idx, **s}

    def replace_scene_shots(
        self,
        proj_id: int,
        scene_id: str,
        new_shots: list[dict[str, Any]],
    ) -> None:
        return None

    def add_single_shot(
        self,
        proj_id: int,
        order_index: int | None = None,
        **kwargs: Any,
    ) -> int:
        sid = self._next_id()
        self._shots[sid] = {
            "id": sid,
            "project_id": proj_id,
            "order_index": order_index or 1,
            **kwargs,
        }
        return sid

    def delete_shot(self, shot_id: int) -> None:
        self._shots.pop(shot_id, None)

    def move_shot(self, shot_id: int, direction: int) -> bool:
        return False

    def batch_assign_location_by_scene(
        self,
        proj_id: int,
        scene_id: str,
        location_id: int | None,
    ) -> int:
        return 0

    def get_shot(self, shot_id: int) -> dict[str, Any] | None:
        return self._shots.get(shot_id)

    def get_previous_shot(self, proj_id: int, order_index: int) -> dict[str, Any] | None:
        return None

    def list_shots(self, proj_id: int) -> list[dict[str, Any]]:
        return sorted(
            [s for s in self._shots.values() if s.get("project_id") == proj_id],
            key=lambda s: s["order_index"],
        )

    def update_shot(self, shot_id: int, **kwargs: Any) -> None:
        if shot_id in self._shots:
            self._shots[shot_id].update(kwargs)


def test_fake_db_satisfies_protocol_and_delete_shot_cleans_files(tmp_path: Path):
    fake_db = FakeDB(proj_dir=tmp_path)
    assert isinstance(fake_db, DBProtocol)

    pid = fake_db.add_project("EP01", "Anime", "Story")
    clip = tmp_path / "shot_01.mp4"
    kf = tmp_path / "shot_01.png"
    voice = tmp_path / "shot_01.mp3"
    clip.write_bytes(b"v")
    kf.write_bytes(b"i")
    voice.write_bytes(b"a")

    sid = fake_db.add_single_shot(
        pid,
        order_index=1,
        clip_path=str(clip),
        keyframe_path=str(kf),
        voice_path=str(voice),
    )

    res = delete_shot_with_files(fake_db, sid)

    assert res["deleted"] is True
    assert len(res["removed_files"]) == 3
    assert fake_db.get_shot(sid) is None
    assert not clip.exists()
    assert not kf.exists()
    assert not voice.exists()


def test_compute_recommended_shots_for_preset_with_mock_ai():
    mock_ai = MagicMock(spec=AIEngineProtocol)
    assert isinstance(mock_ai, AIEngineProtocol)

    preset_cfg = {"label": "Veo 3.1", "target_sec": 8, "hint": "6~8s pack"}
    mock_ai.get_clip_duration_preset.return_value = preset_cfg
    mock_ai.estimate_recommended_shots.return_value = 9

    cfg, rec = compute_recommended_shots_for_preset(mock_ai, "一段測試劇本", "veo_8s")

    assert cfg == preset_cfg
    assert rec == 9
    mock_ai.get_clip_duration_preset.assert_called_once_with("veo_8s")
    mock_ai.estimate_recommended_shots.assert_called_once_with("一段測試劇本", target_clip_sec=8)


def test_resolve_asset_selection_and_partial_default():
    chars = [
        {"id": 1, "name": "客廳", "asset_type": "location"},
        {"id": 2, "name": "阿傑", "asset_type": "character"},
        {"id": 3, "name": "咖啡杯", "asset_type": "prop"},
    ]
    all_sel = resolve_asset_selection(chars, [])
    assert all_sel["loc_opts"] == ["1: 客廳"]
    assert all_sel["default_loc_opts"] == ["1: 客廳"]
    assert all_sel["default_actor_opts"] == ["2: 阿傑", "3: 咖啡杯"]

    partial = resolve_asset_selection(chars, {2})
    assert partial["default_loc_opts"] == []
    assert partial["default_actor_opts"] == ["2: 阿傑"]

    assert compute_partial_scene_shot_default(5.0) == 5
    assert compute_partial_scene_shot_default(15.0) == 2


def test_build_duration_hints():
    short = build_duration_hints(4.0)
    assert short["dur_int"] == 4
    assert "Veo 3.1 可選 4s" in short["veo_hint"]
    assert "即夢/可靈" not in short["caption"]

    med = build_duration_hints(6.0)
    assert "Veo 3.1 可選 6s" in med["veo_hint"]

    long = build_duration_hints(12.0)
    assert "超過 Veo 3.1 上限" in long["veo_hint"]
    assert "即夢/可靈需選 12s 模式" in long["jimeng_hint"]
    assert "即夢/可靈" in long["caption"]

    over = build_duration_hints(16.0)
    assert "超過 Omni 1.2 Flash 上限" in over["omni_hint"]
    assert "超過即夢常見" in over["jimeng_hint"]


def test_subtitle_params_helpers():
    assert default_subtitle_layout("9:16") == (52, 220)
    assert default_subtitle_layout("16:9") == (56, 65)

    shots = [
        {"character_ids": [1, 99], "dialogue": " 你好 "},
        {"character_ids": [2], "dialogue": ""},
        {"character_ids": [], "dialogue": "晚安"},
    ]
    char_map = {1: {"name": "阿傑"}, 2: {"name": "小美"}}
    assert collect_used_character_names(shots, char_map) == ["阿傑", "小美"]
    assert build_dialogue_hints(shots) == "你好 晚安"
    assert should_burn_subtitles("1\n00:00:00,000 --> 00:00:01,000\n你好\n") is True
    assert should_burn_subtitles("   \n ") is False


def test_match_batch_video_files():
    shots = [{"id": 10, "order_index": 1}, {"id": 11, "order_index": 2}]
    matched, unmatched = match_batch_video_files(
        [("shot_01.mp4", "p1"), ("s02.mov", "p2"), ("render_1080p.mp4", "p3")],
        shots,
    )
    assert [(m[0], m[1]) for m in matched] == [(1, "p1"), (2, "p2")]
    assert unmatched == ["render_1080p.mp4"]


def test_parse_dialogue_beats_and_timecode_range():
    packed = "[0-4s] 阿傑：小圓！掃地！我明天要開會——／[5-7s] 阿傑：……三小？"
    beats = parse_dialogue_beats(packed)
    assert beats == [
        {"timecode": "0-4", "speaker": "阿傑", "text": "小圓！掃地！我明天要開會——"},
        {"timecode": "5-7", "speaker": "阿傑", "text": "……三小？"},
    ]

    assert parse_dialogue_beats("") == []
    assert parse_dialogue_beats("／阿傑：終於下班了。／") == [
        {"timecode": "", "speaker": "阿傑", "text": "終於下班了。"},
    ]
    assert parse_timecode_range("0-4") == (0.0, 4.0)
    assert parse_timecode_range("[4.5~7.5s]") == (4.5, 7.5)
    assert parse_timecode_range("7-4") is None
    assert parse_timecode_range("invalid") is None


def test_resolve_shot_subtitle_entries_packed_and_trim_start():
    seg = {
        "start": 10.0,
        "end": 17.0,
        "trim_start": 0.0,
        "dialogue": "[0-4s] 阿傑：小圓！掃地！我明天要開會——／[5-7s] 阿傑：……三小？",
    }
    entries = resolve_shot_subtitle_entries(seg)
    assert len(entries) == 2
    assert entries[0][2] == "小圓！掃地！我明天要開會——"
    assert entries[1][2] == "……三小？"
    for s, e, txt in entries:
        assert "[0-4s]" not in txt and "阿傑：" not in txt and "／" not in txt
        assert 10.0 <= s < e <= 17.0

    # With trim_start=1.5, first beat [0-4s] shifts to [0-2.5s] and second [5-7s] shifts to [3.5-5.5s]
    seg_trimmed = {
        "start": 10.0,
        "end": 15.5,
        "trim_start": 1.5,
        "dialogue": "[0-4s] 阿傑：早安／[5-7s] 小圓：電力不足",
    }
    trimmed_entries = resolve_shot_subtitle_entries(seg_trimmed)
    assert len(trimmed_entries) == 2
    assert 10.0 <= trimmed_entries[0][0] < trimmed_entries[0][1] <= 12.6
    assert 13.4 <= trimmed_entries[1][0] < trimmed_entries[1][1] <= 15.5

    # Whisper refinement within beat window
    whisper = [(10.3, 12.2), (13.6, 15.1)]
    refined = resolve_shot_subtitle_entries(seg_trimmed, whisper_segs=whisper)
    assert refined[0] == (10.3, 12.2, "早安")
    assert refined[1] == (13.6, 15.1, "電力不足")

    # Single beat without timecode & multi-beat without timecode
    single = resolve_shot_subtitle_entries({"start": 0.0, "end": 4.0, "dialogue": "終於下班了。"})
    assert len(single) == 1 and single[0][2] == "終於下班了。"

    untimecoded = resolve_shot_subtitle_entries(
        {"start": 0.0, "end": 6.0, "dialogue": "阿傑：你好嗎／小圓：很好謝謝"}
    )
    assert len(untimecoded) == 2
    assert untimecoded[0][2] == "你好嗎"
    assert untimecoded[1][2] == "很好謝謝"
    assert untimecoded[0][1] <= untimecoded[1][0]

    # Edge cases: beat trimmed away, beat past shot end, very short beat, overlapping beats, short whisper match
    edge_seg = {
        "start": 0.0,
        "end": 3.0,
        "trim_start": 2.0,
        "dialogue": "[0-2s] 阿傑：被剪掉／[2.0-2.1s] 阿傑：很短／[2.1-3.5s] 小圓：接續／[6-8s] 阿傑：超時",
    }
    edge_entries = resolve_shot_subtitle_entries(edge_seg, whisper_segs=[(0.0, 0.06)])
    assert [e[2] for e in edge_entries] == ["很短", "接續"]
    assert edge_entries[0][1] <= edge_entries[1][0]


def test_resolve_shot_dialogue_mode():
    assert resolve_shot_dialogue_mode("on_screen", "全部靜音", "Runway") == (True, False)
    assert resolve_shot_dialogue_mode("off_screen", "全部鏡頭附帶", "Google Flow") == (True, True)
    assert resolve_shot_dialogue_mode("mute", "全部鏡頭附帶", "Google Flow") == (False, False)

    assert resolve_shot_dialogue_mode("global", "智慧模式 (僅 Flow 附帶)", "Google Flow") == (True, False)
    assert resolve_shot_dialogue_mode("global", "智慧模式 (僅 Flow 附帶)", "Runway") == (False, False)
    assert resolve_shot_dialogue_mode(None, "全部鏡頭附帶", "Runway") == (True, False)
    assert resolve_shot_dialogue_mode("global", "全部改畫外音 (off-screen)", "Google Flow") == (True, True)
    assert resolve_shot_dialogue_mode("global", "全部隱藏台詞", "Google Flow") == (False, False)


def test_prioritize_keyframe_refs_prevents_silent_truncation(tmp_path: Path):
    def _mk_img(name: str) -> str:
        p = tmp_path / name
        p.write_bytes(b"img")
        return str(p)

    char_map = {
        1: {"id": 1, "name": "客廳", "asset_type": "location", "en_alias": "living room", "ref_images": [_mk_img("loc.png")]},
        2: {"id": 2, "name": "路人A", "asset_type": "character", "en_alias": "passerby a", "ref_images": [_mk_img("a.png")]},
        3: {"id": 3, "name": "路人B", "asset_type": "character", "en_alias": "passerby b", "ref_images": [_mk_img("b.png")]},
        4: {"id": 4, "name": "咖啡杯", "asset_type": "prop", "en_alias": "red mug", "ref_images": [_mk_img("mug.png")]},
        5: {"id": 5, "name": "阿傑", "asset_type": "character", "en_alias": "tired office worker", "ref_images": [_mk_img("ajie.png")]},
        6: {"id": 6, "name": "路人C", "asset_type": "character", "en_alias": "passerby c", "ref_images": [_mk_img("c.png")]},
    }
    shot = {
        "location_id": 1,
        "speaker_id": 5,
        "character_ids": [2, 3, 4, 5, 6],
        "start_frame_prompt": "A red mug sits on the table while tired office worker speaks.",
    }
    plan = prioritize_keyframe_refs(shot, char_map, max_refs=4, check_exists=True)
    # Priority: location (1) -> speaker (5) -> start_frame mentioned (4) -> remaining first (2)
    assert [a["id"] for a in plan["selected_assets"]] == [1, 5, 4, 2]
    assert [a["id"] for a in plan["dropped_assets"]] == [3, 6]
    assert plan["truncated"] is True
    assert plan["total_candidates"] == 6

    cont = _mk_img("prev_last.jpg")
    plan_cont = prioritize_keyframe_refs(shot, char_map, max_refs=4, check_exists=True, continuity_ref_path=cont)
    assert plan_cont["ref_paths"][0] == cont
    assert len(plan_cont["ref_paths"]) == 4
    assert [a["id"] for a in plan_cont["selected_assets"]] == [1, 5, 4]
    assert plan_cont["truncated"] is True

    # Edge cases: empty start_frame_prompt, Chinese name mention, missing ref file skipped
    char_map[7] = {"id": 7, "name": "智慧音箱（小美）", "asset_type": "prop", "en_alias": "smart speaker", "ref_images": [_mk_img("spk.png")]}
    char_map[8] = {"id": 8, "name": "缺圖角色", "asset_type": "character", "en_alias": "", "ref_images": [str(tmp_path / "missing.png")]}
    shot_zh = {
        "location_id": 1,
        "character_ids": [2, 7, 8],
        "start_frame_prompt": "智慧音箱放在桌上",
    }
    plan_zh = prioritize_keyframe_refs(shot_zh, char_map, max_refs=2, check_exists=True)
    assert [a["id"] for a in plan_zh["selected_assets"]] == [1, 7]
    plan_empty_sf = prioritize_keyframe_refs({"character_ids": [2, 3]}, char_map, max_refs=4, check_exists=False)
    assert [a["id"] for a in plan_empty_sf["selected_assets"]] == [2, 3]
