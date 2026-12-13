from datetime import datetime
import math
import os
from pathlib import Path
import shutil
import streamlit as st

from core.file_utils import (
    ScannedVideoFile,
    clear_saved_api_key,
    detect_duplicate_target_orders,
    extract_shot_number,
    find_latest_downloaded_video,
    format_file_age,
    format_file_size,
    load_saved_api_key,
    plan_batch_video_matches,
    save_api_key_to_env,
    scan_video_candidates,
)
from core.protocols import (
    AIEngineProtocol,
    DBProtocol,
    SubtitleEngineProtocol,
    VideoEngineProtocol,
)
from core.shot_logic import (
    batch_generate_missing_keyframes,
    commit_batch_clip_imports,
    delete_shot_clip as core_delete_shot_clip,
    delete_shot_keyframe as core_delete_shot_keyframe,
    delete_shot_voice as core_delete_shot_voice,
    delete_shot_with_files,
    get_project_inbox_dir,
    load_imported_download_fingerprints,
    persist_project_media_file,
    resolve_continuity_ref_image,
    should_default_scene_continuity,
    sync_continuity_checkbox_state,
)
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
    should_burn_subtitles,
)

ENV_PATH = Path(__file__).parent / ".env"

ASSET_TYPE_LABELS = {
    "character": "👤 角色",
    "prop": "📦 道具/家電",
    "location": "🏠 場景",
}
LABEL_TO_ASSET_TYPE = {v: k for k, v in ASSET_TYPE_LABELS.items()}

PROMPT_MODE_OPTIONS = [
    "智慧推薦（有首幀圖→圖生影；無→多圖參考）",
    "🖼️ 首幀生圖（文生圖 / 多圖合成）",
    "🎬 首幀圖生影（極簡動態）",
    "🧩 Flow 多圖參考（Ingredients）",
    "📝 純文字生影（無參考圖）",
]
PROMPT_MODE_MAP = {
    "智慧推薦（有首幀圖→圖生影；無→多圖參考）": "auto",
    "🖼️ 首幀生圖（文生圖 / 多圖合成）": "keyframe_image",
    "🎬 首幀圖生影（極簡動態）": "i2v_motion",
    "🧩 Flow 多圖參考（Ingredients）": "ingredients_video",
    "📝 純文字生影（無參考圖）": "text_only",
}
SHOT_QUICK_MODES = {
    "依全域設定": "global",
    "🖼️ 首幀生圖": "keyframe_image",
    "🎬 圖生影": "i2v_motion",
    "🧩 多圖參考": "ingredients_video",
}


def _on_save_api_key() -> None:
    val = st.session_state.get("gemini_api_key_input", "").strip()
    if not val:
        st.session_state["_api_key_notice"] = ("warning", "請先輸入 API Key 再儲存。")
        return
    save_api_key_to_env(val, ENV_PATH)
    st.session_state["_api_key_notice"] = (
        "success",
        "已儲存 API Key 至本機 .env，下次開啟會自動載入。",
    )


def _on_clear_api_key() -> None:
    clear_saved_api_key(ENV_PATH)
    st.session_state["gemini_api_key_input"] = ""
    st.session_state["_api_key_notice"] = ("info", "已清除欄位與本機儲存的 API Key。")


def open_windows_folder(folder_path: Path):
    folder_path.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        os.startfile(str(folder_path))
    else:
        st.info(f"資料夾路徑：{folder_path.resolve()}")


def delete_shot_keyframe(db: DBProtocol, shot_id: int, kf_path: str):
    core_delete_shot_keyframe(db, shot_id, kf_path)
    ver_key = f"kf_ver_{shot_id}"
    st.session_state[ver_key] = st.session_state.get(ver_key, 0) + 1


def delete_shot_voice(db: DBProtocol, shot_id: int, voice_path: str):
    core_delete_shot_voice(db, shot_id, voice_path)
    ver_key = f"voice_ver_{shot_id}"
    st.session_state[ver_key] = st.session_state.get(ver_key, 0) + 1


def delete_shot_clip(db: DBProtocol, shot_id: int, clip_path: str):
    core_delete_shot_clip(db, shot_id, clip_path)
    ver_key = f"up_ver_{shot_id}"
    st.session_state[ver_key] = st.session_state.get(ver_key, 0) + 1


def persist_project_media(
    db: DBProtocol,
    proj: dict,
    field_name: str,
    uploaded_file,
    subdir: str = "media",
) -> Path | None:
    """持久化儲存專案媒體檔案 (BGM / Intro / Outro / Logo) 並寫入 SQLite"""
    sig_key = f"_media_sig_{proj['id']}_{field_name}"

    if uploaded_file is not None:
        sig = f"{uploaded_file.name}:{uploaded_file.size}"
        if st.session_state.get(sig_key) != sig:
            dest = persist_project_media_file(
                db=db,
                proj_id=proj["id"],
                field_name=field_name,
                filename=uploaded_file.name,
                data=uploaded_file.getvalue(),
                subdir=subdir,
            )
            st.session_state[sig_key] = sig
            return dest

    saved = (proj.get(field_name) or "").strip()
    return Path(saved) if saved and Path(saved).exists() else None


# ==========================================
# 分頁 3 單鏡卡片 Fragment（局部刷新，不拖慢全頁）
# ==========================================
@st.fragment
def render_shot_card(
    shot_id: int,
    proj_id: int,
    style_prompt: str,
    proj_ratio: str,
    default_tail_cut: float,
    lang_mode: str,
    global_prompt_mode: str,
    dlg_mode: str,
    api_key: str,
    image_model_name: str,
    char_map: dict[int, dict],
    clips_dir: Path,
    kf_dir: Path,
    voices_dir: Path,
    ai_engine: AIEngineProtocol,
    video_engine: VideoEngineProtocol,
    db: DBProtocol,
    subtitle_engine: SubtitleEngineProtocol,
):
    shot = db.get_shot(shot_id)
    if not shot:
        return

    has_clip = bool(shot["clip_path"] and Path(shot["clip_path"]).exists())
    badge = "✅ 已收片" if has_clip else "⏳ 待生片"
    src_tag = shot.get("source_ai") or "Google Flow"
    scene_tag = (shot.get("scene_id") or "").strip() or f"S{shot['order_index']:02d}"
    dur_tag = float(shot.get("duration_sec") or 5.0)
    loc_id = shot.get("location_id")
    loc_name = char_map[loc_id]["name"] if (loc_id is not None and loc_id in char_map) else "未綁定場景"
    char_names = ", ".join(char_map[cid]["name"] for cid in shot["character_ids"] if cid in char_map) or "無固定角色"

    shot_include_dlg, offscreen_dlg = resolve_shot_dialogue_mode(
        shot.get("dialogue_mode"),
        dlg_mode,
        src_tag,
    )

    force_lang = None
    if lang_mode == "強制英文":
        force_lang = "en"
    elif lang_mode == "強制中文":
        force_lang = "zh"

    kf_path = (shot.get("keyframe_path") or "").strip()
    has_kf = bool(kf_path and Path(kf_path).exists())

    with st.expander(
        f"第 {shot['order_index']:02d} 鏡 [{scene_tag}・{dur_tag:.0f}s・{loc_name}] | {badge} | [{src_tag}] | {char_names} | {shot['dialogue'][:18]}",
        expanded=not has_clip,
    ):
        left, right = st.columns([3, 2])
        with left:
            quick_choice = st.segmented_control(
                "Prompt 模式切換",
                list(SHOT_QUICK_MODES.keys()),
                default="依全域設定",
                key=f"qmode_{shot_id}",
            ) or "依全域設定"
            picked_quick = SHOT_QUICK_MODES[quick_choice]
            if picked_quick != "global":
                eff_mode = picked_quick
            elif global_prompt_mode == "auto":
                eff_mode = "i2v_motion" if has_kf else "ingredients_video"
            else:
                eff_mode = global_prompt_mode

            for w_msg in ai_engine.detect_shot_warnings(shot, char_map, shot_include_dlg):
                st.warning(w_msg)

            st.markdown(f"**📋 1. 一鍵複製 Prompt（`{ai_engine.PROMPT_MODES.get(eff_mode, eff_mode)}`）：**")
            st.caption(build_duration_hints(dur_tag)["caption"])
            prompt_text = ai_engine.build_platform_prompt(
                style_prompt=style_prompt,
                shot=shot,
                char_map=char_map,
                source_ai=src_tag,
                lang=force_lang,
                include_dialogue=shot_include_dlg,
                aspect_ratio=proj_ratio,
                prompt_mode=eff_mode,
                offscreen_dialogue=offscreen_dlg,
            )
            st.code(prompt_text, language=None)

            # 建議上傳的參考圖清單（固定場景優先 + 出場角色）
            rec_refs = ai_engine.get_recommended_refs(shot, char_map)
            if rec_refs:
                st.caption("🧩 本鏡建議上傳參考圖（場景圖 + 角色/道具圖）：")
                ref_cols = st.columns(len(rec_refs))
                for rc, asset in zip(ref_cols, rec_refs):
                    a_type = ASSET_TYPE_LABELS.get(asset.get("asset_type") or "character", "👤 角色")
                    rc.caption(f"{a_type} {asset['name']}")
                    if asset["ref_images"] and Path(asset["ref_images"][0]).exists():
                        rc.image(asset["ref_images"][0], width=105)
                    if rc.button("📂 圖夾", key=f"f_s{shot_id}_c{asset['id']}"):
                        open_windows_folder(db.get_asset_dir(asset["id"], asset.get("project_id")))
            else:
                st.info("本鏡尚未綁定場景或角色，建議點下方「✏️ 微調分鏡」補勾選場景與角色。")

            # 關鍵幀首圖：手動上傳 + 擷取上一鏡尾幀 + API 一鍵合成
            kf_ver_key = f"kf_ver_{shot_id}"
            kf_ver = st.session_state.get(kf_ver_key, 0)
            prev_shot = db.get_previous_shot(proj_id, shot["order_index"])
            has_prev_clip = bool(prev_shot and prev_shot.get("clip_path") and Path(prev_shot["clip_path"]).exists())

            kf_btn1, kf_btn2, kf_btn3 = st.columns(3)
            with kf_btn1:
                with st.popover("🖼️ 手動上傳／管理首幀"):
                    kf_up = st.file_uploader(
                        "上傳靜態分鏡首幀圖（Frames to Video 用）",
                        type=["png", "jpg", "jpeg", "webp"],
                        key=f"kf_up_{shot_id}_{kf_ver}",
                    )
                    if kf_up and st.button("💾 儲存本鏡關鍵幀", key=f"kf_save_{shot_id}"):
                        dest_kf = kf_dir / f"shot_{shot['order_index']:03d}_id{shot_id}{Path(kf_up.name).suffix or '.png'}"
                        dest_kf.write_bytes(kf_up.getvalue())
                        if has_kf:
                            try:
                                old_kf = Path(kf_path)
                                if old_kf.resolve() != dest_kf.resolve():
                                    old_kf.unlink(missing_ok=True)
                            except OSError:
                                pass
                        db.update_shot(shot_id, keyframe_path=str(dest_kf))
                        st.session_state[kf_ver_key] = kf_ver + 1
                        st.rerun(scope="fragment")
                    if has_kf:
                        st.divider()
                        st.caption(f"目前已儲存：`{Path(kf_path).name}`")
                        if st.button("🗑️ 刪除此關鍵幀圖", key=f"kf_del_pop_{shot_id}"):
                            delete_shot_keyframe(db, shot_id, kf_path)
                            st.rerun(scope="fragment")

            with kf_btn2:
                if st.button(
                    "⏭️ 擷取上一鏡尾幀",
                    disabled=not has_prev_clip,
                    help="同機位連戲專用：從上一鏡已收片影片的最後一幀擷取高清畫面作為本鏡首幀圖",
                    key=f"kf_prev_{shot_id}",
                ):
                    if prev_shot:
                        dest_kf = kf_dir / f"shot_{shot['order_index']:03d}_id{shot_id}.jpg"
                        try:
                            video_engine.extract_last_frame(
                                video_path=Path(prev_shot["clip_path"]),
                                output_image_path=dest_kf,
                                trim_start=float(prev_shot.get("trim_start") or 0.0),
                                trim_end=float(prev_shot.get("trim_end") or 0.0),
                                default_tail_cut=default_tail_cut,
                            )
                            if has_kf:
                                try:
                                    old_kf = Path(kf_path)
                                    if old_kf.resolve() != dest_kf.resolve():
                                        old_kf.unlink(missing_ok=True)
                                except OSError:
                                    pass
                            db.update_shot(shot_id, keyframe_path=str(dest_kf))
                            st.session_state[kf_ver_key] = kf_ver + 1
                            st.rerun(scope="fragment")
                        except Exception as e:
                            st.error(f"擷取尾幀失敗：{e}")

            with kf_btn3:
                has_prev_visual = bool(
                    prev_shot and (
                        (prev_shot.get("clip_path") and Path(prev_shot["clip_path"]).exists())
                        or (prev_shot.get("keyframe_path") and Path(prev_shot["keyframe_path"]).exists())
                    )
                )
                cont_key = sync_continuity_checkbox_state(
                    st.session_state,
                    shot_id=shot_id,
                    has_prev_visual=has_prev_visual,
                    default_enabled=should_default_scene_continuity(shot, prev_shot),
                )
                use_continuity = st.checkbox(
                    "🔗 同場連戲參考",
                    disabled=not has_prev_visual,
                    help="自動帶入上一鏡尾幀（無尾幀則用上一鏡首幀）作為光影／色溫／陳設連戲參考",
                    key=cont_key,
                )
                preview_cont_path = None
                if use_continuity and prev_shot:
                    try:
                        preview_cont_path = resolve_continuity_ref_image(
                            prev_shot,
                            kf_dir=kf_dir,
                            video_engine=video_engine,
                            default_tail_cut=default_tail_cut,
                        )
                    except Exception:
                        pkf = (prev_shot.get("keyframe_path") or "").strip()
                        preview_cont_path = pkf if (pkf and Path(pkf).exists()) else None

                ref_plan = prioritize_keyframe_refs(
                    shot,
                    char_map,
                    max_refs=4,
                    check_exists=True,
                    continuity_ref_path=preview_cont_path,
                )

                if st.button("🎨 API 一鍵生成首幀圖", key=f"kf_gen_{shot_id}"):
                    if not api_key:
                        st.error("請先在左側欄填入 Gemini API Key！")
                    else:
                        kf_prompt = ai_engine.build_platform_prompt(
                            style_prompt=style_prompt,
                            shot=shot,
                            char_map=char_map,
                            source_ai="Google Flow",
                            lang="en",
                            include_dialogue=False,
                            aspect_ratio=proj_ratio,
                            prompt_mode="keyframe_image",
                        )
                        cont_path = (
                            resolve_continuity_ref_image(
                                prev_shot,
                                kf_dir=kf_dir,
                                video_engine=video_engine,
                                default_tail_cut=default_tail_cut,
                            )
                            if use_continuity
                            else None
                        )
                        exec_plan = prioritize_keyframe_refs(
                            shot,
                            char_map,
                            max_refs=4,
                            check_exists=True,
                            continuity_ref_path=cont_path,
                        )
                        dest_kf = kf_dir / f"shot_{shot['order_index']:03d}_id{shot_id}.png"
                        with st.spinner(f"正在以 {image_model_name} 合成首幀圖..."):
                            try:
                                ai_engine.generate_keyframe_image(
                                    api_key=api_key,
                                    image_model=image_model_name,
                                    prompt_text=kf_prompt,
                                    ref_image_paths=exec_plan["ref_paths"],
                                    aspect_ratio=proj_ratio,
                                    output_path=dest_kf,
                                    continuity_ref_path=cont_path,
                                )
                                db.update_shot(shot_id, keyframe_path=str(dest_kf))
                                st.session_state[kf_ver_key] = kf_ver + 1
                                st.rerun(scope="fragment")
                            except Exception as e:
                                st.error(f"首幀生圖失敗：{e}")

            if ref_plan["truncated"]:
                dropped_names = "、".join(a["name"] for a in ref_plan["dropped_assets"])
                st.warning(
                    f"⚠️ 本鏡候選參考圖共 {ref_plan['total_candidates']} 張，已依「場景 → 發話者 → 首幀提及」排序取前 4 張送出（略過：{dropped_names}）。"
                )
                sent_items: list[tuple[str, str]] = []
                if ref_plan["continuity_ref_path"]:
                    sent_items.append(("🔗 上一鏡連戲", ref_plan["continuity_ref_path"]))
                for a in ref_plan["selected_assets"]:
                    sent_items.append((a["name"], a["ref_images"][0]))
                if sent_items:
                    sent_cols = st.columns(len(sent_items))
                    for sc_col, (lbl, img_p) in zip(sent_cols, sent_items):
                        sc_col.caption(lbl)
                        if Path(img_p).exists():
                            sc_col.image(img_p, width=90)

            if has_kf:
                st.image(kf_path, caption=f"第 {shot['order_index']:02d} 鏡鎖定首幀圖（推薦切換為「🎬 圖生影」模式）", width=300)
                if st.button("🗑️ 刪除本鏡首幀圖", key=f"kf_del_{shot_id}"):
                    delete_shot_keyframe(db, shot_id, kf_path)
                    st.rerun(scope="fragment")

            # 微調分鏡與排序控制
            act_c1, act_c2, act_c3, act_c4, act_c5 = st.columns([2, 1, 1, 1, 1])
            with act_c1.popover("✏️ 微調分鏡 / 補勾角色場景"):
                all_asset_opts = [f"{cid}: {c['name']}" for cid, c in char_map.items()]
                loc_sel_opts = ["（無固定場景）"] + all_asset_opts
                cur_loc_str = f"{loc_id}: {char_map[loc_id]['name']}" if (loc_id is not None and loc_id in char_map) else "（無固定場景）"
                loc_idx = loc_sel_opts.index(cur_loc_str) if cur_loc_str in loc_sel_opts else 0
                new_loc_str = st.selectbox("固定場景 (location_id)", loc_sel_opts, index=loc_idx, key=f"eloc_{shot_id}")

                cur_char_strs = [f"{cid}: {char_map[cid]['name']}" for cid in shot["character_ids"] if cid in char_map]
                new_char_strs = st.multiselect("出場角色 / 道具", all_asset_opts, default=cur_char_strs, key=f"echars_{shot_id}")

                sp_id = shot.get("speaker_id")
                sp_sel_opts = ["（自動偵測／無指定）"] + all_asset_opts
                cur_sp_str = f"{sp_id}: {char_map[sp_id]['name']}" if (sp_id is not None and sp_id in char_map) else "（自動偵測／無指定）"
                sp_idx = sp_sel_opts.index(cur_sp_str) if cur_sp_str in sp_sel_opts else 0
                new_sp_str = st.selectbox("本鏡發話者 (speaker_id)", sp_sel_opts, index=sp_idx, key=f"esp_{shot_id}")

                dmode_labels = {
                    "global": "沿用全域設定",
                    "on_screen": "畫內開口對嘴 (on-screen)",
                    "off_screen": "畫外音 (off-screen)",
                    "mute": "靜音／不附台詞 (mute)",
                }
                dmode_keys = list(dmode_labels.keys())
                cur_dmode = (shot.get("dialogue_mode") or "global").strip()
                dmode_idx = dmode_keys.index(cur_dmode) if cur_dmode in dmode_keys else 0
                new_dmode = st.selectbox(
                    "單鏡台詞模式 (dialogue_mode)",
                    dmode_keys,
                    index=dmode_idx,
                    format_func=lambda k: dmode_labels[k],
                    key=f"edmode_{shot_id}",
                )

                new_scene_id = st.text_input("場次編號", value=scene_tag, key=f"scid_{shot_id}")
                new_dur = st.number_input("預估秒數", min_value=1.0, max_value=30.0, value=dur_tag, step=0.5, key=f"dur_{shot_id}")
                new_scene_set = st.text_area("Scene (英文場景氛圍)", value=shot.get("scene_setting") or "", height=68, key=f"sset_{shot_id}")
                new_start_kf = st.text_area("第 0 秒首幀起始畫面 (start_frame_prompt, 英文)", value=shot.get("start_frame_prompt") or "", height=68, key=f"skf_{shot_id}")
                new_act = st.text_area("Action (英文動態過程)", value=shot["action_prompt"], key=f"act_{shot_id}")
                new_act_zh = st.text_area("動作畫面 (中文)", value=shot.get("action_prompt_zh") or "", key=f"actzh_{shot_id}")
                new_cam = st.text_input("Camera", value=shot["camera_movement"], key=f"cam_{shot_id}")
                new_dlg = st.text_input("台詞", value=shot["dialogue"], key=f"dlg_{shot_id}")
                if st.button("儲存修改", type="primary", key=f"save_s_{shot_id}"):
                    parsed_loc = int(new_loc_str.split(":")[0]) if new_loc_str != "（無固定場景）" else None
                    parsed_chars = [int(s.split(":")[0]) for s in new_char_strs]
                    parsed_sp = int(new_sp_str.split(":")[0]) if new_sp_str != "（自動偵測／無指定）" else None
                    db.update_shot(
                        shot_id,
                        location_id=parsed_loc,
                        character_ids=parsed_chars,
                        speaker_id=parsed_sp,
                        dialogue_mode=new_dmode,
                        scene_id=new_scene_id.strip(),
                        duration_sec=new_dur,
                        scene_setting=new_scene_set,
                        start_frame_prompt=new_start_kf,
                        action_prompt=new_act,
                        action_prompt_zh=new_act_zh,
                        camera_movement=new_cam,
                        dialogue=new_dlg,
                    )
                    st.rerun(scope="fragment")

            if act_c2.button("⬆️", help="上移一鏡", key=f"up_s_{shot_id}"):
                if db.move_shot(shot_id, -1):
                    st.rerun(scope="app")
            if act_c3.button("⬇️", help="下移一鏡", key=f"dn_s_{shot_id}"):
                if db.move_shot(shot_id, 1):
                    st.rerun(scope="app")
            if act_c4.button("➕", help="在後方插入一鏡", key=f"ins_s_{shot_id}"):
                db.add_single_shot(
                    proj_id,
                    order_index=shot["order_index"] + 1,
                    scene_id=scene_tag,
                    location_id=loc_id,
                )
                st.rerun(scope="app")
            with act_c5.popover("🗑️"):
                st.caption("刪除後其餘鏡號將自動重新編號。")
                if st.button("確認刪除", type="primary", key=f"del_s_{shot_id}"):
                    delete_shot_with_files(db, shot_id)
                    st.rerun(scope="app")

        with right:
            st.markdown("**📥 2. 匯入影片與跨平台處理設定：**")
            ai_sources = ai_engine.AI_PLATFORMS
            cur_src_idx = ai_sources.index(src_tag) if src_tag in ai_sources else 0
            new_src = st.selectbox("本鏡生片來源", ai_sources, index=cur_src_idx, key=f"src_{shot_id}")

            cur_zoom = float(shot.get("crop_zoom") or 1.0)
            new_zoom = st.slider(
                "去角落浮水印縮放倍率（1.00=原圖；免費版建議 1.08~1.12）",
                min_value=1.00,
                max_value=1.20,
                value=cur_zoom,
                step=0.02,
                key=f"zoom_{shot_id}",
            )
            if new_src != src_tag or abs(new_zoom - cur_zoom) > 1e-4:
                db.update_shot(shot_id, source_ai=new_src, crop_zoom=round(new_zoom, 2))
                if new_src != src_tag:
                    st.rerun(scope="fragment")

            latest_dl = find_latest_downloaded_video()
            if latest_dl:
                st.caption(f"📁 下載夾最新：`{latest_dl.name}`（{format_file_age(latest_dl)}）")
            else:
                st.caption("📁 下載資料夾尚無影片檔案")

            if st.button("⚡ 抓『下載』資料夾最新影片", key=f"grab_{shot_id}", type="primary"):
                if not latest_dl:
                    st.error("找不到下載影片！")
                else:
                    dest = clips_dir / f"shot_{shot['order_index']:03d}_id{shot_id}{latest_dl.suffix}"
                    if has_clip:
                        try:
                            old_clip = Path(shot["clip_path"])
                            if old_clip.resolve() != dest.resolve():
                                old_clip.unlink(missing_ok=True)
                        except OSError:
                            pass
                    shutil.copyfile(latest_dl, dest)
                    os.utime(dest, None)
                    db.update_shot(shot_id, clip_path=str(dest))
                    if not has_clip:
                        st.rerun(scope="app")
                    st.rerun(scope="fragment")

            up_ver_key = f"up_ver_{shot_id}"
            up_ver = st.session_state.get(up_ver_key, 0)
            up_vid = st.file_uploader("或手動拖曳單支影片", type=["mp4", "mov", "webm"], key=f"up_{shot_id}_{up_ver}")
            if up_vid and st.button("💾 儲存拖曳影片", key=f"save_up_{shot_id}"):
                dest = clips_dir / f"shot_{shot['order_index']:03d}_id{shot_id}{Path(up_vid.name).suffix or '.mp4'}"
                if has_clip:
                    try:
                        old_clip = Path(shot["clip_path"])
                        if old_clip.resolve() != dest.resolve():
                            old_clip.unlink(missing_ok=True)
                    except OSError:
                        pass
                dest.write_bytes(up_vid.getvalue())
                db.update_shot(shot_id, clip_path=str(dest))
                st.session_state[up_ver_key] = up_ver + 1
                if not has_clip:
                    st.rerun(scope="app")
                st.rerun(scope="fragment")

            if has_clip:
                st.video(shot["clip_path"])
                t1, t2 = st.columns(2)
                ts = t1.number_input("去頭秒數", min_value=0.0, value=float(shot["trim_start"]), step=0.1, key=f"ts_{shot_id}")
                te = t2.number_input("終點秒數(0=依專案預設去尾)", min_value=0.0, value=float(shot["trim_end"]), step=0.1, key=f"te_{shot_id}")
                if abs(ts - float(shot["trim_start"])) > 1e-4 or abs(te - float(shot["trim_end"])) > 1e-4:
                    db.update_shot(shot_id, trim_start=ts, trim_end=te)
                if st.button("🗑️ 移除本鏡影片", key=f"del_clip_{shot_id}"):
                    delete_shot_clip(db, shot_id, shot["clip_path"])
                    st.rerun(scope="app")

            st.divider()
            st.markdown("**🎙️ 3. 本鏡外部配音軌（TTS／錄音，選填）：**")
            v_path = (shot.get("voice_path") or "").strip()
            has_voice = bool(v_path and Path(v_path).exists())
            v_ver_key = f"voice_ver_{shot_id}"
            v_ver = st.session_state.get(v_ver_key, 0)

            voice_mode_labels = {
                "replace": "取代原片音軌",
                "mix": "壓低原音 (20%) 並混音",
            }
            cur_vmode = shot.get("voice_mode") or "replace"
            picked_vmode_label = st.segmented_control(
                "配音混音方式",
                list(voice_mode_labels.values()),
                default=voice_mode_labels.get(cur_vmode, "取代原片音軌"),
                key=f"vmode_{shot_id}",
            ) or "取代原片音軌"
            new_vmode = "mix" if picked_vmode_label.startswith("壓低") else "replace"
            if new_vmode != cur_vmode:
                db.update_shot(shot_id, voice_mode=new_vmode)

            up_voice = st.file_uploader(
                "上傳配音檔（支援 mp3 / wav / m4a）",
                type=["mp3", "wav", "m4a"],
                key=f"vup_{shot_id}_{v_ver}",
            )
            if up_voice and st.button("💾 儲存本鏡配音", key=f"vsave_{shot_id}"):
                voices_dir.mkdir(parents=True, exist_ok=True)
                dest_v = voices_dir / f"voice_shot_{shot['order_index']:03d}_id{shot_id}{Path(up_voice.name).suffix or '.mp3'}"
                if has_voice:
                    try:
                        old_v = Path(v_path)
                        if old_v.resolve() != dest_v.resolve():
                            old_v.unlink(missing_ok=True)
                    except OSError:
                        pass
                dest_v.write_bytes(up_voice.getvalue())
                db.update_shot(shot_id, voice_path=str(dest_v))
                st.session_state[v_ver_key] = v_ver + 1
                st.rerun(scope="fragment")

            if has_voice:
                st.audio(v_path)
                if st.button("🗑️ 移除本鏡配音", key=f"vdel_{shot_id}"):
                    delete_shot_voice(db, shot_id, v_path)
                    st.rerun(scope="fragment")




def render_page(
    ai_engine: AIEngineProtocol,
    video_engine: VideoEngineProtocol,
    db: DBProtocol,
    subtitle_engine: SubtitleEngineProtocol,
) -> None:
    STUDIO_MODE = os.environ.get("STUDIO_MODE", "P12")
    IS_FULL_MODE = (STUDIO_MODE == "P123") and subtitle_engine.is_subtitle_engine_available()

    page_badge = "Phase 1+2+3 全功能版" if IS_FULL_MODE else "Phase 1+2 輕量穩定版"
    st.set_page_config(page_title=f"AI 製片中控台 ({page_badge})", page_icon="🎬", layout="wide")
    db.init_db()

    # ==========================================
    # 側邊欄
    # ==========================================
    with st.sidebar:
        st.title("🎬 AI 製片中控台")
        if IS_FULL_MODE:
            st.success("🌟 目前模式：Phase 1+2+3 全功能完整版")
        else:
            st.info("⚡ 目前模式：Phase 1+2 輕量穩定版")

        if "gemini_api_key_input" not in st.session_state:
            st.session_state["gemini_api_key_input"] = (
                load_saved_api_key(ENV_PATH) or os.environ.get("GEMINI_API_KEY", "")
            )

        api_key = st.text_input(
            "Gemini API Key",
            key="gemini_api_key_input",
            type="password",
            help="請到 Google AI Studio 免費取得",
        ).strip()

        key_btn_col1, key_btn_col2 = st.columns(2)
        key_btn_col1.button(
            "儲存 Key",
            icon=":material/save:",
            width="stretch",
            on_click=_on_save_api_key,
        )
        key_btn_col2.button(
            "清除 Key",
            icon=":material/delete:",
            width="stretch",
            on_click=_on_clear_api_key,
        )
        if load_saved_api_key(ENV_PATH):
            st.caption("🔐 已記憶於本機 `.env`")
        else:
            st.caption("🔓 尚未儲存（重開後需重新輸入）")

        notice = st.session_state.pop("_api_key_notice", None)
        if notice:
            level, msg = notice
            getattr(st, level)(msg)

        model_options = {
            "gemini-3.8-flash（推薦・支援免費層）": "gemini-3.8-flash",
            "gemini-3.5-flash-lite（最速輕量・支援免費層）": "gemini-3.5-flash-lite",
            "gemini-4-hydrogen（Gemini 4 輕量・支援免費層）": "gemini-4-hydrogen",
            "gemini-4-carbon（進階・僅限付費 API）": "gemini-4-carbon",
            "gemini-4-neon（旗艦・僅限付費 API）": "gemini-4-neon",
            "自訂模型代號...": "__CUSTOM__",
        }
        picked_label = st.selectbox("劇本拆解模型", list(model_options.keys()), index=0)
        if model_options[picked_label] == "__CUSTOM__":
            custom_m = st.text_input("輸入官方模型代號", value="gemini-3.8-flash").strip()
            model_name = custom_m or "gemini-3.8-flash"
        else:
            model_name = model_options[picked_label]

        img_model_options = {
            "gemini-3.1-flash-image（推薦・最新快速合成）": "gemini-3.1-flash-image",
            "gemini-3-pro-image（高精準多圖合成）": "gemini-3-pro-image",
            "gemini-2.5-flash-image（經典穩健）": "gemini-2.5-flash-image",
            "gemini-nano-banana-2.1（Nano Banana）": "gemini-nano-banana-2.1",
            "自訂生圖模型...": "__CUSTOM__",
        }
        picked_img_label = st.selectbox("首幀生圖模型", list(img_model_options.keys()), index=0)
        if img_model_options[picked_img_label] == "__CUSTOM__":
            custom_img_m = st.text_input("輸入生圖模型代號", value="gemini-3.1-flash-image").strip()
            image_model_name = custom_img_m or "gemini-3.1-flash-image"
        else:
            image_model_name = img_model_options[picked_img_label]

        st.divider()
        if video_engine.check_ffmpeg():
            st.success("✅ FFmpeg 已就緒")
        else:
            st.error("❌ 未偵測到 FFmpeg（請重開 .bat 安裝）")

    projects = db.list_projects()
    col_proj_sel, col_proj_mgr, col_proj_new = st.columns([2.6, 0.9, 1.1], vertical_alignment="bottom")
    with col_proj_new:
        with st.popover("➕ 建立新影片專案", width="stretch"):
            new_title = st.text_input("影片標題", placeholder="例如：EP01_台北雨夜")
            new_ratio = st.selectbox("畫面比例", ["16:9", "9:16"], index=0, key="new_proj_ratio")
            new_tail_cut = st.number_input(
                "預設自動去尾秒數",
                min_value=0.0,
                max_value=2.0,
                value=0.0,
                step=0.1,
                key="new_proj_tail",
                help="針對 AI 影片結尾常見崩壞幀，於單鏡未手動指定終點時自動裁掉片尾秒數",
            )
            new_style = st.text_input(
                "全片統一畫風 (英文)",
                value="Cinematic 2D anime style, vibrant lighting, rich textures, 16:9, high quality",
            )
            if st.button("建立專案", type="primary"):
                if new_title.strip():
                    new_pid = db.add_project(
                        new_title,
                        new_style,
                        "",
                        aspect_ratio=new_ratio,
                        default_tail_cut=new_tail_cut,
                    )
                    st.session_state["active_project_label"] = f"#{new_pid} {new_title.strip()}"
                    st.rerun()

    if projects:
        proj_options = {f"#{p['id']} {p['title']}": p for p in projects}
        pending_proj_label = st.session_state.pop("_pending_active_project_label", None)
        if pending_proj_label and pending_proj_label in proj_options:
            st.session_state["active_project_label"] = pending_proj_label
        with col_proj_sel:
            selected_proj_label = st.selectbox(
                "🎬 目前工作專案（分頁 1～3 同步連動）",
                list(proj_options.keys()),
                key="active_project_label",
            )
        proj = db.get_project(proj_options[selected_proj_label]["id"]) or proj_options[selected_proj_label]
        characters = db.list_characters(project_id=proj["id"], include_global=True)

        with col_proj_mgr:
            with st.popover("⚙️ 管理專案", width="stretch"):
                rename_val = st.text_input(
                    "新專案名稱",
                    value=proj["title"],
                    key=f"rename_proj_{proj['id']}",
                )
                if st.button("💾 儲存名稱", type="primary", width="stretch", key=f"save_rename_{proj['id']}"):
                    clean_title = rename_val.strip()
                    if not clean_title:
                        st.warning("專案名稱不可為空。")
                    else:
                        db.update_project(proj["id"], title=clean_title)
                        st.session_state["_pending_active_project_label"] = f"#{proj['id']} {clean_title}"
                        st.rerun()

                st.divider()
                st.caption("⚠️ 刪除專案將一併清除所有分鏡、專案專屬資產及 `projects/proj_...` 資料夾（全域共用資產會保留）。")
                confirm_del_proj = st.checkbox(
                    "確認刪除此專案與所有分鏡／專屬資產檔案",
                    value=False,
                    key=f"confirm_del_proj_{proj['id']}",
                )
                if st.button(
                    "🗑️ 永久刪除此專案",
                    disabled=not confirm_del_proj,
                    width="stretch",
                    key=f"del_proj_btn_{proj['id']}",
                ):
                    db.delete_project(proj["id"], remove_files=True)
                    st.session_state.pop("active_project_label", None)
                    st.rerun()
    else:
        with col_proj_sel:
            st.info("尚未建立專案，請點右側「➕ 建立新影片專案」開始。")
        proj = None
        characters = db.list_characters()

    char_map = {c["id"]: c for c in characters}

    tab1, tab2, tab3 = st.tabs([
        "👤 1. 角色、道具與場景資產庫",
        "📖 2. 故事與 AI 分鏡拆解",
        "🎬 3. 多 AI 製片工作台與長影音匯出",
    ])

    # ==========================================
    # 分頁 1：角色、道具與場景資產庫
    # ==========================================
    with tab1:
        if proj:
            st.subheader(f"專案 #{proj['id']}《{proj['title']}》專屬資產庫（跨平台防漂移核心）")
        else:
            st.subheader("建立固定角色／道具／場景資產（跨平台防漂移核心）")

        t1_notice = st.session_state.pop("_tab1_notice", None)
        if t1_notice:
            st.success(t1_notice)

        pending_add = st.session_state.pop("_pending_add_draft", None)
        if isinstance(pending_add, dict):
            st.session_state["draft_en_alias"] = pending_add.get("en_alias", "")
            st.session_state["draft_short_anchor"] = pending_add.get("short_anchor", "")
            st.session_state["draft_anchor"] = pending_add.get("visual_anchor", "")
            st.session_state["draft_anchor_zh"] = pending_add.get("visual_anchor_zh", "")
            st.session_state["draft_voice_profile"] = pending_add.get("voice_profile", "")
        for dk in ("draft_en_alias", "draft_short_anchor", "draft_anchor", "draft_anchor_zh", "draft_voice_profile"):
            st.session_state.setdefault(dk, "")

        with st.expander("➕ 新增角色、道具或固定場景", expanded=not bool(characters)):
            add_c1, add_c2 = st.columns([1, 2])
            new_type_label = add_c1.segmented_control(
                "資產類型",
                list(ASSET_TYPE_LABELS.values()),
                default="👤 角色",
                key="new_asset_type",
            ) or "👤 角色"
            new_asset_type = LABEL_TO_ASSET_TYPE.get(new_type_label, "character")
            c_name = add_c2.text_input("資產名稱（例如：阿傑、深夜客廳全景 或 品牌咖啡杯）")
            is_global_asset = False
            if proj:
                is_global_asset = st.checkbox(
                    "🌐 設為全域共用資產（未勾選則專屬儲存在本專案 `assets/` 資料夾）",
                    value=False,
                    key="new_asset_global",
                )
            zh_desc = st.text_area("中文外貌、材質或空間配置描述（供中文平台與 AI 生成鎖定詞用）", height=80)

            if st.button("✨ AI 自動補齊英/中鎖定詞與代稱"):
                cur_draft_anchor = st.session_state.get("draft_anchor", "").strip()
                if not api_key or (not zh_desc.strip() and not cur_draft_anchor):
                    st.error("請先填入 Gemini API Key 與中文描述（或現有英文鎖定詞）。")
                else:
                    with st.spinner("AI 生成精準多語鎖定詞與代稱中..."):
                        try:
                            meta = ai_engine.optimize_asset_metadata(
                                api_key=api_key,
                                model_name=model_name,
                                name=c_name or "資產",
                                zh_desc=zh_desc,
                                visual_anchor=cur_draft_anchor,
                                asset_type=new_asset_type,
                            )
                            st.session_state["_pending_add_draft"] = meta
                            st.rerun()
                        except Exception as e:
                            st.error(f"轉換失敗：{e}")

            meta_c1, meta_c2 = st.columns([1, 2])
            en_alias = meta_c1.text_input(
                "英文簡短代稱（en_alias，如 tired male office worker）",
                key="draft_en_alias",
            )
            short_anchor = meta_c2.text_input(
                "精簡核心特徵（short_anchor，附圖生影時點名用）",
                key="draft_short_anchor",
            )
            visual_anchor = st.text_area(
                "完整英文鎖定詞（Visual Anchor，純文字生影用）",
                key="draft_anchor",
                height=80,
            )
            visual_anchor_zh_input = st.text_area(
                "完整繁體中文鎖定詞（選填，留空則用上方中文描述）",
                key="draft_anchor_zh",
                height=70,
            )
            voice_profile_input = st.text_input(
                "聲音與語氣描述（voice_profile，英文選填，如 hoarse, exhausted gravelly voice；固定場景可留空）",
                key="draft_voice_profile",
            )
            uploaded_refs = st.file_uploader(
                "上傳標準參考圖（建議 1~3 張：四視圖、場景全景或商品圖）",
                type=["png", "jpg", "jpeg", "webp"],
                accept_multiple_files=True,
            )
            if st.button("💾 儲存資產到資料庫", type="primary"):
                if not c_name.strip() or not visual_anchor.strip():
                    st.error("請填寫名稱與英文鎖定詞！")
                else:
                    final_zh = visual_anchor_zh_input.strip() or zh_desc.strip()
                    target_pid = None if (is_global_asset or proj is None) else proj["id"]
                    cid = db.add_character(
                        name=c_name,
                        visual_anchor=visual_anchor,
                        visual_anchor_zh=final_zh,
                        asset_type=new_asset_type,
                        en_alias=en_alias,
                        short_anchor=short_anchor,
                        voice_profile=voice_profile_input,
                        project_id=target_pid,
                    )
                    saved_paths = []
                    char_folder = db.get_asset_dir(cid, target_pid)
                    char_folder.mkdir(parents=True, exist_ok=True)
                    for i, uf in enumerate(uploaded_refs[:3], start=1):
                        dest = char_folder / f"ref_{i}{Path(uf.name).suffix or '.png'}"
                        dest.write_bytes(uf.getvalue())
                        saved_paths.append(str(dest))
                    db.update_character_images(cid, saved_paths)
                    st.session_state["_pending_add_draft"] = {
                        "en_alias": "",
                        "short_anchor": "",
                        "visual_anchor": "",
                        "visual_anchor_zh": "",
                        "voice_profile": "",
                    }
                    st.session_state["_tab1_notice"] = f"資產「{c_name}」建立完成！"
                    st.rerun()

        if proj and len(projects) > 1:
            other_projects = [p for p in projects if p["id"] != proj["id"]]
            with st.expander("📥 從其他專案批次複製資產（支援多選 / 全選）", expanded=False):
                src_proj_map = {f"#{p['id']} {p['title']}": p for p in other_projects}
                picked_src_label = st.selectbox(
                    "選擇來源專案",
                    list(src_proj_map.keys()),
                    key=f"copy_src_{proj['id']}",
                )
                src_pid = src_proj_map[picked_src_label]["id"]
                src_assets = db.list_characters(project_id=src_pid, include_global=False)
                if not src_assets:
                    st.info("該來源專案目前尚無專屬資產可複製。")
                else:
                    src_opt_map = {
                        f"[{ASSET_TYPE_LABELS.get(a.get('asset_type') or 'character', '👤 角色')}] {a['id']}: {a['name']}": a["id"]
                        for a in src_assets
                    }
                    all_src_labels = list(src_opt_map.keys())
                    sel_all = st.checkbox(
                        f"☑️ 全選來源專案所有資產（共 {len(all_src_labels)} 項）",
                        value=False,
                        key=f"copy_all_{proj['id']}_{src_pid}",
                    )
                    picked_labels = st.multiselect(
                        "勾選要複製到目前專案的資產（可複選）",
                        options=all_src_labels,
                        default=all_src_labels if sel_all else [],
                        key=f"copy_multi_{proj['id']}_{src_pid}_{sel_all}",
                    )
                    skip_dup = st.checkbox(
                        "略過本專案已存在的同名資產",
                        value=True,
                        key=f"copy_skip_{proj['id']}",
                    )
                    if st.button("📥 批次複製所選資產到目前專案", type="primary", key=f"copy_go_{proj['id']}"):
                        if not picked_labels:
                            st.warning("請先勾選至少一項要複製的資產。")
                        else:
                            chosen_ids = [src_opt_map[lbl] for lbl in picked_labels]
                            res = db.copy_characters_to_project(chosen_ids, proj["id"], skip_same_name=skip_dup)
                            msg_parts = []
                            if res["copied"]:
                                msg_parts.append(f"已複製 {len(res['copied'])} 項：{', '.join(res['copied'])}")
                            if res["skipped"]:
                                msg_parts.append(f"略過同名 {len(res['skipped'])} 項：{', '.join(res['skipped'])}")
                            st.session_state["_tab1_notice"] = "；".join(msg_parts) or "未複製任何資產。"
                            st.rerun()

        st.divider()
        for c in characters:
            cur_type = c.get("asset_type") or "character"
            type_badge = ASSET_TYPE_LABELS.get(cur_type, "👤 角色")
            scope_badge = "🌐 全域共用" if c.get("project_id") is None else "📁 本專案專屬"
            with st.container(border=True):
                col_info, col_imgs = st.columns([2, 3])
                with col_info:
                    st.markdown(f"### `{c['id']}` {c['name']}  `{type_badge}`  `{scope_badge}`")
                    if (c.get("en_alias") or "").strip():
                        st.caption(f"英文代稱：`{c['en_alias']}`")
                    if (c.get("short_anchor") or "").strip():
                        st.caption(f"精簡特徵：{c['short_anchor']}")
                    if (c.get("voice_profile") or "").strip():
                        st.caption(f"🎙️ 聲線：`{c['voice_profile']}`")
                    st.caption("完整英文鎖定詞：")
                    st.code(c["visual_anchor"], language=None)
                    if (c.get("visual_anchor_zh") or "").strip():
                        st.caption("中文鎖定描述：")
                        st.code(c["visual_anchor_zh"], language=None)

                    b1, b2, b3 = st.columns(3)
                    if b1.button("📂 圖夾", key=f"open_char_{c['id']}"):
                        open_windows_folder(db.get_asset_dir(c["id"], c.get("project_id")))

                    with b2.popover("✏️ 編輯"):
                        ever = st.session_state.get(f"c_edit_ver_{c['id']}", 0)
                        e_type_label = st.segmented_control(
                            "類型",
                            list(ASSET_TYPE_LABELS.values()),
                            default=ASSET_TYPE_LABELS.get(cur_type, "👤 角色"),
                            key=f"etype_{c['id']}_{ever}",
                        ) or ASSET_TYPE_LABELS.get(cur_type, "👤 角色")
                        e_name = st.text_input("名稱", value=c["name"], key=f"ename_{c['id']}_{ever}")
                        e_alias = st.text_input("英文代稱 (en_alias)", value=c.get("en_alias") or "", key=f"ealias_{c['id']}_{ever}")
                        e_short = st.text_area("精簡特徵 (short_anchor)", value=c.get("short_anchor") or "", height=68, key=f"eshort_{c['id']}_{ever}")
                        e_anchor = st.text_area("完整英文鎖定詞", value=c["visual_anchor"], height=90, key=f"eanc_{c['id']}_{ever}")
                        e_anchor_zh = st.text_area("中文鎖定描述", value=c.get("visual_anchor_zh") or "", height=75, key=f"eanczh_{c['id']}_{ever}")
                        e_voice = st.text_input("聲音與語氣 (voice_profile, 英文)", value=c.get("voice_profile") or "", key=f"evoice_{c['id']}_{ever}")
                        e_refs = st.file_uploader(
                            "替換參考圖（留空則保留原圖）",
                            type=["png", "jpg", "jpeg", "webp"],
                            accept_multiple_files=True,
                            key=f"eref_{c['id']}_{ever}",
                        )
                        if api_key and st.button("✨ AI 自動補齊空白欄位", key=f"eai_{c['id']}_{ever}"):
                            try:
                                meta = ai_engine.optimize_asset_metadata(
                                    api_key=api_key,
                                    model_name=model_name,
                                    name=e_name,
                                    zh_desc=e_anchor_zh,
                                    visual_anchor=e_anchor,
                                    asset_type=LABEL_TO_ASSET_TYPE.get(e_type_label, "character"),
                                )
                                db.update_character(
                                    c["id"],
                                    asset_type=LABEL_TO_ASSET_TYPE.get(e_type_label, "character"),
                                    name=e_name,
                                    en_alias=e_alias.strip() or meta["en_alias"],
                                    short_anchor=e_short.strip() or meta["short_anchor"],
                                    visual_anchor=e_anchor.strip() or meta["visual_anchor"],
                                    visual_anchor_zh=e_anchor_zh.strip() or meta["visual_anchor_zh"],
                                    voice_profile=e_voice.strip() or meta.get("voice_profile", ""),
                                )
                                st.session_state[f"c_edit_ver_{c['id']}"] = ever + 1
                                st.rerun()
                            except Exception as ex:
                                st.error(f"AI 補齊失敗：{ex}")

                        if st.button("💾 儲存修改", type="primary", key=f"esave_{c['id']}_{ever}"):
                            updates = {
                                "asset_type": LABEL_TO_ASSET_TYPE.get(e_type_label, "character"),
                                "name": e_name,
                                "en_alias": e_alias,
                                "short_anchor": e_short,
                                "visual_anchor": e_anchor,
                                "visual_anchor_zh": e_anchor_zh,
                                "voice_profile": e_voice,
                            }
                            if e_refs:
                                char_folder = db.get_asset_dir(c["id"], c.get("project_id"))
                                char_folder.mkdir(parents=True, exist_ok=True)
                                new_paths = []
                                for i, uf in enumerate(e_refs[:3], start=1):
                                    dest = char_folder / f"ref_{i}{Path(uf.name).suffix or '.png'}"
                                    dest.write_bytes(uf.getvalue())
                                    new_paths.append(str(dest))
                                updates["ref_images"] = new_paths
                            db.update_character(c["id"], **updates)
                            st.session_state[f"c_edit_ver_{c['id']}"] = ever + 1
                            st.rerun()

                    if b3.button("🗑️ 刪除", key=f"del_char_{c['id']}"):
                        db.delete_character(c["id"])
                        st.rerun()
                with col_imgs:
                    valid_imgs = [p for p in c["ref_images"] if Path(p).exists()]
                    if valid_imgs:
                        img_cols = st.columns(len(valid_imgs))
                        for ic, img_p in zip(img_cols, valid_imgs):
                            ic.image(img_p, width="stretch")

    # ==========================================
    # 分頁 2：故事編輯與 AI 分鏡拆解
    # ==========================================
    with tab2:
        if not proj:
            st.info("請先點上方「➕ 建立新影片專案」。")
        else:

            p_col1, p_col2, p_col3 = st.columns([1, 1, 2])
            cur_ratio = proj.get("aspect_ratio") or "16:9"
            aspect_ratio = p_col1.selectbox(
                "專案畫面比例",
                ["16:9", "9:16"],
                index=0 if cur_ratio == "16:9" else 1,
                key=f"tab2_ratio_{proj['id']}",
            )
            default_tail_cut = p_col2.number_input(
                "全片預設去尾秒數（若單鏡終點=0 時自動裁掉片尾）",
                min_value=0.0,
                max_value=2.0,
                value=float(proj.get("default_tail_cut") or 0.0),
                step=0.1,
                key=f"tab2_tail_{proj['id']}",
            )
            dur_preset_keys = list(ai_engine.CLIP_DURATION_PRESETS.keys())
            dur_preset_labels = [ai_engine.CLIP_DURATION_PRESETS[k]["label"] for k in dur_preset_keys]
            cur_dur_preset = proj.get("clip_duration_preset") or "short_4_5s"
            dur_idx = dur_preset_keys.index(cur_dur_preset) if cur_dur_preset in dur_preset_keys else 0
            picked_dur_label = p_col3.selectbox(
                "🎯 單鏡目標時長（省點數打包模式）",
                dur_preset_labels,
                index=dur_idx,
                key=f"tab2_dur_preset_{proj['id']}",
            )
            picked_dur_preset = dur_preset_keys[dur_preset_labels.index(picked_dur_label)]
            dur_preset_cfg = ai_engine.get_clip_duration_preset(picked_dur_preset)
            st.caption(f"💡 {dur_preset_cfg['hint']}")

            style_prompt = st.text_input("全片統一畫風 Prompt", value=proj["style_prompt"])
            story_text = st.text_area("故事劇本內容", value=proj["story_text"], height=200)

            sel_info = resolve_asset_selection(characters, proj.get("selected_char_ids") or [])
            loc_opts = sel_info["loc_opts"]
            actor_opts = sel_info["actor_opts"]
            default_loc_opts = sel_info["default_loc_opts"]
            default_actor_opts = sel_info["default_actor_opts"]

            sel_c1, sel_c2 = st.columns(2)
            selected_loc_names = sel_c1.multiselect(
                "選擇本集固定場景（建議於分頁 1 將場景設為「🏠 場景」）",
                options=loc_opts,
                default=default_loc_opts,
                key=f"sel_locs_{proj['id']}",
            )
            selected_actor_names = sel_c2.multiselect(
                "選擇本集出場角色與道具",
                options=actor_opts,
                default=default_actor_opts,
                key=f"sel_actors_{proj['id']}",
            )
            selected_ids = [int(s.split(":")[0]) for s in (selected_loc_names + selected_actor_names)]
            selected_chars = [char_map[cid] for cid in selected_ids if cid in char_map]
            dur_preset_cfg, rec_shots = compute_recommended_shots_for_preset(
                ai_engine,
                story_text,
                picked_dur_preset,
            )
            last_preset_key = f"_last_dur_preset_{proj['id']}"
            shot_cnt_key = f"shot_cnt_{proj['id']}"
            if st.session_state.get(last_preset_key) != picked_dur_preset:
                if last_preset_key in st.session_state or shot_cnt_key in st.session_state:
                    st.session_state[shot_cnt_key] = rec_shots
                st.session_state[last_preset_key] = picked_dur_preset

            shot_count = st.slider(
                f"預計拆解分鏡數（依目前劇本與目標時長建議約 {rec_shots} 鏡）",
                3,
                50,
                rec_shots,
                key=shot_cnt_key,
            )

            t2_notice = st.session_state.pop("_tab2_notice", None)
            if t2_notice:
                st.success(t2_notice)

            if st.button("💾 僅儲存專案設定與劇本（不重拆分鏡）"):
                db.update_project(
                    proj["id"],
                    aspect_ratio=aspect_ratio,
                    default_tail_cut=default_tail_cut,
                    style_prompt=style_prompt,
                    story_text=story_text,
                    selected_char_ids=selected_ids,
                    clip_duration_preset=picked_dur_preset,
                )
                st.session_state[f"stepa_ratio_{proj['id']}"] = aspect_ratio
                st.session_state[f"stepa_tail_{proj['id']}"] = float(default_tail_cut)
                st.session_state["_tab2_notice"] = "專案設定、勾選資產與劇本已儲存！"
                st.rerun()

            existing_clips = db.count_project_clips(proj["id"])
            can_regenerate = True
            if existing_clips > 0:
                st.warning(
                    f"⚠️ 本專案目前已有 **{existing_clips}** 顆分鏡完成收片！重新執行 AI 拆解分鏡將會覆蓋並清空現有分鏡與收片進度。",
                )
                can_regenerate = st.checkbox(
                    "我已了解並確認要覆蓋現有分鏡與收片進度",
                    value=False,
                    key=f"confirm_regen_{proj['id']}",
                )

            if st.button("✨ 儲存並由 AI 自動拆解分鏡", type="primary", disabled=not can_regenerate):
                db.update_project(
                    proj["id"],
                    aspect_ratio=aspect_ratio,
                    default_tail_cut=default_tail_cut,
                    style_prompt=style_prompt,
                    story_text=story_text,
                    selected_char_ids=selected_ids,
                    clip_duration_preset=picked_dur_preset,
                )
                st.session_state[f"stepa_ratio_{proj['id']}"] = aspect_ratio
                st.session_state[f"stepa_tail_{proj['id']}"] = float(default_tail_cut)
                if not api_key or not story_text.strip():
                    st.error("請先填入 Gemini API Key 與故事內容！")
                else:
                    with st.spinner("AI 導演拆解雙語分鏡中..."):
                        try:
                            shots = ai_engine.generate_storyboard(
                                api_key, model_name, story_text, selected_chars, shot_count,
                                duration_preset=picked_dur_preset,
                            )
                            db.replace_project_shots(proj["id"], shots)
                            st.session_state["_tab2_notice"] = f"成功拆解 {len(shots)} 顆分鏡！請切到分頁 3 開始生片。"
                            st.rerun()
                        except Exception as e:
                            st.error(f"拆解失敗：{e}")

            existing_shots = db.list_shots(proj["id"])
            if existing_shots:
                with st.expander("🧩 局部場次重拆（只重拆單一場次，保留其他場次與收片進度）", expanded=False):
                    scene_choices = sorted({(s.get("scene_id") or "").strip() or f"S{s['order_index']:02d}" for s in existing_shots})
                    sc_c1, sc_c2 = st.columns(2)
                    target_scene = sc_c1.selectbox("要重拆的場次編號 (scene_id)", scene_choices, key=f"part_sc_{proj['id']}")
                    part_default = compute_partial_scene_shot_default(dur_preset_cfg["target_sec"])
                    part_last_preset_key = f"_last_part_dur_preset_{proj['id']}"
                    part_cnt_key = f"part_cnt_{proj['id']}"
                    if st.session_state.get(part_last_preset_key) != picked_dur_preset:
                        if part_last_preset_key in st.session_state or part_cnt_key in st.session_state:
                            st.session_state[part_cnt_key] = part_default
                        st.session_state[part_last_preset_key] = picked_dur_preset
                    part_count = sc_c2.slider("該場次目標分鏡數", 1, 20, part_default, key=part_cnt_key)
                    part_story = st.text_area("貼上該場次的劇本片段", height=120, key=f"part_txt_{proj['id']}")
                    if st.button("🔄 只重拆此場次分鏡", key=f"run_part_{proj['id']}"):
                        if not api_key or not part_story.strip():
                            st.error("請填入 Gemini API Key 與該場次劇本片段。")
                        else:
                            with st.spinner(f"AI 重拆場次 {target_scene} 中..."):
                                try:
                                    new_scene_shots = ai_engine.generate_storyboard(
                                        api_key, model_name, part_story, selected_chars, part_count,
                                        duration_preset=picked_dur_preset,
                                    )
                                    for ns in new_scene_shots:
                                        ns["scene_id"] = target_scene
                                    db.replace_scene_shots(proj["id"], target_scene, new_scene_shots)
                                    st.success(f"已更新場次 {target_scene}（共 {len(new_scene_shots)} 鏡），其餘場次完整保留！")
                                    st.rerun()
                                except Exception as e:
                                    st.error(f"局部重拆失敗：{e}")


    # ==========================================
    # 分頁 3：多 AI 製片工作台 ＋ 長影音匯出 ＋ 雙模式字幕
    # ==========================================
    with tab3:
        if not proj:
            st.info("請先建立專案。")
        else:
            shots = db.list_shots(proj["id"])

            proj_dir = db.PROJ_DIR / f"proj_{proj['id']}"
            clips_dir = proj_dir / "clips"
            kf_dir = proj_dir / "keyframes"
            voices_dir = proj_dir / "voices"
            clips_dir.mkdir(parents=True, exist_ok=True)
            kf_dir.mkdir(parents=True, exist_ok=True)
            voices_dir.mkdir(parents=True, exist_ok=True)

            top_c1, top_c2, top_c3, top_c4, top_c5 = st.columns([1.4, 2.2, 1.8, 1, 1])
            lang_mode = top_c1.selectbox(
                "Prompt 語言",
                ["自動（依平台）", "強制英文", "強制中文"],
                index=0,
                key=f"lang_mode_{proj['id']}",
            )
            picked_pm_label = top_c2.selectbox(
                "Prompt 模式",
                PROMPT_MODE_OPTIONS,
                index=0,
                key=f"pmode_{proj['id']}",
            )
            global_prompt_mode = PROMPT_MODE_MAP[picked_pm_label]

            dlg_mode = top_c3.selectbox(
                "Prompt 附帶台詞",
                [
                    "智慧切換（僅 Google Flow）",
                    "全部鏡頭附帶",
                    "全部改畫外音 (off-screen)",
                    "全部鏡頭隱藏",
                ],
                index=0,
                key=f"dlg_mode_{proj['id']}",
            )
            if top_c4.button("📂 關鍵幀夾", key=f"open_kf_{proj['id']}", width="stretch"):
                open_windows_folder(kf_dir)
            if top_c5.button("➕ 新增一鏡", key=f"add_shot_{proj['id']}", width="stretch"):
                db.add_single_shot(proj["id"])
                st.rerun()

            done_count = sum(1 for s in shots if s["clip_path"] and Path(s["clip_path"]).exists())
            st.progress(done_count / max(len(shots), 1), text=f"收片進度：{done_count} / {len(shots)} 鏡")

            # ==========================================
            # 批次補齊本場次／全專案未生成首幀圖
            # ==========================================
            if shots:
                with st.expander("🎨 批次補齊本場次／全專案未生成首幀圖", expanded=False):
                    kf_notice = st.session_state.pop(f"batch_kf_notice_{proj['id']}", None)
                    if kf_notice:
                        n_lvl, n_txt = kf_notice
                        getattr(st, n_lvl, st.info)(n_txt)

                    kf_scene_vals = sorted({(s.get("scene_id") or "").strip() for s in shots if (s.get("scene_id") or "").strip()})
                    kf_scene_opts = ["全專案 (__ALL__)"] + kf_scene_vals
                    bk_c1, bk_c2, bk_c3 = st.columns([1.5, 1.5, 1.2], vertical_alignment="bottom")
                    picked_kf_sc = bk_c1.selectbox("補齊範圍", kf_scene_opts, key=f"bkf_sc_{proj['id']}")
                    bk_cont = bk_c2.checkbox(
                        "🔗 同場次自動啟用連戲參考",
                        value=True,
                        key=f"bkf_cont_{proj['id']}",
                    )
                    kf_sc_arg = "__ALL__" if picked_kf_sc.startswith("全專案") else picked_kf_sc
                    scoped_shots = [
                        s for s in shots
                        if kf_sc_arg == "__ALL__" or (s.get("scene_id") or "").strip() == kf_sc_arg
                    ]
                    missing_kf_cnt = sum(
                        1 for s in scoped_shots
                        if not ((s.get("keyframe_path") or "").strip() and Path(s["keyframe_path"]).exists())
                    )
                    st.caption(
                        f"目前範圍共 {len(scoped_shots)} 鏡：待補齊 **{missing_kf_cnt}** 鏡，已有首幀 **{len(scoped_shots) - missing_kf_cnt}** 鏡（將自動略過）。"
                    )
                    if bk_c3.button(
                        "🎨 開始批次補齊首幀圖",
                        type="primary",
                        disabled=missing_kf_cnt == 0,
                        width="stretch",
                        key=f"bkf_go_{proj['id']}",
                    ):
                        if not api_key:
                            st.error("請先在左側欄填入 Gemini API Key！")
                        else:
                            kf_prog = st.progress(0.0, text="準備批次生成首幀圖...")

                            def _kf_prog_cb(done_n: int, total_n: int, msg: str):
                                kf_prog.progress(done_n / max(total_n, 1), text=msg)

                            res = batch_generate_missing_keyframes(
                                db=db,
                                ai_engine=ai_engine,
                                video_engine=video_engine,
                                shots=shots,
                                char_map=char_map,
                                kf_dir=kf_dir,
                                api_key=api_key,
                                image_model=image_model_name,
                                style_prompt=proj["style_prompt"],
                                aspect_ratio=proj.get("aspect_ratio", "16:9"),
                                scene_filter=kf_sc_arg,
                                use_scene_continuity=bk_cont,
                                default_tail_cut=float(proj.get("default_tail_cut") or 0.0),
                                progress_cb=_kf_prog_cb,
                            )
                            summary = (
                                f"批次首幀完成：成功 {res['generated_count']} 鏡、"
                                f"略過已有 {res['skipped_count']} 鏡、失敗 {res['failed_count']} 鏡。"
                            )
                            if res["errors"]:
                                summary += "\n" + "；".join(res["errors"][:3])
                                st.session_state[f"batch_kf_notice_{proj['id']}"] = ("warning", summary)
                            else:
                                st.session_state[f"batch_kf_notice_{proj['id']}"] = ("success", summary)
                            st.rerun()

            # ==========================================
            # 批次依場次綁定固定場景（免重拆 45 鏡）
            # ==========================================
            if shots and characters:
                with st.expander("🏠 批次依場次綁定固定場景（免重拆分鏡，立即補齊客廳／走廊場景鎖定）", expanded=False):
                    loc_candidates = [c for c in characters if (c.get("asset_type") or "character") == "location"]
                    if not loc_candidates:
                        st.caption("提示：目前資產庫尚未有資產標記為「🏠 場景」，以下列出全部資產供選擇（建議先至分頁 1 將客廳/走廊標記為「🏠 場景」）。")
                        loc_candidates = characters

                    scene_vals = sorted({(s.get("scene_id") or "").strip() for s in shots if (s.get("scene_id") or "").strip()})
                    scene_opts = ["全部場次 (__ALL__)"] + scene_vals
                    ba_c1, ba_c2, ba_c3 = st.columns([1.5, 2, 1], vertical_alignment="bottom")
                    picked_sc = ba_c1.selectbox("目標場次 (scene_id)", scene_opts, key=f"ba_sc_{proj['id']}")
                    loc_opt_map = {f"{c['id']}: {c['name']}": c["id"] for c in loc_candidates}
                    picked_loc = ba_c2.selectbox("綁定場景資產", list(loc_opt_map.keys()), key=f"ba_loc_{proj['id']}")
                    if ba_c3.button("✅ 批次套用", type="primary", width="stretch", key=f"ba_btn_{proj['id']}"):
                        sc_arg = "__ALL__" if picked_sc.startswith("全部場次") else picked_sc
                        cnt = db.batch_assign_location_by_scene(proj["id"], sc_arg, loc_opt_map[picked_loc])
                        st.success(f"已為 {cnt} 顆分鏡綁定場景「{picked_loc}」！")
                        st.rerun()

            # ==========================================
            # 批量多檔匯入區（單一入口：下載夾／專案收件匣／手動拖曳）
            # ==========================================
            with st.expander("📦 批量匯入多支短片（支援隨機檔名自動排隊＋手動下拉修正）", expanded=False):
                notice_key = f"batch_notice_{proj['id']}"
                notice = st.session_state.pop(notice_key, None)
                if notice:
                    n_level, n_msg = notice
                    getattr(st, n_level, st.info)(n_msg)

                if not shots:
                    st.info("目前尚無分鏡，請先新增或由 AI 拆解分鏡後再進行批次收片。")
                else:
                    src_options = [
                        "📥 掃描下載夾近期影片",
                        "📂 掃描本專案收件匣",
                        "⬆️ 手動拖曳多支影片",
                    ]
                    picked_src = st.segmented_control(
                        "影片來源",
                        src_options,
                        default=src_options[0],
                        key=f"batch_src_{proj['id']}",
                    )
                    if picked_src is None:
                        picked_src = src_options[0]

                    candidates: list[ScannedVideoFile] = []
                    scan_warnings: list[str] = []
                    batch_up_ver_key = f"batch_up_ver_{proj['id']}"
                    batch_up_ver = st.session_state.get(batch_up_ver_key, 0)

                    if picked_src == src_options[0]:
                        dl_c1, dl_c2, dl_c3 = st.columns([2, 1.3, 1], vertical_alignment="bottom")
                        age_label_map = {
                            "近 2 小時": 7200.0,
                            "近 24 小時": 86400.0,
                            "不限時間（最近 20 支）": None,
                        }
                        picked_age = dl_c1.selectbox(
                            "掃描時間範圍",
                            list(age_label_map.keys()),
                            index=0,
                            key=f"batch_dl_age_{proj['id']}",
                        )
                        show_imported = dl_c2.toggle(
                            "顯示已匯入",
                            value=False,
                            key=f"batch_dl_show_imp_{proj['id']}",
                        )
                        dl_c3.button(
                            "🔄 重新掃描",
                            key=f"batch_dl_refresh_{proj['id']}",
                            width="stretch",
                        )
                        imported_fps = load_imported_download_fingerprints(db, proj["id"])
                        exclude_fps = None if show_imported else imported_fps
                        candidates, scan_warnings = scan_video_candidates(
                            Path.home() / "Downloads",
                            source="downloads",
                            max_age_seconds=age_label_map[picked_age],
                            max_count=20,
                            exclude_fingerprints=exclude_fps,
                        )
                        if imported_fps and not show_imported:
                            st.caption(
                                f"已自動隱藏 {len(imported_fps)} 支本專案曾匯入的下載夾影片（可開啟「顯示已匯入」檢視）。"
                            )
                    elif picked_src == src_options[1]:
                        inbox_dir = get_project_inbox_dir(db, proj["id"])
                        in_c1, in_c2, in_c3 = st.columns([2.5, 1, 1], vertical_alignment="bottom")
                        in_c1.caption(f"收件匣路徑：`{inbox_dir}`（匯入後原檔移至 `_imported/`）")
                        if in_c2.button(
                            "📂 開啟收件匣",
                            key=f"batch_open_inbox_{proj['id']}",
                            width="stretch",
                        ):
                            open_windows_folder(inbox_dir)
                        in_c3.button(
                            "🔄 重新掃描",
                            key=f"batch_in_refresh_{proj['id']}",
                            width="stretch",
                        )
                        candidates, scan_warnings = scan_video_candidates(
                            inbox_dir,
                            source="inbox",
                            max_age_seconds=None,
                            max_count=50,
                        )
                    else:
                        batch_files = st.file_uploader(
                            "一次拖曳多支影片（支援 mp4 / mov / webm）",
                            type=["mp4", "mov", "webm"],
                            accept_multiple_files=True,
                            key=f"batch_up_{proj['id']}_{batch_up_ver}",
                        )
                        if batch_files:
                            for idx, uf in enumerate(batch_files):
                                uf_size = int(getattr(uf, "size", 0) or len(uf.getvalue()))
                                candidates.append(
                                    ScannedVideoFile(
                                        name=uf.name,
                                        path=None,
                                        size=uf_size,
                                        mtime_ns=idx,
                                        source="upload",
                                        payload=uf,
                                    )
                                )

                    for warn in scan_warnings:
                        st.warning(warn)

                    if not candidates:
                        st.caption("目前沒有待確認的影片候選項目。")
                    else:
                        existing_clip_orders = {
                            int(s["order_index"])
                            for s in shots
                            if (s.get("clip_path") or "").strip() and Path(s["clip_path"]).exists()
                        }
                        shot_by_order = {int(s["order_index"]): s for s in shots}
                        match_items = plan_batch_video_matches(
                            candidates,
                            shots,
                            existing_clip_order_indices=existing_clip_orders,
                        )
                        target_options: list[int | None] = [None] + sorted(shot_by_order.keys())

                        def _fmt_target(opt: int | None) -> str:
                            if opt is None:
                                return "未配對（略過不匯入）"
                            tag = "已有影片⚠️" if opt in existing_clip_orders else "待收片"
                            return f"第 {opt:02d} 鏡（{tag}）"

                        preview_expanded_count = 0
                        rows_state: list[tuple[bool, ScannedVideoFile, int | None]] = []

                        for item in match_items:
                            cand = item.candidate
                            fp_id = cand.fingerprint_id
                            with st.container(border=True):
                                r_chk, r_info, r_tgt, r_prev = st.columns(
                                    [0.35, 2.65, 1.8, 0.9],
                                    vertical_alignment="center",
                                )
                                is_checked = r_chk.checkbox(
                                    "選取",
                                    value=(item.target_order_index is not None),
                                    key=f"batch_chk_{proj['id']}_{fp_id}",
                                    label_visibility="collapsed",
                                )
                                if cand.path is not None:
                                    ts_str = datetime.fromtimestamp(cand.mtime_ns / 1e9).strftime("%m-%d %H:%M:%S")
                                    time_str = f"{format_file_age(cand.path)} ({ts_str})"
                                else:
                                    time_str = "手動拖曳上傳"

                                r_info.markdown(f"**`{cand.name}`**")
                                r_info.caption(f"{format_file_size(cand.size)} ｜ {time_str} ｜ {item.reason}")

                                default_idx = (
                                    target_options.index(item.target_order_index)
                                    if item.target_order_index in target_options
                                    else 0
                                )
                                picked_order = r_tgt.selectbox(
                                    "指定鏡號",
                                    target_options,
                                    index=default_idx,
                                    format_func=_fmt_target,
                                    key=f"batch_tgt_{proj['id']}_{fp_id}",
                                    label_visibility="collapsed",
                                )
                                show_prev = r_prev.toggle(
                                    "預覽",
                                    value=False,
                                    key=f"batch_prev_{proj['id']}_{fp_id}",
                                )
                                if show_prev:
                                    if preview_expanded_count < 10:
                                        preview_expanded_count += 1
                                        if cand.path is not None and cand.path.exists():
                                            st.video(str(cand.path))
                                        elif cand.payload is not None:
                                            st.video(cand.payload)
                                    else:
                                        st.caption("已達單次最多展開 10 支預覽上限，請先關閉其他預覽。")

                                rows_state.append((is_checked, cand, picked_order))

                        checked_rows = [(cand, tgt) for is_chk, cand, tgt in rows_state if is_chk]
                        conflict_orders = detect_duplicate_target_orders(
                            [(c.fingerprint_id, tgt) for c, tgt in checked_rows]
                        )
                        unassigned_checked = [c.name for c, tgt in checked_rows if tgt is None]
                        overwrite_checked = sorted(
                            {
                                tgt
                                for _, tgt in checked_rows
                                if tgt is not None and tgt in existing_clip_orders
                            }
                        )

                        if conflict_orders:
                            st.error(
                                "以下鏡號被重複指派，請修正後再確認："
                                + "、".join(f"第 {o:02d} 鏡" for o in sorted(conflict_orders))
                            )
                        if unassigned_checked:
                            st.warning(
                                "已勾選但尚未指定鏡號（請指定鏡號或取消勾選）："
                                + "、".join(unassigned_checked)
                            )
                        if overwrite_checked:
                            st.warning(
                                "注意：將覆寫以下已有影片的鏡頭："
                                + "、".join(f"第 {o:02d} 鏡" for o in overwrite_checked)
                            )

                        can_confirm = bool(checked_rows) and not conflict_orders and not unassigned_checked
                        if st.button(
                            f"✅ 全部確認匯入（{len(checked_rows)} 支）",
                            type="primary",
                            disabled=not can_confirm,
                            key=f"batch_save_{proj['id']}",
                        ):
                            assignments = [
                                (cand, shot_by_order[tgt])
                                for cand, tgt in checked_rows
                                if tgt is not None
                            ]
                            res = commit_batch_clip_imports(db, proj["id"], assignments)
                            for sid in res["imported_shot_ids"]:
                                up_k = f"up_ver_{sid}"
                                st.session_state[up_k] = st.session_state.get(up_k, 0) + 1
                            if picked_src == src_options[2]:
                                st.session_state[batch_up_ver_key] = batch_up_ver + 1
                            if res["errors"]:
                                st.session_state[notice_key] = (
                                    "warning",
                                    f"已匯入 {res['imported_count']} 支分鏡影片；另有警告/錯誤：{'；'.join(res['errors'])}",
                                )
                            else:
                                st.session_state[notice_key] = (
                                    "success",
                                    f"已成功匯入 {res['imported_count']} 支分鏡影片！",
                                )
                            st.rerun(scope="app")

            # ==========================================
            # 分頁顯示分鏡列表（避免 50 鏡瀏覽器卡頓）
            # ==========================================
            if shots:
                pg_c1, pg_c2, pg_c3 = st.columns([1, 1, 2])
                page_size = pg_c1.selectbox("每頁顯示鏡數", [5, 10], index=1, key=f"psize_{proj['id']}")
                total_pages = max(1, math.ceil(len(shots) / page_size))
                pnum_key = f"pnum_{proj['id']}"
                if pnum_key in st.session_state:
                    st.session_state[pnum_key] = max(1, min(int(st.session_state[pnum_key]), total_pages))
                cur_page = pg_c2.number_input(
                    f"頁碼（共 {total_pages} 頁）",
                    min_value=1,
                    max_value=total_pages,
                    value=1,
                    step=1,
                    key=pnum_key,
                )
                start_i = (int(cur_page) - 1) * page_size
                end_i = min(start_i + page_size, len(shots))
                pg_c3.caption(f"目前顯示第 {start_i + 1} ～ {end_i} 鏡（共 {len(shots)} 鏡）")
                visible_shots = shots[start_i:end_i]
            else:
                visible_shots = []
                st.info("目前尚無分鏡，請至分頁 2 由 AI 拆解，或點擊上方「➕ 新增一鏡」。")

            proj_ratio = proj.get("aspect_ratio") or "16:9"
            proj_default_tail = float(proj.get("default_tail_cut") or 0.0)

            for shot in visible_shots:
                render_shot_card(
                    shot_id=shot["id"],
                    proj_id=proj["id"],
                    style_prompt=proj["style_prompt"],
                    proj_ratio=proj_ratio,
                    default_tail_cut=proj_default_tail,
                    lang_mode=lang_mode,
                    global_prompt_mode=global_prompt_mode,
                    dlg_mode=dlg_mode,
                    api_key=api_key,
                    image_model_name=image_model_name,
                    char_map=char_map,
                    clips_dir=clips_dir,
                    kf_dir=kf_dir,
                    voices_dir=voices_dir,
                    ai_engine=ai_engine,
                    video_engine=video_engine,
                    db=db,
                    subtitle_engine=subtitle_engine,
                )

            # ==========================================
            # 長影音自動組裝工廠（兩步驟母帶架構）
            # ==========================================
            st.divider()
            st.subheader("🚀 長影音自動組裝工廠（步驟 A 母帶 → 步驟 B 單次封裝）")

            st.markdown("#### 🎞️ 步驟 A：輸出無 BGM 乾淨母帶與精確時間軸（支援片段快取）")
            a_c1, a_c2, a_c3 = st.columns(3)
            proj_ratio = a_c1.selectbox(
                "輸出比例",
                ["16:9", "9:16"],
                index=0 if (proj.get("aspect_ratio") or "16:9") == "16:9" else 1,
                key=f"stepa_ratio_{proj['id']}",
            )
            proj_tail_cut = a_c2.number_input(
                "預設去尾秒數（裁掉結尾崩壞幀）",
                min_value=0.0,
                max_value=2.0,
                value=float(proj.get("default_tail_cut") or 0.0),
                step=0.1,
                key=f"stepa_tail_{proj['id']}",
            )
            color_label_map = {
                "原始色彩（不調色）": "none",
                "電影微暖調（消除跨平台冷暖差）": "cinematic_warm",
                "日系清冷膠片": "cool_film",
                "高飽和動漫風格": "vivid_anime",
            }
            color_keys = list(color_label_map.values())
            cur_color = proj.get("color_preset") or "none"
            color_idx = color_keys.index(cur_color) if cur_color in color_keys else 0
            picked_color_label = a_c3.selectbox("🎨 全片統一調色濾鏡", list(color_label_map.keys()), index=color_idx, key=f"stepa_color_{proj['id']}")
            color_preset = color_label_map[picked_color_label]

            a_c4, a_c5, a_c6 = st.columns(3)
            transition_sec = a_c4.slider(
                "鏡頭淡入淡出轉場秒數（0 = 無損硬切）",
                0.0,
                1.0,
                float(proj.get("transition_sec") or 0.0),
                0.1,
                key=f"stepa_trans_{proj['id']}",
            )
            intro_up = a_c5.file_uploader("片頭影片 Intro（選填）", type=["mp4", "mov"], key=f"intro_up_{proj['id']}")
            intro_path = persist_project_media(db, proj, "intro_path", intro_up)
            if intro_path:
                i1, i2 = a_c5.columns([3, 1])
                i1.caption(f"✅ 片頭：{intro_path.name}")
                if i2.button("🗑️", key=f"clr_intro_{proj['id']}"):
                    db.update_project(proj["id"], intro_path="")
                    st.rerun()

            outro_up = a_c6.file_uploader("片尾影片 Outro（選填）", type=["mp4", "mov"], key=f"outro_up_{proj['id']}")
            outro_path = persist_project_media(db, proj, "outro_path", outro_up)
            if outro_path:
                o1, o2 = a_c6.columns([3, 1])
                o1.caption(f"✅ 片尾：{outro_path.name}")
                if o2.button("🗑️", key=f"clr_outro_{proj['id']}"):
                    db.update_project(proj["id"], outro_path="")
                    st.rerun()

            master_out = proj_dir / "trimmed" / "master_no_bgm.mp4"
            timeline_json = proj_dir / "trimmed" / "shot_timeline.json"

            def _sync_stepa_to_tab2(pid: int) -> None:
                """Sync Step A ratio/tail settings back to Tab 2 widgets before rerun."""
                if f"stepa_ratio_{pid}" in st.session_state:
                    st.session_state[f"tab2_ratio_{pid}"] = st.session_state[f"stepa_ratio_{pid}"]
                if f"stepa_tail_{pid}" in st.session_state:
                    st.session_state[f"tab2_tail_{pid}"] = float(st.session_state[f"stepa_tail_{pid}"])

            if st.button(
                "🎬 步驟 A：合成無 BGM 乾淨母帶",
                type="primary",
                key=f"run_stepa_{proj['id']}",
                on_click=_sync_stepa_to_tab2,
                args=(proj["id"],),
            ):
                db.update_project(
                    proj["id"],
                    aspect_ratio=proj_ratio,
                    default_tail_cut=proj_tail_cut,
                    color_preset=color_preset,
                    transition_sec=transition_sec,
                )
                pbar = st.progress(0.0, text="準備執行步驟 A...")

                def _on_prog_a(ratio: float, label: str):
                    pbar.progress(min(max(ratio, 0.0), 1.0), text=f"{label} ({int(ratio * 100)}%)")

                try:
                    video_engine.assemble_master_video(
                        shots=shots,
                        work_dir=proj_dir,
                        aspect_ratio=proj_ratio,
                        default_tail_cut=proj_tail_cut,
                        transition_sec=transition_sec,
                        intro_path=intro_path,
                        outro_path=outro_path,
                        color_preset=color_preset,
                        progress_cb=_on_prog_a,
                    )
                    st.success("🎉 步驟 A 完成！已產出乾淨母帶與每鏡時間軸。")
                except Exception as e:
                    st.error(str(e))

            if master_out.exists():
                with st.expander("👁️ 預覽步驟 A 乾淨母帶 (master_no_bgm.mp4)", expanded=False):
                    st.video(str(master_out))

            # ==========================================
            # 步驟 B-1：雙模式智慧字幕
            # ==========================================
            srt_file = proj_dir / "subtitles.srt"
            if master_out.exists():
                st.divider()
                st.markdown("#### 📝 步驟 B-1：雙模式智慧台灣繁體字幕")
                sub_col1, sub_col2 = st.columns(2)
                used_char_names = collect_used_character_names(shots, char_map)

                with sub_col1:
                    use_whisper_align = st.checkbox(
                        "搭配 Whisper 抓取每鏡實際開口時間（未勾選則套用分鏡時段）",
                        value=IS_FULL_MODE,
                        disabled=not IS_FULL_MODE,
                        key=f"align_w_{proj['id']}",
                    )
                    if st.button("📋 模式一：從劇本台詞生成精準字幕", key=f"sub_m1_{proj['id']}"):
                        if not timeline_json.exists():
                            st.error("請先執行步驟 A 產生 shot_timeline.json。")
                        else:
                            with st.spinner("正在對齊劇本台詞與時間軸..."):
                                try:
                                    srt_text = subtitle_engine.generate_script_aligned_srt(
                                        master_video_path=master_out,
                                        timeline_path=timeline_json,
                                        model_size="small",
                                        character_names=used_char_names,
                                        use_whisper_timing=use_whisper_align,
                                    )
                                    srt_file.write_text(srt_text, encoding="utf-8")
                                    st.session_state[f"srt_edit_{proj['id']}"] = srt_text
                                    st.success("模式一字幕生成完成！")
                                except Exception as e:
                                    st.error(f"生成失敗：{e}")

                with sub_col2:
                    w_model = st.selectbox(
                        "Whisper 聽寫模型（Mode 2）",
                        ["small", "medium", "base"],
                        index=0,
                        disabled=not IS_FULL_MODE,
                        key=f"w_model_{proj['id']}",
                    )
                    if st.button(
                        "🎙️ 模式二：純 Whisper 原始聽寫",
                        disabled=not IS_FULL_MODE,
                        key=f"sub_m2_{proj['id']}",
                    ):
                        dialogue_hints = build_dialogue_hints(shots)
                        with st.spinner("Faster-Whisper 正在聽寫純人聲母帶..."):
                            try:
                                srt_text = subtitle_engine.transcribe_video_to_srt(
                                    master_out,
                                    model_size=w_model,
                                    character_names=used_char_names,
                                    dialogue_hints=dialogue_hints,
                                )
                                srt_file.write_text(srt_text, encoding="utf-8")
                                st.session_state[f"srt_edit_{proj['id']}"] = srt_text
                                st.success("模式二聽寫完成！")
                            except Exception as e:
                                st.error(f"聽寫失敗：{e}")

                current_srt = st.session_state.get(
                    f"srt_edit_{proj['id']}",
                    srt_file.read_text(encoding="utf-8") if srt_file.exists() else "",
                )
                edited_srt = st.text_area(
                    "字幕校對區（SRT 格式；封裝時會自動 16–18 字斷行並加上柔順淡入淡出）",
                    value=current_srt,
                    height=200,
                    key=f"srt_area_{proj['id']}",
                )
                st.session_state[f"srt_edit_{proj['id']}"] = edited_srt

                sf_c1, sf_c2, sf_c3 = st.columns(3)
                default_fs, default_mv = default_subtitle_layout(proj_ratio)
                font_size = sf_c1.slider("字體大小", 36, 80, default_fs, 2, key=f"fs_{proj['id']}")
                margin_v = sf_c2.slider("距離底部高度", 30, 350, default_mv, 10, key=f"mv_{proj['id']}")
                fade_ms = sf_c3.slider("進出場淡入淡出 (ms)", 0, 300, 120, 20, key=f"fad_{proj['id']}")
            else:
                edited_srt = ""
                font_size = 56
                margin_v = 65
                fade_ms = 120

            # ==========================================
            # 步驟 B-2：單次最終封裝
            # ==========================================
            st.divider()
            st.markdown("#### 🔥 步驟 B-2：單次最終母帶封裝（降噪 ＋ BGM 閃避 ＋ 兩階段 -14 LUFS ＋ Logo ＋ 動態字幕）")

            b_c1, b_c2 = st.columns([2, 1])
            bgm_up = b_c1.file_uploader("背景音樂 BGM（選填，自動記住）", type=["mp3", "wav", "m4a"], key=f"bgm_up_{proj['id']}")
            bgm_path = persist_project_media(db, proj, "bgm_path", bgm_up)
            if bgm_path:
                bi1, bi2 = b_c1.columns([3, 1])
                bi1.caption(f"✅ 目前 BGM：{bgm_path.name}")
                if bi2.button("🗑️ 移除 BGM", key=f"clr_bgm_{proj['id']}"):
                    db.update_project(proj["id"], bgm_path="")
                    st.rerun()
            bgm_vol = b_c2.slider("BGM 音量", 0.05, 0.50, 0.15, 0.05, key=f"bgm_vol_{proj['id']}")

            opt_1, opt_2, opt_3, opt_4 = st.columns(4)
            audio_ducking = opt_1.checkbox(
                "🎚️ 人聲閃避 BGM",
                value=bool(proj.get("audio_ducking", 1)),
                key=f"duck_{proj['id']}",
            )
            denoise_enabled = opt_2.checkbox(
                "🔇 音軌輕量降噪 (afftdn)",
                value=bool(proj.get("denoise_enabled", 0)),
                key=f"dn_{proj['id']}",
            )
            loudnorm_enabled = opt_3.checkbox(
                "🔊 兩階段 -14 LUFS 響度標準化",
                value=True,
                key=f"ln_{proj['id']}",
            )
            burn_subtitles = opt_4.checkbox(
                "💬 燒錄動態繁體字幕",
                value=should_burn_subtitles(edited_srt),
                key=f"burn_sub_{proj['id']}",
            )

            lg_c1, lg_c2, lg_c3 = st.columns([2, 1, 1])
            logo_up = lg_c1.file_uploader("角落浮水印 PNG Logo（選填，自動記住）", type=["png", "webp"], key=f"logo_up_{proj['id']}")
            logo_path = persist_project_media(db, proj, "logo_path", logo_up)
            if logo_path:
                li1, li2 = lg_c1.columns([3, 1])
                li1.caption(f"✅ 目前 Logo：{logo_path.name}")
                if li2.button("🗑️ 移除 Logo", key=f"clr_logo_{proj['id']}"):
                    db.update_project(proj["id"], logo_path="")
                    st.rerun()
            logo_pos_map = {
                "右上角": "top_right",
                "左上角": "top_left",
                "右下角": "bottom_right",
                "左下角": "bottom_left",
            }
            logo_pos_label = lg_c2.selectbox("Logo 位置", list(logo_pos_map.keys()), index=0, key=f"lpos_{proj['id']}")
            logo_width = lg_c3.slider("Logo 寬度 (px)", 60, 360, 160, 10, key=f"lw_{proj['id']}")

            final_out = proj_dir / f"project_{proj['id']}_FINAL.mp4"

            if st.button("🏆 執行步驟 B：單次編碼封裝最終成片", type="primary", key=f"run_stepb_{proj['id']}"):
                if not master_out.exists():
                    st.error("請先執行「步驟 A」產生乾淨母帶！")
                else:
                    db.update_project(
                        proj["id"],
                        audio_ducking=audio_ducking,
                        denoise_enabled=denoise_enabled,
                    )
                    ass_file = None
                    if burn_subtitles and edited_srt.strip():
                        srt_file.write_text(edited_srt, encoding="utf-8")
                        ass_file = proj_dir / "subtitles.ass"
                        subtitle_engine.srt_text_to_ass_file(
                            srt_text=edited_srt,
                            ass_path=ass_file,
                            aspect_ratio=proj_ratio,
                            font_size=font_size,
                            margin_v=margin_v,
                            fade_ms=fade_ms,
                        )

                    pbar_b = st.progress(0.0, text="準備執行步驟 B...")

                    def _on_prog_b(ratio: float, label: str):
                        pbar_b.progress(min(max(ratio, 0.0), 1.0), text=f"{label} ({int(ratio * 100)}%)")

                    try:
                        video_engine.package_final_video(
                            master_path=master_out,
                            output_path=final_out,
                            bgm_path=bgm_path,
                            bgm_volume=bgm_vol,
                            audio_ducking=audio_ducking,
                            denoise_enabled=denoise_enabled,
                            loudnorm_enabled=loudnorm_enabled,
                            logo_path=logo_path,
                            logo_position=logo_pos_map[logo_pos_label],
                            logo_scale_width=logo_width,
                            ass_path=ass_file,
                            progress_cb=_on_prog_b,
                        )
                        st.success(f"🏆 最終成片已完成：{final_out.name}")
                    except Exception as e:
                        st.error(str(e))

            if final_out.exists():
                st.video(str(final_out))
                if st.button("📂 開啟影片輸出資料夾", key=f"open_out_{proj['id']}"):
                    open_windows_folder(proj_dir)


def main() -> None:
    from infra.adapters import RealAIEngine, RealDB, RealSubtitleEngine, RealVideoEngine

    render_page(
        ai_engine=RealAIEngine(),
        video_engine=RealVideoEngine(),
        db=RealDB(),
        subtitle_engine=RealSubtitleEngine(),
    )


if __name__ == "__main__":
    main()
