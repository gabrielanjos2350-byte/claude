@echo off
REM Faz o agente iniciar sozinho sempre que voce entrar no Windows.
cd /d "%~dp0"
set "ATALHO=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\Agente de Atendimento.lnk"
powershell -NoProfile -Command "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:ATALHO); $s.TargetPath='%~dp0iniciar_agente.bat'; $s.Arguments='--aguardar'; $s.WorkingDirectory='%~dp0'; $s.WindowStyle=7; $s.Save()"
if exist "%ATALHO%" (
  echo Pronto! O agente vai iniciar sozinho sempre que voce entrar no Windows.
  echo Para desfazer, rode remover_inicio_automatico.bat
) else (
  echo Nao consegui criar o atalho. Crie manualmente: Win+R, shell:startup, e coloque um atalho do iniciar_agente.bat
)
pause
