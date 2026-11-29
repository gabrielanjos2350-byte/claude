@echo off
REM Inicia o agente de atendimento (um ciclo a cada 30 minutos). Feche esta janela para parar.
cd /d "%~dp0"
REM Quando abre junto com o Windows, espera 1 minuto para a internet conectar.
if "%1"=="--aguardar" timeout /t 60 /nobreak >nul
if exist .venv\Scripts\activate.bat call .venv\Scripts\activate.bat
python -m agente rodar
pause
