"""Typing Protocol interfaces for manual dependency injection."""

from pathlib import Path
from typing import Any, Callable, Protocol, runtime_checkable


@runtime_checkable
class AIEngineProtocol(Protocol):
    """Interface for AI storyboard generation, prompt building, and keyframe synthesis."""

    AI_PLATFORMS: list[str]
    PROMPT_MODES: dict[str, str]
    CLIP_DURATION_PRESETS: dict[str, dict[str, Any]]

    def get_clip_duration_preset(self, preset_key: str | None) -> dict[str, Any]: ...

    def estimate_recommended_shots(self, story_text: str, target_clip_sec: int = 5) -> int: ...

    def detect_shot_warnings(
        self,
        shot: dict[str, Any],
        char_map: dict[int, dict[str, Any]],
        include_dialogue: bool,
    ) -> list[str]: ...

    def get_recommended_refs(
        self,
        shot: dict[str, Any],
        char_map: dict[int, dict[str, Any]],
    ) -> list[dict[str, Any]]: ...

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
    ) -> str: ...

    def generate_storyboard(
        self,
        api_key: str,
        model_name: str,
        story_text: str,
        characters: list[dict[str, Any]],
        shot_count: int = 8,
        duration_preset: str = "short_4_5s",
    ) -> list[dict[str, Any]]: ...

    def optimize_asset_metadata(
        self,
        api_key: str,
        model_name: str,
        name: str,
        zh_desc: str = "",
        visual_anchor: str = "",
        asset_type: str = "character",
    ) -> dict[str, Any]: ...

    def generate_keyframe_image(
        self,
        api_key: str,
        image_model: str,
        prompt_text: str,
        ref_image_paths: list[str],
        aspect_ratio: str,
        output_path: Path,
        continuity_ref_path: str | None = None,
    ) -> Path: ...


@runtime_checkable
class VideoEngineProtocol(Protocol):
    """Interface for FFmpeg video processing, frame extraction, and master packaging."""

    def check_ffmpeg(self) -> bool: ...

    def extract_last_frame(
        self,
        video_path: Path,
        output_image_path: Path,
        trim_start: float = 0.0,
        trim_end: float = 0.0,
        default_tail_cut: float = 0.0,
    ) -> Path: ...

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
    ) -> tuple[Path, Path]: ...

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
    ) -> Path: ...


@runtime_checkable
class SubtitleEngineProtocol(Protocol):
    """Interface for subtitle alignment, transcription, and ASS conversion."""

    def is_subtitle_engine_available(self) -> bool: ...

    def generate_script_aligned_srt(
        self,
        master_video_path: Path,
        timeline_path: Path,
        model_size: str = "small",
        character_names: list[str] | None = None,
        use_whisper_timing: bool = True,
    ) -> str: ...

    def transcribe_video_to_srt(
        self,
        video_path: Path,
        model_size: str = "small",
        character_names: list[str] | None = None,
        dialogue_hints: str | None = None,
    ) -> str: ...

    def srt_text_to_ass_file(
        self,
        srt_text: str,
        ass_path: Path,
        aspect_ratio: str = "16:9",
        font_size: int = 56,
        margin_v: int = 65,
        fade_ms: int = 120,
    ) -> Path: ...


@runtime_checkable
class DBProtocol(Protocol):
    """Interface for SQLite persistence operations (projects, assets, and shots)."""

    PROJ_DIR: Path

    def init_db(self) -> None: ...

    def get_asset_dir(self, char_id: int, project_id: int | None = None) -> Path: ...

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
    ) -> int: ...

    def update_character(self, char_id: int, **kwargs: Any) -> None: ...

    def update_character_images(self, char_id: int, image_paths: list[str]) -> None: ...

    def list_characters(
        self,
        project_id: int | None = None,
        include_global: bool = False,
    ) -> list[dict[str, Any]]: ...

    def copy_characters_to_project(
        self,
        char_ids: list[int],
        target_project_id: int,
        skip_same_name: bool = True,
    ) -> dict[str, list[str]]: ...

    def delete_character(self, char_id: int) -> None: ...

    def add_project(
        self,
        title: str,
        style_prompt: str,
        story_text: str,
        aspect_ratio: str = "16:9",
        default_tail_cut: float = 0.0,
    ) -> int: ...

    def list_projects(self) -> list[dict[str, Any]]: ...

    def get_project(self, proj_id: int) -> dict[str, Any] | None: ...

    def update_project(self, proj_id: int, **kwargs: Any) -> None: ...

    def delete_project(self, proj_id: int, remove_files: bool = True) -> None: ...

    def count_project_clips(self, proj_id: int) -> int: ...

    def replace_project_shots(self, proj_id: int, shots: list[dict[str, Any]]) -> None: ...

    def replace_scene_shots(
        self,
        proj_id: int,
        scene_id: str,
        new_shots: list[dict[str, Any]],
    ) -> None: ...

    def add_single_shot(
        self,
        proj_id: int,
        order_index: int | None = None,
        **kwargs: Any,
    ) -> int: ...

    def delete_shot(self, shot_id: int) -> None: ...

    def move_shot(self, shot_id: int, direction: int) -> bool: ...

    def batch_assign_location_by_scene(
        self,
        proj_id: int,
        scene_id: str,
        location_id: int | None,
    ) -> int: ...

    def get_shot(self, shot_id: int) -> dict[str, Any] | None: ...

    def get_previous_shot(
        self,
        proj_id: int,
        order_index: int,
    ) -> dict[str, Any] | None: ...

    def list_shots(self, proj_id: int) -> list[dict[str, Any]]: ...

    def update_shot(self, shot_id: int, **kwargs: Any) -> None: ...
