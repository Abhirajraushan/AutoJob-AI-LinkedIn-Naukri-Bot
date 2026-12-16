@echo off
cd /d "%~dp0"
echo ========================================================
echo Starting 50 AUTO-APPLY on LinkedIn (Backend Profile)
echo ========================================================
echo Note: If you are not already logged in, complete the LinkedIn
echo login in the browser, then press Enter here.
echo ========================================================
python -m src.main run --site linkedin --profile backend --auto --no-ask --limit 50
pause

