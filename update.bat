@echo off
rem Usage:
rem   update.bat --status
rem   update.bat --paks "D:\Games\RocoKingdomWorld\Win64\NRC\Content\Paks"
rem   update.bat --one-click [--paks DIR] [--api-usage --token TOKEN]
rem   update.bat --usage-json FILE | --auth-dir DIR
set "PY=D:\conda_envs\roco_tactics\python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" "%~dp0scripts\update_data.py" %*
