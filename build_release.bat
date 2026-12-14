@echo off
chcp 65001 >nul
set "PY=D:\conda_envs\roco_tactics\python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" "%~dp0scripts\build_release.py" %*
