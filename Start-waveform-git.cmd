@echo off
cd /d "%~dp0"
python -m waveform_git.gui
if errorlevel 1 pause
