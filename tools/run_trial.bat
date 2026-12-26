@echo off
rem Double-click to run the trial: the real system does a day of work on sample inputs. Nothing is sent anywhere.
rem It uses the free AI keys in .env and up to 6 jobs on your own Claude Code. The report opens when it finishes.
cd /d "%~dp0.."
".venv\Scripts\python.exe" -m app.trial --lane-jobs 6
for /f "delims=" %%d in ('dir /b /ad /o-n "data\trial" 2^>nul') do (start "" "data\trial\%%d\report.md" & goto :done)
:done
pause
