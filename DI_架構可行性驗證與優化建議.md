# AI 製片中控台：依賴注入（DI）與 Mock 測試架構可行性驗證與優化建議

> 檢視基準：目前工作區程式碼（`app.py`、`db.py`、`ai_engine.py`、`video_engine.py`、`subtitle_engine.py`、`requirements_p12.txt`、`requirements_p123.txt`）  
> 執行環境：`Python 3.12.10`（`.venv_p123`）、Streamlit `1.68.0`

---

## 1. 總結評估（可行性結論）

| 評估項目 | 結論 |
| :--- | :--- |
| **整體可行性** | **高度可行（建議執行）**。方案核心「以可測試性倒逼架構解耦」與本專案現況高度契合。 |
| **選型判斷** | 選定「點子 1（手動 DI + `typing.Protocol` + `pytest` Mock 測試）」完全正確；相較於把全域狀態塞進 `st.session_state` 或引入重型 DI 容器，手動參數注入最符合 Streamlit 的無狀態 rerun 模型。 |
| **實作風險** | **低至中**。主要風險不在 DI 本身，而在 **覆蓋率計算稀釋、`grep` 驗收誤報、缺少 `.gitignore` 與 `subtitle_engine` 未納入 Protocol** 等細節，預先調整即可避開。 |

---

## 2. 現況盤點（為什麼這個方案適合本專案）

在檢視專案原始碼後，目前架構其實已經具備「引擎層分離」的雛形，但卡在 **`app.py` 承擔過多流程膠水與檔案操作**：

1. **已與 Streamlit 解耦的底層模組**
   - `db.py`（SQLite CRUD 與資產目錄管理）、`ai_engine.py`（劇本拆解與跨平台 Prompt 組裝）、`video_engine.py`（FFmpeg 母帶與封裝）、`subtitle_engine.py`（Whisper 對齊與 ASS 字幕）皆**沒有** `import streamlit`。
2. **目前阻礙單元測試的關鍵痛點**
   - **頂層副作用（Side Effects）**：`app.py` 模組頂層直接呼叫 `st.set_page_config(...)` 與 `db.init_db()`，導致測試程式一 `import app` 就觸發 Streamlit 執行期與資料庫初始化。
   - **業務邏輯與 `st.session_state` 混寫**：例如 `delete_shot_keyframe`、`delete_shot_voice`、`delete_shot_clip`、`persist_project_media` 等函式同時做了「實體檔案讀寫/刪除」、「DB 更新」與「`st.session_state` 版本遞增」。
   - **外部 SDK 頂層載入**：`ai_engine.py` 頂層直接 `from google import genai`，使得其中的純字串邏輯（如 `build_platform_prompt`、`detect_shot_warnings`、`estimate_recommended_shots`）無法在未安裝 `google-genai` 的輕量 CI 環境被單獨匯入測試。
   - **隱藏 Bug（實作解耦時可順帶修復）**：目前 `app.py` 分鏡卡片的「確認刪除」按鈕僅呼叫 `db.delete_shot(shot_id)`，**並未清理該分鏡對應的實體 `clip_path`、`keyframe_path`、`voice_path`**，長期使用會留下孤兒檔案；透過抽離 `core/shot_logic.py` 即可統一補齊實體檔清理並以單元測試鎖定行為。

---

## 3. 原提案逐項驗證與實務盲點（Pitfalls）

### 3.1 階段 1：邏輯剝離（`core/` 套件）

- **可行部分**：
  - `find_latest_downloaded_video`、`format_file_age`、`extract_shot_number`、`.env` API Key 讀寫（`load_saved_api_key`、`save_api_key_to_env`、`clear_saved_api_key`）皆屬純函式或僅依賴 `pathlib.Path`，可直接遷移至 `core/file_utils.py`。
  - 建議在 `find_latest_downloaded_video(downloads_dir: Path | None = None)` 與 `format_file_age(path: Path, now: float | None = None)` 預留可選參數，測試時才能用 `tmp_path` 與固定時間戳進行確定性驗證，避免依賴本機 `~/Downloads`。
- **需注意的邊界**：
  - `persist_project_media` 與 `delete_shot_*` 內含 `st.session_state` 的重繪版本號（如 `kf_ver_{shot_id}`）與上傳簽章去重邏輯。**正確切法**是將「寫檔 + `db.update_project` / 刪檔 + `db.update_shot`」抽進 `core/`，而在 `app.py` 保留一層極薄的 UI wrapper 專門處理 `st.session_state`。

### 3.2 階段 1：`typing.Protocol` 介面定義

- **可行部分**：
  - 專案使用 `Python 3.12.10`，原生完整支援 `typing.Protocol` 與 `@runtime_checkable`，無需額外套件。
- **與實際程式碼的落差（需對齊）**：
  1. **方法名稱對齊**：提案中的 `AIEngineProtocol.generate_summary`、`VideoEngineProtocol.cut_clip` 為概念舉例，實際程式碼對應的公開介面為：
     - `AIEngineProtocol`：`AI_PLATFORMS`、`PROMPT_MODES`、`CLIP_DURATION_PRESETS`、`get_clip_duration_preset`、`estimate_recommended_shots`、`detect_shot_warnings`、`get_recommended_refs`、`build_platform_prompt`、`generate_storyboard`、`optimize_asset_metadata`、`generate_keyframe_image`。
     - `VideoEngineProtocol`：`check_ffmpeg`、`extract_last_frame`、`assemble_master_video`、`package_final_video`。
  2. **遺漏第 4 個引擎依賴 `SubtitleEngineProtocol`**：`app.py` 目前也直接依賴 `subtitle_engine`（`is_subtitle_engine_available`、`generate_script_aligned_srt`、`transcribe_video_to_srt`、`srt_text_to_ass_file`）。若未替它定義 `SubtitleEngineProtocol` 並注入，`app.py` 頂層仍會保留 `import subtitle_engine`，無法達成完全解耦。

### 3.3 階段 2：手動 DI 與 Streamlit 執行模型相容性

- **啟動區塊 `if __name__ == "__main__": main()`**：
  - **可運作**：使用 `streamlit run app.py` 時，`__name__` 為 `"__main__"`，因此 `main()` 會正常觸發；而測試環境執行 `import app` 時則不會觸發，能安全檢查函式簽章與架構邊界。
  - **未來擴充提醒**：若日後改用 `st.navigation` + `st.Page("app.py")` 多頁面架構，被載入的子頁面 `__name__` 不一定是 `"__main__"`，屆時需調整入口結構（目前單頁架構不受影響）。
- **`@st.fragment`（`render_shot_card`）的參數傳遞**：
  - `app.py` 使用 `@st.fragment` 做單鏡卡片局部刷新。重構時需將 `ai_engine`、`video_engine`、`db` 顯式作為參數傳入 `render_shot_card(...)`，並確保 `render_shot_card` 維持在模組層級定義、不直接存取全域變數。
- **`st.set_page_config(...)` 呼叫順序**：
  - 必須保留為 `render_page(...)` 內**第一個**執行的 Streamlit API，且不可在 `render_page` 之前呼叫任何 `st.*` 元件。

### 3.4 階段 2：`pytest`、驗收標準與 GitHub Actions CI 的實務陷阱

1. **陷阱 1：覆蓋率 > 60% 被 `adapters.py` 與 `protocols.py` 稀釋**
   - 若將 `RealAIEngine` / `RealDB` 等 adapter 放在 `core/adapters.py`，而 CI 在「無 Streamlit、無 `google-genai`、無 `faster-whisper`」環境下跑 `pytest --cov=core`，`adapters.py` 與 `protocols.py`（純介面宣告）將計入分母卻幾乎零覆蓋，可能把整體覆蓋率拉低。
2. **陷阱 2：`grep -r "st\." core/` 的字串誤報（False Positive）**
   - `st.` 在正規表示式中若未加詞邊界，**會誤中正常 Python 程式碼**——例如 `dest.write_bytes(...)` 中的 `st.`！建議在 CI 與測試中改用詞邊界正規表示式 `(?<![a-zA-Z0-9_])st\.`，或直接用 Python `ast` 解析 AST 檢查。
3. **陷阱 3：`MagicMock()` 與 `@runtime_checkable Protocol` 屬性檢查**
   - 在 Python 3.12 中，對帶有屬性宣告（如 `AI_PLATFORMS`、`PROJ_DIR`）的 `@runtime_checkable` Protocol 執行 `isinstance(MagicMock(), AIEngineProtocol)` **預設會回傳 `False`**（因為純 `MagicMock()` 尚未存取過這些屬性）。測試時應使用 `MagicMock(spec=AIEngineProtocol)`，或撰寫輕量的 in-memory `FakeDB` / `FakeAIEngine`。
4. **陷阱 4：工作區尚未初始化 Git 且缺乏 `.gitignore`**
   - 目前工作區根目錄包含機密檔 `.env` 與本機資料庫 `studio.db`（約 200 KB），且尚未存在 `.git` 與 `.gitignore`。在推送至 GitHub 啟用 Actions CI 前，**務必先建立 `.gitignore`** 排除 `.env`、`studio.db`、`projects/`、`assets/`、`.venv_p123/`、`__pycache__/`。

---

## 4. 具體優化調整建議（依優先級排序）

### P0（實作前必調整）
1. **將具體實作 Adapter 移出純邏輯覆蓋範圍**
   - 建議將 `RealAIEngine`、`RealVideoEngine`、`RealSubtitleEngine`、`RealDB` 放至 `infra/adapters.py`（或保留在 `core/adapters.py` 並在 `pyproject.toml` / `.coveragerc` 中 `omit` `core/adapters.py` 與 `core/protocols.py`），讓 `--cov=core --cov-fail-under=60` 精準反映核心業務邏輯覆蓋率。
2. **補齊 `SubtitleEngineProtocol` 並維持 4 個注入參數**
   - `render_page(ai_engine, video_engine, db, subtitle_engine)`，徹底消除 `app.py` 頂層對任何具體引擎/DB 的依賴。
3. **補建 `.gitignore` 與 `requirements-dev.txt`**
   - CI 僅需安裝 `pytest` 與 `pytest-cov`（列於 `requirements-dev.txt`），不需安裝 `requirements_p12.txt` / `requirements_p123.txt`，即可真正驗證「無 Streamlit、無網路、無 GPU」執行。

### P1（顯著提升可維護性與測試品質）
4. **改用「AST 架構測試 + 詞邊界 Regex」取代單純 `grep -r "st\." core/`**
   - 在 `tests/test_architecture.py` 中用 `ast.parse` 檢查：
     - `core/` 下所有檔案無 `import streamlit` / `from streamlit` 及 `st.*` 呼叫。
     - `app.py` 模組頂層無 `ai_engine`、`db`、`video_engine`、`subtitle_engine`、`adapters` 的 `import`。
5. **依職責拆細 `DBProtocol` 或提供共用 `FakeDB`**
   - 目前 `db.py` 約有 24 個函式；若將單一巨型 `DBProtocol` 拆分為 `ProjectRepoProtocol`、`AssetRepoProtocol`、`ShotRepoProtocol`（或讓 `RealDB` 同時實作三者），測試某個單元時就不需要 Mock 整個資料庫介面。

### P2（後續延伸優化）
6. **將 `ai_engine.py` 的 `from google import genai` 改為函式內延遲匯入（Lazy Import）**
   - `ai_engine.py` 內有大量純邏輯（如 `build_platform_prompt`、`detect_shot_warnings`、`extract_shot_number` 等概念相近的文字組裝），目前因檔案第 5 行頂層 `from google import genai` 而無法在無 SDK 環境被 `pytest` 匯入。改為僅在呼叫 API 的函式（`generate_storyboard`、`optimize_asset_metadata`、`generate_keyframe_image`）內 import，即可把既有 Prompt 組裝邏輯也納入無網路 CI 測試。

---

## 5. 原提案 vs 優化調整對照表

| 階段 / 項目 | 原提案規劃 | 驗證結果 | 建議優化調整 |
| :--- | :--- | :--- | :--- |
| **階段 1：邏輯剝離 (`core/`)** | 抽離 DB CRUD、檔案掃描、Prompt 組裝、剪輯參數計算 | **正確可行**，且能順帶修復刪鏡片未刪實體檔的孤兒檔問題 | 檔案掃描與時間計算加入可選參數（`downloads_dir`、`now`）以便測試；`st.session_state` 版本號留在 `app.py` thin wrapper |
| **階段 1：`Protocol` 介面** | 定義 `AIEngineProtocol`、`VideoEngineProtocol` | **方向正確**，但漏了字幕引擎且範例方法名與實碼不同 | 依實際方法簽章定義，並補齊 `SubtitleEngineProtocol`；可考慮拆細 `DBProtocol` |
| **階段 2：`app.py` 手動 DI** | `render_page(ai_engine, video_engine, db)` 注入 | **可行**，需配合 `@st.fragment` 與 `set_page_config` 順序 | 將 4 個依賴顯式傳給 `render_page` 與 `render_shot_card`；`Real*` adapter 延遲載入 |
| **階段 2：`pytest` 與 CI** | 無 Streamlit/網路/GPU 通過，`--cov` > 60% | **可行**，但若 `adapters.py` 計入 `--cov=core` 會稀釋覆蓋率 | Adapter 移至 `infra/` 或設定 coverage `omit`；補上 `requirements-dev.txt` 與 `.gitignore` |
| **驗收：`grep -r "st\." core/`** | 以字串搜尋驗證無 Streamlit 依賴 | **易誤報**（會誤抓 `dest.write_bytes`） | 改用詞邊界 Regex `(?<![a-zA-Z0-9_])st\.` 搭配 `ast.parse` 架構測試 |
