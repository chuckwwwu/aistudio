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


def test_merge_dialogue_into_action_overlap_matching():
    char_map = _sample_char_map()
    shot = {
        "location_id": 1,
        "character_ids": [2, 3],
        "action_prompt": "[0-4s] Wide shot, tired male office worker calls out; [4-7s, Tilt down to medium shot] he freezes and looks down.",
        "action_prompt_zh": "[0-4秒] 阿傑喊著；[4-7秒，下搖中景] 他僵住低頭看。",
        "dialogue": "[0-4s] 阿傑：小圓！掃地！／[5-7s] 阿傑：……三小？",
    }
    items = ai_engine._build_dialogue_items(shot["dialogue"], shot, char_map, False, "en")
    merged, leftover = ai_engine._merge_dialogue_into_action(shot["action_prompt"], items, "en")
    assert leftover == []
    assert "小圓！掃地！" in merged
    assert "……三小？" in merged
    assert "[4-7s, Tilt down to medium shot]" in merged


def test_prop_anthropomorphism_and_text_sync_warnings():
    char_map = _sample_char_map()

    prop_bad = {
        "location_id": 1,
        "character_ids": [3],
        "start_frame_prompt": "matte black robotic vacuum on floor",
        "action_prompt": "matte black robotic vacuum with squinting glowing eyes and a sly frown",
        "dialogue": "",
    }
    w_bad = ai_engine.detect_shot_warnings(prop_bad, char_map, include_dialogue=False)
    assert any("擬人五官" in w for w in w_bad)

    prop_ok = {
        "location_id": 1,
        "character_ids": [3],
        "start_frame_prompt": "Eye-level floor shot of matte black robotic vacuum",
        "action_prompt": "matte black robotic vacuum pulses its cyan LED ring rapidly and vibrates",
        "dialogue": "",
    }
    w_ok = ai_engine.detect_shot_warnings(prop_ok, char_map, include_dialogue=False)
    assert not any("擬人五官" in w for w in w_ok)

    text_unsynced = {
        "location_id": 1,
        "character_ids": [2],
        "start_frame_prompt": "tired male office worker standing in dim living room",
        "action_prompt": "tired male office worker looks at a sticky note reading ON STRIKE",
        "dialogue": "",
    }
    w_text = ai_engine.detect_shot_warnings(text_unsynced, char_map, include_dialogue=False)
    assert any("start_frame_prompt" in w for w in w_text)


def test_actor_roster_and_storyboard_prompt_rules():
    char_map = _sample_char_map()
    line = ai_engine._format_actor_roster_line(char_map[3])
    assert "round matte black body" in line
    assert "嚴禁眼神/嘴部" in line
    assert "asset_type == 'prop'" in ai_engine.STORYBOARD_SYSTEM_PROMPT
    assert "start_frame_prompt" in ai_engine.STORYBOARD_SYSTEM_PROMPT


def test_i2v_motion_dedups_camera_when_action_has_timecodes():
    char_map = _sample_char_map()
    timed_shot = {
        "location_id": 1,
        "character_ids": [2],
        "camera_movement": "Medium close-up, slow dolly-in, shallow depth of field, cinematic 24fps",
        "action_prompt": "[0-4s] Medium shot, tired male office worker enters; [4-8s, Cut to close-up] he sighs.",
        "action_prompt_zh": "[0-4秒] 阿傑走進來；[4-8秒，切特寫] 他嘆氣。",
        "dialogue": "",
        "duration_sec": 8.0,
    }
    en_out = ai_engine.build_platform_prompt(
        style_prompt="Anime",
        shot=timed_shot,
        char_map=char_map,
        source_ai="Google Flow",
        prompt_mode="i2v_motion",
    )
    assert not en_out.startswith("Medium close-up, slow dolly-in")
    assert "shallow depth of field, cinematic 24fps" in en_out

    zh_out = ai_engine.build_platform_prompt(
        style_prompt="日系動畫",
        shot=timed_shot,
        char_map=char_map,
        source_ai="即夢 / Dreamina",
        prompt_mode="i2v_motion",
    )
    assert "【運鏡】" not in zh_out
    assert "【畫質與景深】shallow depth of field, cinematic 24fps" in zh_out


def test_generate_script_aligned_srt_packed_dialogue_and_trim_start(tmp_path):
    import json
    import subtitle_engine

    timeline_path = tmp_path / "shot_timeline.json"
    timeline_data = {
        "segments": [
            {
                "kind": "shot",
                "shot_id": 1,
                "order_index": 1,
                "trim_start": 1.0,
                "start": 0.0,
                "end": 6.0,
                "dialogue": "[0-4s] 阿傑：小圓！掃地！我明天要開會——／[5-7s] 阿傑：……三小？",
            }
        ]
    }
    timeline_path.write_text(json.dumps(timeline_data, ensure_ascii=False), encoding="utf-8")

    srt = subtitle_engine.generate_script_aligned_srt(
        master_video_path=tmp_path / "missing.mp4",
        timeline_path=timeline_path,
        use_whisper_timing=False,
    )
    assert "[0-4s]" not in srt
    assert "[5-7s]" not in srt
    assert "阿傑：" not in srt
    assert "／" not in srt
    assert "1\n" in srt and "2\n" in srt
    assert "小圓！掃地！我明天要開會——" in srt
    assert "……三小？" in srt
    # Beat 2 [5-7s] minus trim_start=1.0 -> starts around 00:00:04,050
    assert "00:00:04,050 -->" in srt


def test_voice_profile_injection_and_dialogue_mode_override():
    char_map = _sample_char_map()
    char_map[2]["voice_profile"] = "hoarse, exhausted gravelly voice"
    char_map[3]["voice_profile"] = "cheerful synthetic female voice"

    # Single-beat prompt with voice_profile
    single_shot = {
        "location_id": 1,
        "character_ids": [2],
        "speaker_id": 2,
        "action_prompt": "tired male office worker sighs",
        "dialogue": "終於下班了。",
        "dialogue_mode": "global",
        "duration_sec": 5.0,
    }
    p_single = ai_engine.build_platform_prompt(
        style_prompt="Anime",
        shot=single_shot,
        char_map=char_map,
        source_ai="Google Flow",
        include_dialogue=True,
    )
    assert "Speaking in Mandarin with a hoarse, exhausted gravelly voice" in p_single

    # Multi-beat packed prompt with human & nonhuman voice_profiles
    packed_shot = {
        "location_id": 1,
        "character_ids": [2, 3],
        "action_prompt": "[0-3s] tired male office worker looks down; [3-6s] matte black robotic vacuum pulses.",
        "dialogue": "[0-3s] 阿傑：早安／[3-6s] 小圓：電力不足",
        "duration_sec": 6.0,
    }
    p_packed = ai_engine.build_platform_prompt(
        style_prompt="Anime",
        shot=packed_shot,
        char_map=char_map,
        source_ai="Google Flow",
        include_dialogue=True,
    )
    assert "says in Mandarin with a hoarse, exhausted gravelly voice" in p_packed
    assert "says in Mandarin with a cheerful synthetic female voice" in p_packed

    # Per-shot dialogue_mode override: off_screen & mute
    offscreen_shot = dict(single_shot, dialogue_mode="off_screen")
    p_off = ai_engine.build_platform_prompt(
        style_prompt="Anime",
        shot=offscreen_shot,
        char_map=char_map,
        source_ai="Google Flow",
        include_dialogue=True,
        offscreen_dialogue=False,
    )
    assert "Off-screen voice in Mandarin with a hoarse, exhausted gravelly voice" in p_off

    mute_shot = dict(single_shot, dialogue_mode="mute")
    p_mute = ai_engine.build_platform_prompt(
        style_prompt="Anime",
        shot=mute_shot,
        char_map=char_map,
        source_ai="Google Flow",
        include_dialogue=True,
    )
    assert "終於下班了" not in p_mute


def test_speech_rate_overload_warning_and_system_prompt():
    char_map = _sample_char_map()
    assert "3.5~4.5 字" in ai_engine.STORYBOARD_SYSTEM_PROMPT

    fast_packed = {
        "location_id": 1,
        "character_ids": [2],
        "action_prompt": "[0-4s] tired male office worker speaks fast",
        "dialogue": "[0-4s] 阿傑：我今天真的超級無敵累而且明天還要早起開會簡報都還沒做完怎麼辦啊",
        "duration_sec": 4.0,
    }
    w_fast = ai_engine.detect_shot_warnings(fast_packed, char_map, include_dialogue=True)
    assert any("語速超載警示" in w for w in w_fast)

    normal_packed = {
        "location_id": 1,
        "character_ids": [2],
        "action_prompt": "[0-4s] tired male office worker sighs",
        "dialogue": "[0-4s] 阿傑：小圓！我回來了。",
        "duration_sec": 4.0,
    }
    w_norm = ai_engine.detect_shot_warnings(normal_packed, char_map, include_dialogue=True)
    assert not any("語速超載警示" in w for w in w_norm)

    fast_plain = {
        "location_id": 1,
        "character_ids": [2],
        "action_prompt": "tired male office worker speaks fast",
        "dialogue": "我今天真的超級無敵累而且明天還要早起開會簡報都還沒做完",
        "duration_sec": 4.0,
    }
    w_plain = ai_engine.detect_shot_warnings(fast_plain, char_map, include_dialogue=True)
    assert any("語速超載警示" in w for w in w_plain)


def test_generate_keyframe_image_continuity_and_cap(tmp_path: Path, monkeypatch):
    import sys
    import types

    cont = tmp_path / "prev_last.jpg"
    cont.write_bytes(b"cont")
    refs = []
    for i in range(5):
        p = tmp_path / f"ref_{i}.png"
        p.write_bytes(f"r{i}".encode())
        refs.append(str(p))

    captured = {}

    class _FakePart:
        @staticmethod
        def from_bytes(data, mime_type):
            return ("part", len(data), mime_type)

    class _FakeModels:
        def generate_content(self, model, contents, config):
            captured["contents"] = contents
            inline = types.SimpleNamespace(data=b"generated_png")
            part = types.SimpleNamespace(inline_data=inline)
            cand = types.SimpleNamespace(content=types.SimpleNamespace(parts=[part]))
            return types.SimpleNamespace(candidates=[cand])

    class _FakeClient:
        def __init__(self, api_key):
            self.models = _FakeModels()

    fake_types = types.SimpleNamespace(
        Part=_FakePart,
        GenerateContentConfig=lambda **kw: kw,
        ImageConfig=lambda **kw: kw,
    )
    fake_genai = types.SimpleNamespace(Client=_FakeClient, types=fake_types)
    fake_google = types.SimpleNamespace(genai=fake_genai)

    monkeypatch.setitem(sys.modules, "google", fake_google)
    monkeypatch.setitem(sys.modules, "google.genai", fake_genai)
    monkeypatch.setitem(sys.modules, "google.genai.types", fake_types)

    out_path = tmp_path / "out.png"
    img_bytes = ai_engine.generate_keyframe_image(
        api_key="test-key",
        image_model="gemini-3.1-flash-image",
        prompt_text="hero shot prompt",
        ref_image_paths=refs,
        aspect_ratio="16:9",
        output_path=out_path,
        continuity_ref_path=str(cont),
    )
    assert img_bytes == b"generated_png"
    assert out_path.read_bytes() == b"generated_png"

    parts = [c for c in captured["contents"] if isinstance(c, tuple) and c[0] == "part"]
    texts = [c for c in captured["contents"] if isinstance(c, str)]
    assert len(parts) == 4
    assert any("延續前鏡光影、色溫與道具陳設位置" in t for t in texts)
