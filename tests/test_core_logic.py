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
    resolve_asset_selection,
)
from core.subtitle_params import (
    build_dialogue_hints,
    collect_used_character_names,
    default_subtitle_layout,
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
