@echo off
rem Run as Administrator for live Npcap capture. Demo mode: run.bat --demo
set "PY=D:\conda_envs\roco_tactics\python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" "%~dp0main.py" %*
