@echo off
setlocal EnableExtensions DisableDelayedExpansion
if /i not "%ProgramData%"=="C:\ProgramData" exit /b 1
set "TARGET=%ProgramData%\ssh\enterprise-agent-auto"
if not exist "%TARGET%\windows-entry.cmd" exit /b 1
if not exist "%TARGET%\receiver.sh" exit /b 1
if not exist "%TARGET%\base-fingerprint.sh" exit /b 1
if not exist "%~dp0receiver.sh" exit /b 1
if not exist "%~dp0base-fingerprint.sh" exit /b 1
set "BASH_EXE=%ProgramFiles%\Git\bin\bash.exe"
if not exist "%BASH_EXE%" (
    for /f "delims=" %%G in ('where git.exe 2^>nul') do (
        if exist "%%~dpG..\bin\bash.exe" set "BASH_EXE=%%~dpG..\bin\bash.exe"
    )
)
if not exist "%BASH_EXE%" exit /b 1
mkdir "%TARGET%\deploy.lock" || exit /b 75
set "SUFFIX=%RANDOM%%RANDOM%"
set "BASH_ENV="
set "SCRIPT_DIR=%TARGET:\=/%"
for %%F in (base-fingerprint receiver) do (
    if exist "%TARGET%\%%F.previous-%SUFFIX%.sh" goto :failed
    if exist "%TARGET%\%%F.staging-%SUFFIX%.sh" goto :failed
    copy /b "%TARGET%\%%F.sh" "%TARGET%\%%F.previous-%SUFFIX%.sh" >nul || goto :failed
    copy /b "%~dp0%%F.sh" "%TARGET%\%%F.staging-%SUFFIX%.sh" >nul || goto :failed
    "%BASH_EXE%" --noprofile --norc -n "%SCRIPT_DIR%/%%F.staging-%SUFFIX%.sh" || goto :failed
)
rem 指纹脚本兼容旧模式，先替换它可避免新版接收器读到旧脚本。
move /y "%TARGET%\base-fingerprint.staging-%SUFFIX%.sh" "%TARGET%\base-fingerprint.sh" >nul || goto :failed
move /y "%TARGET%\receiver.staging-%SUFFIX%.sh" "%TARGET%\receiver.sh" >nul || goto :failed
rmdir "%TARGET%\deploy.lock" || exit /b 1
echo OK: Production receiver updated.
exit /b 0

:failed
rmdir "%TARGET%\deploy.lock"
echo FAIL: Production receiver update did not complete.
exit /b 1
