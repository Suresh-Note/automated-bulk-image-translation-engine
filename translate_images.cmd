@echo off
setlocal
if "%~1"=="" goto frontend
if /i "%~1"=="frontend" goto frontend
if /i "%~1"=="batch" goto batch
if /i "%~1"=="backend" goto backend
if /i "%~1"=="n8n" goto n8n
goto usage

:batch
title Image Text Translate - Auto Runner
color 0A
cls

echo.
echo  =============================================
echo   IMAGE TEXT TRANSLATE - ONE-CLICK RUNNER
echo  =============================================
echo.
echo  Starting... Please wait.
echo.

powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\translate_images.ps1"
set "RESULT=%ERRORLEVEL%"

echo.
if %RESULT% EQU 0 (
    echo  =============================================
    echo   FINISHED - See summary above
    echo  =============================================
) else (
    echo  =============================================
    echo   FINISHED WITH ERRORS - Check output above
    echo  =============================================
)
echo.
pause
exit /b %RESULT%

:backend
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\start_backend.ps1"
exit /b %ERRORLEVEL%

:n8n
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\start_n8n.ps1"
exit /b %ERRORLEVEL%

:frontend
title Image Text Translate - Frontend
echo Starting Image Translate...
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\start_frontend.ps1" -Docker
set "RESULT=%ERRORLEVEL%"
if not "%RESULT%"=="0" (
    echo.
    echo Image Translate could not open. See the error above.
    pause
)
exit /b %RESULT%

:usage
echo Usage: translate_images.cmd [frontend ^| batch ^| backend ^| n8n]
exit /b 2
