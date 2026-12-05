@echo off
setlocal EnableExtensions DisableDelayedExpansion
set "BASH_EXE=%ProgramFiles%\Git\bin\bash.exe"
if not exist "%BASH_EXE%" (
    for /f "delims=" %%G in ('where git.exe 2^>nul') do (
        if exist "%%~dpG..\bin\bash.exe" set "BASH_EXE=%%~dpG..\bin\bash.exe"
    )
)
if not exist "%BASH_EXE%" exit /b 1
set "BASH_ENV="
set "SETUP=%~dp0stage-knowledge-config.sh"
set "SETUP=%SETUP:\=/%"
"%BASH_EXE%" --noprofile --norc "%SETUP%" || exit /b 1
call "%~dp0windows-update.cmd" || exit /b 1
echo OK: Production native knowledge configuration is ready.
