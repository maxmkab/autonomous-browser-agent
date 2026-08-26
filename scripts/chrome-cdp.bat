@echo off
REM Запуск Chrome с CDP-портом на Windows. Использование: scripts\chrome-cdp.bat [порт]
setlocal
set PORT=%1
if "%PORT%"=="" set PORT=9222
set PROFILE=%USERPROFILE%\.chrome-agent-profile
set CHROME=%ProgramFiles%\Google\Chrome\Application\chrome.exe
if not exist "%CHROME%" set CHROME=%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe
if not exist "%PROFILE%" mkdir "%PROFILE%"
echo CDP: http://127.0.0.1:%PORT%   profile: %PROFILE%
start "" "%CHROME%" --remote-debugging-port=%PORT% --user-data-dir="%PROFILE%" --no-first-run --no-default-browser-check --disable-blink-features=AutomationControlled about:blank
endlocal
