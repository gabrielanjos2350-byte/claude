@echo off
REM Desfaz o inicio automatico do agente junto com o Windows.
set "ATALHO=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\Agente de Atendimento.lnk"
if exist "%ATALHO%" del "%ATALHO%"
echo Inicio automatico removido.
pause
