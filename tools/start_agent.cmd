@echo off
rem Halo720 PC agent: starts it hidden now and registers a per-user scheduled task ("Halo720 Agent", every
rem minute + at logon) that keeps it running - a second supervisor exits at once. Double-click once.
rem The agent folder is the checkout's sibling: <project>\agent. Log: agent\agent.log
rem Restart: create agent\restart.flag   Stop: create agent\stop.flag
cd /d "%~dp0.."
del /q "..\agent\stop.flag" 2>nul
set PYW=
for /f "delims=" %%i in ('where pythonw 2^>nul') do if not defined PYW set "PYW=%%i"
if not defined PYW (echo pythonw not found on PATH & pause & exit /b 1)
schtasks /create /f /tn "Halo720 Agent" /sc minute /mo 1 /tr "\"%PYW%\" \"%~dp0agent_supervisor.pyw\"" >nul && echo scheduled task "Halo720 Agent" registered (every minute)
start "" "%PYW%" "%~dp0agent_supervisor.pyw"
echo Halo720 agent started (hidden). See ..\agent\agent.log
timeout /t 3 >nul
