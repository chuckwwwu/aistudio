import json
import math
import re
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Callable

ASPECT_DIMS = {
    "16:9": (1920, 1080),
    "9:16": (1080, 1920),
}

COLOR_PRESETS = {
    "none": "",
    "cinematic_warm": "eq=contrast=1.05:saturation=1.06,colorbalance=rs=0.03:gs=0.01:bs=-0.03:rm=0.02:bm=-0.02",
    "cool_film": "eq=contrast=1.06:saturation=0.95,colorbalance=rs=-0.02:gs=0.01:bs=0.04:bm=0.02",
    "vivid_anime": "eq=contrast=1.08:saturation=1.15:brightness=0.01",
}

XFADE_BATCH_SIZE = 8  # 每批最多同時解碼 8 鏡，百鏡長片也不會吃爆記憶體

LOGO_POSITIONS = {
    "top_right": "W-w-36:36",
    "top_left": "36:36",
    "bottom_right": "W-w-36:H-h-36",
    "bottom_left": "36:H-h-36",
}

ProgressCallback = Callable[[float, str], None]


def check_ffmpeg() -> bool:
    return shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def extract_last_frame(
    video_path: Path,
    output_image_path: Path,
    trim_start: float = 0.0,
    trim_end: float = 0.0,
    default_tail_cut: float = 0.0,
) -> Path:
    """從影片裁切終點前擷取最後一幀高清靜態圖，作為下一鏡同機位無縫接續的首幀圖。"""
    if not check_ffmpeg():
        raise RuntimeError("找不到 FFmpeg！請先重新啟動 .bat 自動安裝。")
    if not video_path.exists():
        raise FileNotFoundError(f"找不到來源影片：{video_path}")

    output_image_path.parent.mkdir(parents=True, exist_ok=True)
    src_dur = _get_video_duration(str(video_path))
    if trim_end > trim_start:
        eff_end = trim_end
    else:
        eff_end = max(src_dur - max(default_tail_cut, 0.0), trim_start + 0.1)

    seek_t = max(trim_start, eff_end - 0.08)
    _run_ffmpeg([
        "ffmpeg", "-y",
        "-ss", f"{seek_t:.3f}",
        "-i", str(video_path.resolve()),
        "-frames:v", "1",
        "-q:v", "2",
        str(output_image_path),
    ])

    if not output_image_path.exists() or output_image_path.stat().st_size == 0:
        _run_ffmpeg([
            "ffmpeg", "-y",
            "-sseof", "-0.15",
            "-i", str(video_path.resolve()),
            "-frames:v", "1",
            "-q:v", "2",
            str(output_image_path),
        ])

    return output_image_path


def _run_ffmpeg(
    cmd: list[str],
    cwd: Path | None = None,
    total_duration: float | None = None,
    progress_cb: ProgressCallback | None = None,
    stage_label: str = "",
) -> str:
    if progress_cb is not None and total_duration and total_duration > 0 and cmd and cmd[0] == "ffmpeg":
        run_cmd = [cmd[0], "-progress", "pipe:1", "-nostats"] + cmd[1:]
        proc = subprocess.Popen(
            run_cmd,
            cwd=str(cwd) if cwd else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        stderr_lines: list[str] = []

        def _drain_stderr():
            assert proc.stderr is not None
            for line in proc.stderr:
                stderr_lines.append(line)

        t = threading.Thread(target=_drain_stderr, daemon=True)
        t.start()

        assert proc.stdout is not None
        for raw in proc.stdout:
            line = raw.strip()
            if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
                val_str = line.split("=", 1)[1]
                if val_str.lstrip("-").isdigit():
                    cur_sec = max(0.0, int(val_str) / 1_000_000.0)
                    ratio = min(max(cur_sec / total_duration, 0.0), 1.0)
                    progress_cb(ratio, stage_label)
            elif line == "progress=end":
                progress_cb(1.0, stage_label)

        ret = proc.wait()
        t.join(timeout=2.0)
        stderr_text = "".join(stderr_lines)
        if ret != 0:
            tail = "\n".join(stderr_text.splitlines()[-15:])
            raise RuntimeError(f"FFmpeg 執行失敗：\n{tail}")
        return stderr_text

    try:
        res = subprocess.run(
            cmd,
            cwd=str(cwd) if cwd else None,
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        return res.stderr or ""
    except subprocess.CalledProcessError as e:
        tail = "\n".join((e.stderr or "").splitlines()[-15:])
        raise RuntimeError(f"FFmpeg 執行失敗：\n{tail}") from e


def _has_audio_stream(video_path: str) -> bool:
    res = subprocess.run(
        [
            "ffprobe", "-v", "error", "-select_streams", "a",
            "-show_entries", "stream=codec_type", "-of", "csv=p=0", video_path,
        ],
        capture_output=True,
        text=True,
    )
    return bool(res.stdout.strip())


def _get_duration(video_path: str) -> float:
    res = subprocess.run(
        [
            "ffprobe", "-v", "error", "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1", video_path,
        ],
        capture_output=True,
        text=True,
    )
    try:
        return max(float(res.stdout.strip()), 0.1)
    except ValueError:
        return 1.0


def _get_video_duration(video_path: str) -> float:
    res = subprocess.run(
        [
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=duration",
            "-of", "default=noprint_wrappers=1:nokey=1", video_path,
        ],
        capture_output=True,
        text=True,
    )
    try:
        val = float(res.stdout.strip())
        if val >= 0.1:
            return val
    except ValueError:
        pass
    return _get_duration(video_path)


def _concat_copy(files: list[Path], out_path: Path, list_file: Path):
    concat_lines = [
        f"file '{nf.resolve().as_posix().replace(chr(39), chr(39) + chr(92) + chr(39) + chr(39))}'"
        for nf in files
    ]
    list_file.write_text("\n".join(concat_lines), encoding="utf-8")
    _run_ffmpeg([
        "ffmpeg", "-y", "-f", "concat", "-safe", "0",
        "-i", str(list_file), "-c", "copy", str(out_path),
    ])


def _xfade_batch(
    files: list[Path],
    out_path: Path,
    trans: float,
    temp_dir: Path,
    progress_cb: ProgressCallback | None = None,
    stage_label: str = "",
) -> float:
    """對一小批（<=8 支）統一規格後的片段執行淡入淡出轉場，回傳實際使用的重疊秒數 safe_t"""
    if len(files) == 1:
        shutil.copy2(files[0], out_path)
        return 0.0

    durations = [_get_video_duration(str(f)) for f in files]
    safe_t = round(min(trans, min(durations) / 3.0), 2)
    if safe_t < 0.1:
        _concat_copy(files, out_path, temp_dir / f"fallback_{out_path.stem}.txt")
        return 0.0

    cmd = ["ffmpeg", "-y"]
    for nf in files:
        cmd += ["-i", str(nf)]

    prep_v = [f"[{i}:v]fps=24,settb=1/24000,setpts=PTS-STARTPTS[v_in{i}]" for i in range(len(files))]
    prep_a = [
        f"[{i}:a]aresample=48000,apad,atrim=0:{durations[i]:.6f},asetpts=PTS-STARTPTS[a_in{i}]"
        for i in range(len(files))
    ]

    v_filters, a_filters = [], []
    prev_v, prev_a = "[v_in0]", "[a_in0]"
    total_dur = durations[0]

    for i in range(1, len(files)):
        offset = max(total_dur - safe_t, 0.01)
        out_v = f"[v{i}]"
        out_a = f"[a{i}]"
        v_filters.append(
            f"{prev_v}[v_in{i}]xfade=transition=fade:duration={safe_t}:offset={offset:.3f}{out_v}"
        )
        a_filters.append(f"{prev_a}[a_in{i}]acrossfade=d={safe_t}:c1=tri:c2=tri{out_a}")
        prev_v, prev_a = out_v, out_a
        total_dur = total_dur + durations[i] - safe_t

    filter_complex = ";".join(prep_v + prep_a + v_filters + a_filters)
    cmd += [
        "-filter_complex", filter_complex,
        "-map", prev_v, "-map", prev_a,
        "-c:v", "libx264", "-preset", "fast", "-crf", "12",
        "-video_track_timescale", "24000",
        "-c:a", "aac", "-ar", "48000", "-ac", "2", "-b:a", "192k",
        str(out_path),
    ]
    _run_ffmpeg(cmd, total_duration=total_dur, progress_cb=progress_cb, stage_label=stage_label)
    return safe_t


def _normalize_clip(
    src: Path,
    dest: Path,
    trim_start: float = 0.0,
    trim_end: float = 0.0,
    default_tail_cut: float = 0.0,
    crop_zoom: float = 1.0,
    aspect_ratio: str = "16:9",
    color_preset: str = "none",
    voice_path: Path | None = None,
    voice_mode: str = "replace",
    progress_cb: ProgressCallback | None = None,
    stage_label: str = "",
):
    src_dur = _get_video_duration(str(src))
    has_audio = _has_audio_stream(str(src))
    has_voice = bool(voice_path and voice_path.exists())
    target_w, target_h = ASPECT_DIMS.get(aspect_ratio, (1920, 1080))

    if trim_end > trim_start:
        target_dur = trim_end - trim_start
    elif default_tail_cut > 0:
        target_dur = max(src_dur - trim_start - default_tail_cut, 0.2)
    else:
        target_dur = max(src_dur - trim_start, 0.2)

    pad_dur = 0.0
    final_dur = target_dur
    if has_voice and voice_path and trim_end <= trim_start:
        voice_dur = _get_duration(str(voice_path))
        if voice_dur > target_dur + 0.05:
            final_dur = round(voice_dur + 0.10, 3)
            pad_dur = round(final_dur - target_dur, 3)

    cmd = ["ffmpeg", "-y"]
    if trim_start > 0:
        cmd += ["-ss", f"{trim_start:.3f}"]
    cmd += ["-i", str(src)]

    if has_voice and voice_path:
        cmd += ["-i", str(voice_path)]
    elif not has_audio:
        cmd += ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]

    if crop_zoom > 1.001:
        zw = int(round(target_w * crop_zoom))
        zh = int(round(target_h * crop_zoom))
        zw += zw % 2
        zh += zh % 2
        vf_parts = [
            f"scale={zw}:{zh}:force_original_aspect_ratio=increase",
            f"crop={target_w}:{target_h}",
        ]
    else:
        vf_parts = [
            f"scale={target_w}:{target_h}:force_original_aspect_ratio=decrease",
            f"pad={target_w}:{target_h}:(ow-iw)/2:(oh-ih)/2",
        ]

    vf_parts += ["setsar=1", "fps=24"]
    color_filter = COLOR_PRESETS.get(color_preset, "")
    if color_filter:
        vf_parts.append(color_filter)
    if pad_dur > 0:
        vf_parts.append(f"trim=duration={target_dur:.3f},setpts=PTS-STARTPTS")
        vf_parts.append(f"tpad=stop_mode=clone:stop_duration={pad_dur:.3f}")
    vf_parts.append("format=yuv420p")
    vf = ",".join(vf_parts)

    enc_tail = [
        "-c:v", "libx264", "-preset", "fast", "-crf", "15",
        "-video_track_timescale", "24000",
        "-c:a", "aac", "-ar", "48000", "-ac", "2", "-b:a", "192k",
        str(dest),
    ]

    if has_voice:
        if voice_mode == "mix" and has_audio:
            fc = (
                f"[0:v]{vf}[v_out];"
                f"[0:a]aresample=async=1:first_pts=0,apad,volume=0.20[a_orig];"
                f"[1:a]aresample=48000,aformat=channel_layouts=stereo,apad,volume=1.0[a_dub];"
                f"[a_orig][a_dub]amix=inputs=2:duration=first:normalize=0,apad[a_out]"
            )
            cmd += [
                "-filter_complex", fc,
                "-t", f"{final_dur:.3f}",
                "-shortest",
                "-map", "[v_out]", "-map", "[a_out]",
                *enc_tail,
            ]
        else:
            cmd += [
                "-vf", vf,
                "-t", f"{final_dur:.3f}",
                "-af", "aresample=48000,aformat=channel_layouts=stereo,apad",
                "-shortest",
                "-map", "0:v:0", "-map", "1:a:0",
                *enc_tail,
            ]
    elif has_audio:
        cmd += [
            "-vf", vf,
            "-t", f"{final_dur:.3f}",
            "-af", "aresample=async=1:first_pts=0,apad",
            "-shortest",
            "-map", "0:v:0", "-map", "0:a:0",
            *enc_tail,
        ]
    else:
        cmd += [
            "-vf", vf,
            "-t", f"{final_dur:.3f}",
            "-shortest",
            "-map", "0:v:0", "-map", "1:a:0",
            *enc_tail,
        ]

    _run_ffmpeg(cmd, total_duration=final_dur, progress_cb=progress_cb, stage_label=stage_label)


def _merge_batch_timelines(batch_timelines: list[list[dict]], file_durations: list[float], overlap: float) -> list[dict]:
    merged: list[dict] = []
    offset = 0.0
    for idx, (segs, dur) in enumerate(zip(batch_timelines, file_durations)):
        for seg in segs:
            new_seg = dict(seg)
            new_seg["start"] = round(seg["start"] + offset, 3)
            new_seg["end"] = round(seg["end"] + offset, 3)
            merged.append(new_seg)
        offset += dur - (overlap if idx < len(batch_timelines) - 1 else 0.0)
    return merged


def _build_clip_cache_sig(item: dict, aspect_ratio: str, color_preset: str) -> dict:
    src_p: Path = item["path"].resolve()
    st_src = src_p.stat()
    vp: Path | None = item.get("voice_path")
    voice_sig = None
    if vp and vp.exists():
        vp_res = vp.resolve()
        st_v = vp_res.stat()
        voice_sig = {
            "path": str(vp_res),
            "mtime_ns": st_v.st_mtime_ns,
            "size": st_v.st_size,
            "mode": item.get("voice_mode", "replace"),
        }
    return {
        "src": str(src_p),
        "src_mtime_ns": st_src.st_mtime_ns,
        "src_size": st_src.st_size,
        "ts": round(float(item.get("ts", 0.0)), 4),
        "te": round(float(item.get("te", 0.0)), 4),
        "tail_cut": round(float(item.get("tail_cut", 0.0)), 4),
        "zoom": round(float(item.get("zoom", 1.0)), 4),
        "aspect_ratio": aspect_ratio,
        "color_preset": color_preset,
        "voice": voice_sig,
    }


def assemble_master_video(
    shots: list[dict],
    work_dir: Path,
    aspect_ratio: str = "16:9",
    default_tail_cut: float = 0.0,
    transition_sec: float = 0.0,
    intro_path: Path | None = None,
    outro_path: Path | None = None,
    color_preset: str = "none",
    progress_cb: ProgressCallback | None = None,
) -> tuple[Path, Path]:
    """
    步驟 A：統一規格、音畫對齊、分批轉場，輸出無 BGM 乾淨母帶 trimmed/master_no_bgm.mp4
    與精確每鏡時間表 trimmed/shot_timeline.json。
    """
    if not check_ffmpeg():
        raise RuntimeError("找不到 FFmpeg！請先重新啟動 .bat 自動安裝。")

    trimmed_dir = work_dir / "trimmed"
    trimmed_dir.mkdir(parents=True, exist_ok=True)

    sequence: list[dict] = []
    if intro_path and intro_path.exists():
        sequence.append({
            "kind": "intro",
            "shot_id": None,
            "order_index": 0,
            "dialogue": "",
            "path": intro_path,
            "ts": 0.0,
            "te": 0.0,
            "tail_cut": 0.0,
            "zoom": 1.0,
        })

    for s in shots:
        if s.get("clip_path") and Path(s["clip_path"]).exists():
            vp_raw = (s.get("voice_path") or "").strip()
            vp = Path(vp_raw) if vp_raw and Path(vp_raw).exists() else None
            sequence.append({
                "kind": "shot",
                "shot_id": s.get("id"),
                "order_index": s.get("order_index", 0),
                "dialogue": s.get("dialogue", ""),
                "path": Path(s["clip_path"]),
                "ts": float(s.get("trim_start", 0.0)),
                "te": float(s.get("trim_end", 0.0)),
                "tail_cut": float(default_tail_cut),
                "zoom": float(s.get("crop_zoom", 1.0)),
                "voice_path": vp,
                "voice_mode": (s.get("voice_mode") or "replace").strip(),
            })

    if outro_path and outro_path.exists():
        sequence.append({
            "kind": "outro",
            "shot_id": None,
            "order_index": 9999,
            "dialogue": "",
            "path": outro_path,
            "ts": 0.0,
            "te": 0.0,
            "tail_cut": 0.0,
            "zoom": 1.0,
        })

    if not sequence:
        raise ValueError("目前沒有任何已匯入的影片片段可以合併！")

    total_clips = len(sequence)
    norm_files: list[Path] = []
    file_timelines: list[list[dict]] = []
    file_durations: list[float] = []

    for stale in trimmed_dir.glob("norm_*"):
        m = re.match(r"norm_(\d+)\.(mp4|meta\.json)$", stale.name)
        if m and int(m.group(1)) > total_clips:
            stale.unlink(missing_ok=True)

    for idx, item in enumerate(sequence, start=1):
        out_clip = trimmed_dir / f"norm_{idx:03d}.mp4"
        meta_file = trimmed_dir / f"norm_{idx:03d}.meta.json"
        sig = _build_clip_cache_sig(item, aspect_ratio, color_preset)

        cache_hit = False
        if out_clip.exists() and meta_file.exists():
            try:
                if json.loads(meta_file.read_text(encoding="utf-8")) == sig:
                    cache_hit = True
            except Exception:
                cache_hit = False

        if cache_hit:
            if progress_cb:
                progress_cb((idx / total_clips) * 0.70, f"步驟 A：沿用快取 ({idx}/{total_clips})")
        else:
            label = f"步驟 A：統一規格與音畫對齊 ({idx}/{total_clips})"

            def _clip_cb(r: float, lbl: str, i=idx - 1):
                if progress_cb:
                    overall = ((i + r) / total_clips) * 0.70
                    progress_cb(overall, lbl)

            vp = item.get("voice_path")
            _normalize_clip(
                src=item["path"].resolve(),
                dest=out_clip,
                trim_start=item["ts"],
                trim_end=item["te"],
                default_tail_cut=item["tail_cut"],
                crop_zoom=item["zoom"],
                aspect_ratio=aspect_ratio,
                color_preset=color_preset,
                voice_path=vp.resolve() if vp and vp.exists() else None,
                voice_mode=item.get("voice_mode", "replace"),
                progress_cb=_clip_cb if progress_cb else None,
                stage_label=label,
            )
            meta_file.write_text(json.dumps(sig, ensure_ascii=False), encoding="utf-8")

        dur = _get_duration(str(out_clip))
        norm_files.append(out_clip)
        file_durations.append(dur)
        file_timelines.append([{
            "kind": item["kind"],
            "shot_id": item["shot_id"],
            "order_index": item["order_index"],
            "dialogue": item["dialogue"],
            "trim_start": round(float(item.get("ts", 0.0)), 3),
            "start": 0.0,
            "end": round(dur, 3),
        }])

    master_path = trimmed_dir / "master_no_bgm.mp4"

    if transition_sec >= 0.1 and len(norm_files) > 1:
        current_files = norm_files
        current_timelines = file_timelines
        current_durations = file_durations
        round_idx = 0

        # 預估總批次數以便回報進度
        est_batches = 0
        rem = len(current_files)
        while rem > 1:
            b = math.ceil(rem / XFADE_BATCH_SIZE)
            est_batches += b
            rem = b
        done_batches = 0

        while len(current_files) > 1:
            round_idx += 1
            if len(current_files) <= XFADE_BATCH_SIZE:
                done_batches += 1
                lbl = f"步驟 A：合成淡入淡出轉場 ({done_batches}/{max(est_batches, 1)})"

                def _xf_cb(r: float, l: str, db=done_batches - 1, eb=max(est_batches, 1)):
                    if progress_cb:
                        progress_cb(0.70 + ((db + r) / eb) * 0.30, l)

                applied_t = _xfade_batch(
                    current_files,
                    master_path,
                    transition_sec,
                    trimmed_dir,
                    progress_cb=_xf_cb if progress_cb else None,
                    stage_label=lbl,
                )
                current_timelines = [_merge_batch_timelines(current_timelines, current_durations, applied_t)]
                current_durations = [_get_duration(str(master_path))]
                current_files = [master_path]
            else:
                next_files, next_timelines, next_durations = [], [], []
                for b_idx in range(0, len(current_files), XFADE_BATCH_SIZE):
                    done_batches += 1
                    chunk = current_files[b_idx : b_idx + XFADE_BATCH_SIZE]
                    chunk_tl = current_timelines[b_idx : b_idx + XFADE_BATCH_SIZE]
                    chunk_dur = current_durations[b_idx : b_idx + XFADE_BATCH_SIZE]
                    chunk_out = trimmed_dir / f"xfade_r{round_idx}_b{b_idx // XFADE_BATCH_SIZE:03d}.mp4"
                    lbl = f"步驟 A：分批淡入淡出轉場 ({done_batches}/{max(est_batches, 1)})"

                    def _chunk_cb(r: float, l: str, db=done_batches - 1, eb=max(est_batches, 1)):
                        if progress_cb:
                            progress_cb(0.70 + ((db + r) / eb) * 0.30, l)

                    applied_t = _xfade_batch(
                        chunk,
                        chunk_out,
                        transition_sec,
                        trimmed_dir,
                        progress_cb=_chunk_cb if progress_cb else None,
                        stage_label=lbl,
                    )
                    next_files.append(chunk_out)
                    next_timelines.append(_merge_batch_timelines(chunk_tl, chunk_dur, applied_t))
                    next_durations.append(_get_duration(str(chunk_out)))
                current_files = next_files
                current_timelines = next_timelines
                current_durations = next_durations

        for tmp_xf in trimmed_dir.glob("xfade_r*_b*.mp4"):
            tmp_xf.unlink(missing_ok=True)
        for tmp_fb in trimmed_dir.glob("fallback_*.txt"):
            tmp_fb.unlink(missing_ok=True)

        final_segments = current_timelines[0]
        total_duration = current_durations[0]
    else:
        if progress_cb:
            progress_cb(0.85, "步驟 A：無損硬切串接乾淨母帶...")
        _concat_copy(norm_files, master_path, trimmed_dir / "concat_list.txt")
        final_segments = _merge_batch_timelines(file_timelines, file_durations, 0.0)
        total_duration = _get_duration(str(master_path))

    timeline_path = trimmed_dir / "shot_timeline.json"
    timeline_data = {
        "aspect_ratio": aspect_ratio,
        "total_duration": round(total_duration, 3),
        "transition_sec": float(transition_sec),
        "segments": final_segments,
    }
    timeline_path.write_text(json.dumps(timeline_data, ensure_ascii=False, indent=2), encoding="utf-8")

    if progress_cb:
        progress_cb(1.0, "步驟 A 完成！")

    return master_path, timeline_path


def parse_loudnorm_stats(stderr_text: str) -> dict | None:
    """從 FFmpeg loudnorm Pass 1 的 stderr 中解析量測 JSON，若為純靜音或無效數值則回傳 None"""
    matches = re.findall(r"\{[^{}]*\"input_i\"[^{}]*\}", stderr_text, re.DOTALL)
    if not matches:
        return None
    try:
        data = json.loads(matches[-1])
        required = ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset")
        for key in required:
            val = float(data[key])
            if not math.isfinite(val):
                return None
        return data
    except Exception:
        return None


def package_final_video(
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
    progress_cb: ProgressCallback | None = None,
) -> Path:
    """
    步驟 B（單次最終封裝）：降噪 ＋ BGM 人聲閃避混音 ＋ 兩階段 -14 LUFS 響度標準化 ＋
    角落 PNG Logo ＋ 動態繁體字幕，一次編碼輸出最終成片。
    """
    if not check_ffmpeg():
        raise RuntimeError("找不到 FFmpeg！請先重新啟動 .bat 自動安裝。")
    if not master_path.exists():
        raise FileNotFoundError(f"找不到乾淨母帶：{master_path}")

    work_dir = output_path.parent
    work_dir.mkdir(parents=True, exist_ok=True)

    use_bgm = bool(bgm_path and bgm_path.exists())
    use_logo = bool(logo_path and logo_path.exists())
    use_ass = bool(ass_path and ass_path.exists())

    temp_ass = work_dir / "_tmp_pkg_sub.ass"
    temp_logo = work_dir / f"_tmp_pkg_logo{logo_path.suffix if use_logo and logo_path else '.png'}"
    temp_out = work_dir / "_tmp_pkg_out.mp4"

    if use_ass and ass_path:
        shutil.copy2(ass_path, temp_ass)
    if use_logo and logo_path:
        shutil.copy2(logo_path, temp_logo)

    master_dur = _get_duration(str(master_path))

    try:
        # 1. 組裝音訊前處理鏈 [a_pre]
        audio_filters: list[str] = []
        voice_src = "[0:a]"
        if denoise_enabled:
            audio_filters.append("[0:a]afftdn=nf=-25[a_dn]")
            voice_src = "[a_dn]"

        if use_bgm:
            bgm_idx = 1
            if audio_ducking:
                audio_filters.append(f"{voice_src}asplit=2[main_a][sc_raw]")
                audio_filters.append("[sc_raw]highpass=f=250,lowpass=f=3000[sc]")
                audio_filters.append(f"[{bgm_idx}:a]volume={bgm_volume}[bgm_raw]")
                audio_filters.append(
                    "[bgm_raw][sc]sidechaincompress=threshold=0.05:ratio=5:attack=150:release=800[bgm_duck]"
                )
                audio_filters.append("[main_a][bgm_duck]amix=inputs=2:duration=first:normalize=0[a_pre]")
            else:
                audio_filters.append(f"[{bgm_idx}:a]volume={bgm_volume}[bgm]")
                audio_filters.append(f"{voice_src}[bgm]amix=inputs=2:duration=first:normalize=0[a_pre]")
            pre_out = "[a_pre]"
        else:
            if denoise_enabled:
                pre_out = "[a_dn]"
            else:
                audio_filters.append("[0:a]anull[a_pre]")
                pre_out = "[a_pre]"

        # 2. 兩階段 loudnorm 第一階段：純音訊量測
        loudnorm_filter = ""
        if loudnorm_enabled:
            if progress_cb:
                progress_cb(0.05, "步驟 B：第 1 階段量測全片音訊響度 (-14 LUFS)...")
            pass1_cmd = ["ffmpeg", "-y", "-i", str(master_path.resolve())]
            if use_bgm and bgm_path:
                pass1_cmd += ["-stream_loop", "-1", "-i", str(bgm_path.resolve())]
            pass1_fc = ";".join(
                audio_filters + [f"{pre_out}loudnorm=I=-14:TP=-1.5:LRA=11:print_format=json[a_meas]"]
            )
            pass1_cmd += [
                "-vn",
                "-filter_complex", pass1_fc,
                "-map", "[a_meas]",
                "-f", "null", "-",
            ]
            stderr_p1 = _run_ffmpeg(pass1_cmd)
            stats = parse_loudnorm_stats(stderr_p1)
            if stats:
                loudnorm_filter = (
                    f"loudnorm=I=-14:TP=-1.5:LRA=11:"
                    f"measured_I={stats['input_i']}:"
                    f"measured_TP={stats['input_tp']}:"
                    f"measured_LRA={stats['input_lra']}:"
                    f"measured_thresh={stats['input_thresh']}:"
                    f"offset={stats['target_offset']}:"
                    f"linear=true:print_format=summary"
                )
            elif "-inf" not in stderr_p1.lower():
                loudnorm_filter = "loudnorm=I=-14:TP=-1.5:LRA=11"

        # 3. 最終單次封裝 Pass 2
        pass2_cmd = ["ffmpeg", "-y", "-i", str(master_path.resolve())]
        next_in = 1
        logo_idx = -1
        if use_bgm and bgm_path:
            pass2_cmd += ["-stream_loop", "-1", "-i", str(bgm_path.resolve())]
            next_in += 1
        if use_logo:
            pass2_cmd += ["-i", temp_logo.name]
            logo_idx = next_in

        fc_parts = list(audio_filters)
        if loudnorm_filter:
            fc_parts.append(f"{pre_out}{loudnorm_filter}[a_final]")
            a_map = "[a_final]"
        else:
            a_map = pre_out

        need_video_encode = use_logo or use_ass
        v_map = "0:v"
        if need_video_encode:
            v_cur = "[0:v]"
            if use_logo:
                pos_expr = LOGO_POSITIONS.get(logo_position, LOGO_POSITIONS["top_right"])
                fc_parts.append(f"[{logo_idx}:v]scale={int(logo_scale_width)}:-1[logo_s]")
                fc_parts.append(f"{v_cur}[logo_s]overlay={pos_expr}[v_logo]")
                v_cur = "[v_logo]"
            if use_ass:
                fc_parts.append(f"{v_cur}ass={temp_ass.name}[v_sub]")
                v_cur = "[v_sub]"
            v_map = v_cur

        pass2_cmd += [
            "-filter_complex", ";".join(fc_parts),
            "-map", v_map,
            "-map", a_map,
        ]
        if need_video_encode:
            pass2_cmd += ["-c:v", "libx264", "-preset", "fast", "-crf", "18", "-pix_fmt", "yuv420p"]
        else:
            pass2_cmd += ["-c:v", "copy"]

        pass2_cmd += [
            "-c:a", "aac", "-ar", "48000", "-ac", "2", "-b:a", "192k",
            "-movflags", "+faststart",
            temp_out.name,
        ]

        def _p2_cb(r: float, lbl: str):
            if progress_cb:
                progress_cb(0.15 + r * 0.85, lbl)

        _run_ffmpeg(
            pass2_cmd,
            cwd=work_dir,
            total_duration=master_dur,
            progress_cb=_p2_cb if progress_cb else None,
            stage_label="步驟 B：單次封裝最終成片（混音 / 響度 / Logo / 字幕）...",
        )
        shutil.move(str(temp_out), str(output_path))
    finally:
        for p in (temp_ass, temp_logo, temp_out):
            if p.exists():
                p.unlink()

    if progress_cb:
        progress_cb(1.0, "步驟 B 封裝完成！")

    return output_path
