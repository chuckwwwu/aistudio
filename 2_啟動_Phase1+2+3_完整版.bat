@echo off
chcp 65001 >nul
cd /d "%~dp0"
title AI Video Studio - Phase 1+2+3 (Full)

echo ==================================================
echo   AI Video Studio - Phase 1+2+3 (全功能完整版)
echo ==================================================

set NEED_RESTART=0

where python >nul 2>nul
if %errorlevel% neq 0 (
    echo [安裝] 未偵測到 Python，正在透過 winget 自動安裝 Python 3.12...
    winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements
    set NEED_RESTART=1
)

where ffmpeg >nul 2>nul
if %errorlevel% neq 0 (
    echo [安裝] 未偵測到 FFmpeg，正在透過 winget 自動安裝 FFmpeg...
    winget install -e --id Gyan.FFmpeg --accept-package-agreements --accept-source-agreements
    set NEED_RESTART=1
)

if "%NEED_RESTART%"=="1" (
    echo.
    echo [完成] 系統必要軟體剛安裝完畢！
    echo 請按任意鍵關閉此視窗，並「再點一次本檔案」即可讓環境生效並啟動程式。
    pause
    exit /b
)

set VENV_DIR=.venv_p123
if not exist "%VENV_DIR%\Scripts\python.exe" (
    echo [環境] 首次啟動，正在建立獨立虛擬環境 .venv_p123 ...
    python -m venv "%VENV_DIR%"
)

if not exist "%VENV_DIR%\.installed_ok" (
    echo [套件] 正在安裝 Phase 1+2+3 全功能套件（含 Whisper 語音與繁體轉換）...
    "%VENV_DIR%\Scripts\python.exe" -m pip install --upgrade pip
    "%VENV_DIR%\Scripts\pip.exe" install -r requirements_p123.txt
    if %errorlevel% neq 0 (
        echo [錯誤] 套件安裝失敗，請檢查網路連線。
        pause
        exit /b
    )
    echo ok > "%VENV_DIR%\.installed_ok"
)

echo [啟動] 正在開啟全功能瀏覽器工作台（使用期間請勿關閉此黑色視窗）...
set STUDIO_MODE=P123
"%VENV_DIR%\Scripts\streamlit.exe" run app.py
pause