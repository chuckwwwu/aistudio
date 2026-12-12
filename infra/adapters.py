"""Concrete DI adapters wrapping root modules via lazy imports."""

from pathlib import Path
from typing import Any, Callable


class RealAIEngine:
    """Adapter delegating AIEngineProtocol calls to the root ai_engine module."""

    def __init__(self) -> None:
        import ai_engine as _ai_engine

        self._mod = _ai_engine

    @property
    def AI_PLATFORMS(self) -> list[str]:
        return self._mod.AI_PLATFORMS

    @property
    def PROMPT_MODES(self) -> dict[str, str]:
        return self._mod.PROMPT_MODES

    @property
    def CLIP_DURATION_PRESETS(self) -> dict[str, dict[str, Any]]:
        return self._mod.CLIP_DURATION_PRESETS

    def get_clip_duration_preset(self, preset_key: str | None) -> dict[str, Any]:
        return self._mod.get_clip_duration_preset(preset_key)

    def estimate_recommended_shots(self, story_text: str, target_clip_sec: int = 5) -> int:
        return self._mod.estimate_recommended_shots(story_text, target_clip_sec=target_clip_sec)

    def detect_shot_warnings(
        self,
        shot: dict[str, Any],
        char_map: dict[int, dict[str, Any]],
        include_dialogue: bool,
    ) -> list[str]:
        return self._mod.detect_shot_warnings(shot, char_map, include_dialogue)

    def get_recommended_refs(
        self,
        shot: dict[str, Any],
        char_map: dict[int, dict[str, Any]],
    ) -> list[dict[str, Any]]:
        return self._mod.get_recommended_refs(shot, char_map)

    def build_platform_prompt(
        self,
        style_prompt: str,
        shot: dict[str, Any],
        char_map: dict[int, dict[str, Any]],
        source_ai: str,
        lang: str | None = None,
        include_dialogue: bool = True,
        aspect_ratio: str = "16:9",
        prompt_mode: str = "ingredients_video",
        offscreen_dialogue: bool = False,
    ) -> str:
        return self._mod.build_platform_prompt(
            style_prompt=style_prompt,
            shot=shot,
            char_map=char_map,
            source_ai=source_ai,
            lang=lang,
            include_dialogue=include_dialogue,
            aspect_ratio=aspect_ratio,
            prompt_mode=prompt_mode,
            offscreen_dialogue=offscreen_dialogue,
        )

    def generate_storyboard(
        self,
        api_key: str,
        model_name: str,
        story_text: str,
        characters: list[dict[str, Any]],
        shot_count: int = 8,
        duration_preset: str = "short_4_5s",
    ) -> list[dict[str, Any]]:
        return self._mod.generate_storyboard(
            api_key,
            model_name,
            story_text,
            characters,
            shot_count,
            duration_preset=duration_preset,
        )

    def optimize_asset_metadata(
        self,
        api_key: str,
        model_name: str,
        name: str,
        zh_desc: str = "",
        visual_anchor: str = "",
        asset_type: str = "character",
    ) -> dict[str, Any]:
        return self._mod.optimize_asset_metadata(
            api_key=api_key,
            model_name=model_name,
            name=name,
            zh_desc=zh_desc,
            visual_anchor=visual_anchor,
            asset_type=asset_type,
        )

    def generate_keyframe_image(
        self,
        api_key: str,
        image_model: str,
        prompt_text: str,
        ref_image_paths: list[str],
        aspect_ratio: str,
        output_path: Path,
        continuity_ref_path: str | None = None,
    ) -> Path:
        return self._mod.generate_keyframe_image(
            api_key=api_key,
            image_model=image_model,
            prompt_text=prompt_text,
            ref_image_paths=ref_image_paths,
            aspect_ratio=aspect_ratio,
            output_path=output_path,
            continuity_ref_path=continuity_ref_path,
        )


class RealVideoEngine:
    """Adapter delegating VideoEngineProtocol calls to the root video_engine module."""

    def __init__(self) -> None:
        import video_engine as _video_engine

        self._mod = _video_engine

    def check_ffmpeg(self) -> bool:
        return self._mod.check_ffmpeg()

    def extract_last_frame(
        self,
        video_path: Path,
        output_image_path: Path,
        trim_start: float = 0.0,
        trim_end: float = 0.0,
        default_tail_cut: float = 0.0,
    ) -> Path:
        return self._mod.extract_last_frame(
            video_path=video_path,
            output_image_path=output_image_path,
            trim_start=trim_start,
            trim_end=trim_end,
            default_tail_cut=default_tail_cut,
        )

    def assemble_master_video(
        self,
        shots: list[dict[str, Any]],
        work_dir: Path,
        aspect_ratio: str = "16:9",
        default_tail_cut: float = 0.0,
        transition_sec: float = 0.0,
        intro_path: Path | None = None,
        outro_path: Path | None = None,
        color_preset: str = "none",
        progress_cb: Callable[[float, str], None] | None = None,
    ) -> tuple[Path, Path]:
        return self._mod.assemble_master_video(
            shots=shots,
            work_dir=work_dir,
            aspect_ratio=aspect_ratio,
            default_tail_cut=default_tail_cut,
            transition_sec=transition_sec,
            intro_path=intro_path,
            outro_path=outro_path,
            color_preset=color_preset,
            progress_cb=progress_cb,
        )

    def package_final_video(
        self,
        master_path: Path,
        output_path: Path,
        bgm_path: Path | None = None,
        bgm_volume: float = 0.15,
        audio_ducking: bool = True,
        denoise_enabled: bool = False,
        loudnorm_enabled: bool = True,
        logo_path: Path | None = None,
        logo_position: str = "top_right",
        logo_scale_width: int = 160,
        ass_path: Path | None = None,
        progress_cb: Callable[[float, str], None] | None = None,
    ) -> Path:
        return self._mod.package_final_video(
            master_path=master_path,
            output_path=output_path,
            bgm_path=bgm_path,
            bgm_volume=bgm_volume,
            audio_ducking=audio_ducking,
            denoise_enabled=denoise_enabled,
            loudnorm_enabled=loudnorm_enabled,
            logo_path=logo_path,
            logo_position=logo_position,
            logo_scale_width=logo_scale_width,
            ass_path=ass_path,
            progress_cb=progress_cb,
        )


class RealSubtitleEngine:
    """Adapter delegating SubtitleEngineProtocol calls to the root subtitle_engine module."""

    def __init__(self) -> None:
        import subtitle_engine as _subtitle_engine

        self._mod = _subtitle_engine

    def is_subtitle_engine_available(self) -> bool:
        return self._mod.is_subtitle_engine_available()

    def generate_script_aligned_srt(
        self,
        master_video_path: Path,
        timeline_path: Path,
        model_size: str = "small",
        character_names: list[str] | None = None,
        use_whisper_timing: bool = True,
    ) -> str:
        return self._mod.generate_script_aligned_srt(
            master_video_path=master_video_path,
            timeline_path=timeline_path,
            model_size=model_size,
            character_names=character_names,
            use_whisper_timing=use_whisper_timing,
        )

    def transcribe_video_to_srt(
        self,
        video_path: Path,
        model_size: str = "small",
        character_names: list[str] | None = None,
        dialogue_hints: str | None = None,
    ) -> str:
        return self._mod.transcribe_video_to_srt(
            video_path,
            model_size=model_size,
            character_names=character_names,
            dialogue_hints=dialogue_hints,
        )

    def srt_text_to_ass_file(
        self,
        srt_text: str,
        ass_path: Path,
        aspect_ratio: str = "16:9",
        font_size: int = 56,
        margin_v: int = 65,
        fade_ms: int = 120,
    ) -> Path:
        return self._mod.srt_text_to_ass_file(
            srt_text=srt_text,
            ass_path=ass_path,
            aspect_ratio=aspect_ratio,
            font_size=font_size,
            margin_v=margin_v,
            fade_ms=fade_ms,
        )


class RealDB:
    """Adapter delegating DBProtocol calls to the root db module."""

    def __init__(self) -> None:
        import db as _db

        self._mod = _db

    @property
    def PROJ_DIR(self) -> Path:
        return self._mod.PROJ_DIR

    def init_db(self) -> None:
        self._mod.init_db()

    def get_asset_dir(self, char_id: int, project_id: int | None = None) -> Path:
        return self._mod.get_asset_dir(char_id, project_id)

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
        return self._mod.add_character(
            name=name,
            visual_anchor=visual_anchor,
            visual_anchor_zh=visual_anchor_zh,
            asset_type=asset_type,
            en_alias=en_alias,
            short_anchor=short_anchor,
            voice_profile=voice_profile,
            project_id=project_id,
        )

    def update_character(self, char_id: int, **kwargs: Any) -> None:
        self._mod.update_character(char_id, **kwargs)

    def update_character_images(self, char_id: int, image_paths: list[str]) -> None:
        self._mod.update_character_images(char_id, image_paths)

    def list_characters(
        self,
        project_id: int | None = None,
        include_global: bool = False,
    ) -> list[dict[str, Any]]:
        return self._mod.list_characters(project_id=project_id, include_global=include_global)

    def copy_characters_to_project(
        self,
        char_ids: list[int],
        target_project_id: int,
        skip_same_name: bool = True,
    ) -> dict[str, list[str]]:
        return self._mod.copy_characters_to_project(
            char_ids,
            target_project_id,
            skip_same_name=skip_same_name,
        )

    def delete_character(self, char_id: int) -> None:
        self._mod.delete_character(char_id)

    def add_project(
        self,
        title: str,
        style_prompt: str,
        story_text: str,
        aspect_ratio: str = "16:9",
        default_tail_cut: float = 0.0,
    ) -> int:
        return self._mod.add_project(
            title,
            style_prompt,
            story_text,
            aspect_ratio=aspect_ratio,
            default_tail_cut=default_tail_cut,
        )

    def list_projects(self) -> list[dict[str, Any]]:
        return self._mod.list_projects()

    def get_project(self, proj_id: int) -> dict[str, Any] | None:
        return self._mod.get_project(proj_id)

    def update_project(self, proj_id: int, **kwargs: Any) -> None:
        self._mod.update_project(proj_id, **kwargs)

    def delete_project(self, proj_id: int, remove_files: bool = True) -> None:
        self._mod.delete_project(proj_id, remove_files=remove_files)

    def count_project_clips(self, proj_id: int) -> int:
        return self._mod.count_project_clips(proj_id)

    def replace_project_shots(self, proj_id: int, shots: list[dict[str, Any]]) -> None:
        self._mod.replace_project_shots(proj_id, shots)

    def replace_scene_shots(
        self,
        proj_id: int,
        scene_id: str,
        new_shots: list[dict[str, Any]],
    ) -> None:
        self._mod.replace_scene_shots(proj_id, scene_id, new_shots)

    def add_single_shot(
        self,
        proj_id: int,
        order_index: int | None = None,
        **kwargs: Any,
    ) -> int:
        return self._mod.add_single_shot(proj_id, order_index=order_index, **kwargs)

    def delete_shot(self, shot_id: int) -> None:
        self._mod.delete_shot(shot_id)

    def move_shot(self, shot_id: int, direction: int) -> bool:
        return self._mod.move_shot(shot_id, direction)

    def batch_assign_location_by_scene(
        self,
        proj_id: int,
        scene_id: str,
        location_id: int | None,
    ) -> int:
        return self._mod.batch_assign_location_by_scene(proj_id, scene_id, location_id)

    def get_shot(self, shot_id: int) -> dict[str, Any] | None:
        return self._mod.get_shot(shot_id)

    def get_previous_shot(
        self,
        proj_id: int,
        order_index: int,
    ) -> dict[str, Any] | None:
        return self._mod.get_previous_shot(proj_id, order_index)

    def list_shots(self, proj_id: int) -> list[dict[str, Any]]:
        return self._mod.list_shots(proj_id)

    def update_shot(self, shot_id: int, **kwargs: Any) -> None:
        self._mod.update_shot(shot_id, **kwargs)
