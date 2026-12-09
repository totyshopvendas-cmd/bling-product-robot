@echo off
setlocal
cd /d "%~dp0"

echo ================================================
echo   BANCO DE IMAGENS JONHDROP
echo ================================================
echo.

where py >nul 2>nul
if errorlevel 1 (
  echo Python nao foi encontrado neste computador.
  echo Instale o Python 3 em https://www.python.org/downloads/windows/
  echo Durante a instalacao, marque: Add python.exe to PATH
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo Preparando o robo pela primeira vez...
  py -3 -m venv .venv
  if errorlevel 1 goto :erro
)

if not exist ".venv\.pronto" (
  echo Instalando o navegador necessario. Aguarde...
  ".venv\Scripts\python.exe" -m pip install --upgrade pip
  ".venv\Scripts\python.exe" -m pip install playwright
  ".venv\Scripts\python.exe" -m playwright install chromium
  if errorlevel 1 goto :erro
  type nul > ".venv\.pronto"
)

".venv\Scripts\python.exe" johndrop_image_bank.py
if errorlevel 1 goto :erro

echo.
echo Processo concluido. Confira a pasta Imagens Jonh.
pause
exit /b 0

:erro
echo.
echo Ocorreu um erro durante a instalacao ou execucao.
pause
exit /b 1
