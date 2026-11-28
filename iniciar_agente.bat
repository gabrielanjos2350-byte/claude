@echo off
REM Inicia o agente de atendimento (um ciclo a cada 30 minutos). Feche esta janela para parar.
cd /d "%~dp0"
if exist .venv\Scripts\activate.bat call .venv\Scripts\activate.bat
python -m agente rodar
pause
