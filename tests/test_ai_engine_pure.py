"""Unit tests for pure logic inside ai_engine.py (no google-genai, no network, no API key)."""

import ast
from pathlib import Path

import ai_engine

ROOT = Path(__file__).resolve().parent.parent


def _sample_char_map() -> dict[int, dict]:
    return {
        1: {
            "id": 1,
            "name": "深夜客廳",
            "asset_type": "location",
            "en_alias": "dim late-night living room",
            "short_anchor": "warm lamp light, gray sofa, wooden coffee table",
            "visual_anchor": "dim late-night Taiwanese apartment living room with warm lamp light",
            "visual_anchor_zh": "昏暗的深夜台灣公寓客廳，暖黃桌燈與灰色沙發",
            "ref_images": ["living_room.png"],
        },
        2: {
            "id": 2,
            "name": "阿傑",
            "asset_type": "character",
            "en_alias": "tired male office worker",
            "short_anchor": "messy black hair, wrinkled blue shirt",
            "visual_anchor": "young Taiwanese man with messy black hair in wrinkled blue shirt",
            "visual_anchor_zh": "凌亂黑髮、穿皺藍色襯衫的疲憊上班族男子",
            "ref_images": ["ajie.png"],
        },
        3: {
            "id": 3,
            "name": "小圓",
            "asset_type": "prop",
            "en_alias": "matte black robotic vacuum",
            "short_anchor": "round matte black body with glowing cyan ring",
            "visual_anchor": "matte black circular robotic vacuum with cyan LED ring",
            "visual_anchor_zh": "霧面黑圓形掃地機器人，頂部有青色光環",
            "ref_images": ["vacuum.png"],
        },
    }


def test_ai_engine_top_level_has_no_google_or_pydantic_imports():
    src = (ROOT / "ai_engine.py").read_text(encoding="utf-8")
    tree = ast.parse(src, filename="ai_engine.py")
    forbidden = {"google", "google.genai", "pydantic"}
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name not in forbidden, f"Top-level import '{alias.name}' found"
        elif isinstance(node, ast.ImportFrom) and node.module:
            root_mod = node.module.split(".")[0]
            assert root_mod not in forbidden, f"Top-level import from '{node.module}' found"


def test_get_clip_duration_preset_and_default_lang():
    veo = ai_engine.get_clip_duration_preset("veo_8s")
    assert veo["target_sec"] == 8
    assert veo["pack_mode"] is True

    fallback = ai_engine.get_clip_duration_preset("unknown_preset")
    assert fallback == ai_engine.CLIP_DURATION_PRESETS["short_4_5s"]

    assert ai_engine.default_prompt_lang("Google Flow") == "en"
    assert ai_engine.default_prompt_lang("即夢 / Dreamina") == "zh"
    assert ai_engine.default_prompt_lang("可靈 Kling") == "zh"


def test_estimate_recommended_shots():
    short_story = "阿傑走進客廳。"
    assert ai_engine.estimate_recommended_shots(short_story, target_clip_sec=5) == 6

    long_story = "阿傑走進昏暗的客廳，打開桌燈。他看著地上的掃地機器人嘆了口氣。小圓突然閃爍藍燈並開口說話。" * 10
    shots_5s = ai_engine.estimate_recommended_shots(long_story, target_clip_sec=5)
    shots_15s = ai_engine.estimate_recommended_shots(long_story, target_clip_sec=15)
    assert shots_5s > shots_15s
    assert 3 <= shots_15s <= 50


def test_get_recommended_refs_location_first_and_capped():
    char_map = _sample_char_map()
    shot = {"location_id": 1, "character_ids": [2, 3, 1]}
    refs = ai_engine.get_recommended_refs(shot, char_map)
    assert [r["id"] for r in refs] == [1, 2, 3]


def test_detect_shot_warnings_catches_known_issues():
    char_map = _sample_char_map()

    shot_missing_all = {
        "location_id": None,
        "character_ids": [],
        "dialogue": "你好／我好",
        "action_prompt": "showing text 'SALE' on sticky note",
        "start_frame_prompt": "",
    }
    warnings = ai_engine.detect_shot_warnings(shot_missing_all, char_map, include_dialogue=True)
    joined = "\n".join(warnings)
    assert "文字道具/螢幕字樣" in joined
    assert "多人來回對白" in joined


def test_build_platform_prompt_en_and_zh_modes():
    char_map = _sample_char_map()
    shot = {
        "location_id": 1,
        "character_ids": [2],
        "speaker_id": 2,
        "scene_setting": "dim living room at night, soft lamp glow",
        "start_frame_prompt": "tired male office worker standing by the doorway",
        "action_prompt": "tired male office worker walks slowly toward the sofa",
        "action_prompt_zh": "阿傑疲憊地走向客廳沙發",
        "camera_movement": "Medium shot, slow dolly-in",
        "dialogue": "終於下班了。",
        "duration_sec": 5.0,
    }

    en_prompt = ai_engine.build_platform_prompt(
        style_prompt="Cinematic 2D anime style",
        shot=shot,
        char_map=char_map,
        source_ai="Google Flow",
        include_dialogue=True,
        aspect_ratio="16:9",
        prompt_mode="ingredients_video",
    )
    assert "Cinematic 2D anime style" in en_prompt
    assert "Medium shot, slow dolly-in" in en_prompt
    assert "終於下班了。" in en_prompt
    assert "16:9" in en_prompt

    i2v_prompt = ai_engine.build_platform_prompt(
        style_prompt="Cinematic 2D anime style",
        shot=shot,
        char_map=char_map,
        source_ai="Google Flow",
        include_dialogue=False,
        aspect_ratio="16:9",
        prompt_mode="i2v_motion",
    )
    assert "From the starting frame" in i2v_prompt
    assert "終於下班了。" not in i2v_prompt

    kf_prompt = ai_engine.build_platform_prompt(
        style_prompt="Cinematic 2D anime style",
        shot=shot,
        char_map=char_map,
        source_ai="Google Flow",
        include_dialogue=False,
        aspect_ratio="9:16",
        prompt_mode="keyframe_image",
    )
    assert "Still cinematic film frame, crisp focus, no motion blur." in kf_prompt
    assert "9:16" in kf_prompt

    zh_prompt = ai_engine.build_platform_prompt(
        style_prompt="日系動畫風格",
        shot=shot,
        char_map=char_map,
        source_ai="即夢 / Dreamina",
        include_dialogue=True,
        aspect_ratio="16:9",
        prompt_mode="ingredients_video",
    )
    assert "阿傑疲憊地走向客廳沙發" in zh_prompt
    assert "終於下班了。" in zh_prompt

    compat_prompt = ai_engine.build_flow_prompt(
        style_prompt="Cinematic 2D anime style",
        shot=shot,
        char_map=char_map,
        include_dialogue=True,
    )
    assert "Cinematic 2D anime style" in compat_prompt
