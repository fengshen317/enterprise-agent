@echo off
setlocal EnableExtensions DisableDelayedExpansion
set "BASH_EXE=%ProgramFiles%\Git\bin\bash.exe"
if not exist "%BASH_EXE%" (
    echo FAIL: Git for Windows was not found under Program Files.
    exit /b 1
)
set "BASH_ENV="
set "INSTALL=%~dp0install-auto-release.sh"
set "INSTALL=%INSTALL:\=/%"
"%BASH_EXE%" --noprofile --norc "%INSTALL%"
exit /b %errorlevel%
