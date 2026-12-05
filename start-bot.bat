@echo off
setlocal
pushd "%~dp0" || (pause & exit /b 1)

if exist ".env" goto run
copy /y ".env.example" ".env" >nul
if errorlevel 1 (
  echo Could not create .env from .env.example.
  popd
  pause
  exit /b 1
)
start "" notepad.exe ".env"
echo Fill in .env, save it, then double-click this launcher again.
popd
pause
exit /b 0

:run
python -c "import os, runpy; from pathlib import Path; keys = {'TELEGRAM_BOT_TOKEN', 'TELEGRAM_ADMIN_IDS', 'DISCORD_BOT_TOKEN', 'DISCORD_GUILD_ID'}; rows = (line.strip().partition('=') for line in Path('.env').read_text(encoding='utf-8-sig').splitlines()); os.environ.update({k.strip(): v.strip() for k, eq, v in rows if eq and k.strip() in keys}); runpy.run_path('bot.py', run_name='__main__')"
set "BOT_EXIT=%ERRORLEVEL%"
popd
pause
exit /b %BOT_EXIT%
