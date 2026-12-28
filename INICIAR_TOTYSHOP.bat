@echo off
setlocal enabledelayedexpansion
title TotyShop - Painel Local
cd /d "%~dp0"
set "ROOT=%~dp0"

echo ==================================================
echo   TotyShop - instalacao e painel local (Windows)
echo ==================================================
echo.
echo Na PRIMEIRA vez pode demorar alguns minutos (downloads).
echo Nas proximas vezes o painel abre em poucos segundos.
echo.

rem ---------------------------------------------------------------
rem  1) Python
rem ---------------------------------------------------------------
call :findpython
if not defined PY (
  echo Python nao encontrado. Tentando instalar automaticamente...
  call :wingetinstall Python.Python.3.11
  set "PATH=%LOCALAPPDATA%\Programs\Python\Python311;%LOCALAPPDATA%\Programs\Python\Python311\Scripts;%LOCALAPPDATA%\Python\Launcher;%ProgramFiles%\Python311;%PATH%"
  call :findpython
)
if not defined PY goto needrestart

rem ---------------------------------------------------------------
rem  2) Node.js
rem ---------------------------------------------------------------
where node >nul 2>&1
if errorlevel 1 (
  echo Node.js nao encontrado. Tentando instalar automaticamente...
  call :wingetinstall OpenJS.NodeJS.LTS
  set "PATH=%ProgramFiles%\nodejs;%PATH%"
)
where node >nul 2>&1
if errorlevel 1 goto needrestart

rem ---------------------------------------------------------------
rem  3) Configuracao inicial (backend\.env)
rem ---------------------------------------------------------------
if not exist "backend\.env" (
  echo Criando configuracao inicial backend\.env ...
  > "backend\.env" echo # Criado automaticamente pelo INICIAR_TOTYSHOP.bat
  >> "backend\.env" echo # Client ID/Secret do Bling e chave de IA: preencha pelo painel em Configuracoes.
  >> "backend\.env" echo APP_BASE_URL=http://127.0.0.1:8000
  >> "backend\.env" echo MONGO_URL=memory://local
  >> "backend\.env" echo DB_NAME=totyshop
  >> "backend\.env" echo PLAYWRIGHT_BROWSERS_PATH=./tools/ms-playwright
  >> "backend\.env" echo APP_SECRET=totyshop-!RANDOM!-!RANDOM!-!RANDOM!-!RANDOM!
  >> "backend\.env" echo APP_PASSWORD=
  >> "backend\.env" echo TZ_LOCAL=America/Sao_Paulo
  >> "backend\.env" echo BLING_AUTHORIZE_URL=https://www.bling.com.br/Api/v3/oauth/authorize
  >> "backend\.env" echo BLING_TOKEN_URL=https://www.bling.com.br/Api/v3/oauth/token
  >> "backend\.env" echo BLING_API_BASE_URL=https://api.bling.com.br/Api/v3
)

rem ---------------------------------------------------------------
rem  4) Ambiente Python + dependencias + Chromium
rem ---------------------------------------------------------------
if not exist "backend\.venv\Scripts\activate.bat" (
  echo Criando ambiente Python...
  %PY% -m venv "backend\.venv"
)
call "backend\.venv\Scripts\activate.bat"

if not exist "backend\.venv\.req-ok-local-v1" (
  echo Instalando dependencias Python - so na primeira vez...
  python -m pip install -q --upgrade pip
  python -m pip install -q -r "backend\requirements.txt"
  if errorlevel 1 (
    echo.
    echo ERRO ao instalar as dependencias Python. Verifique a internet e rode de novo.
    pause
    exit /b 1
  )
  echo. > "backend\.venv\.req-ok-local-v1"
)

set "PLAYWRIGHT_BROWSERS_PATH=%ROOT%tools\ms-playwright"
if not exist "%PLAYWRIGHT_BROWSERS_PATH%" mkdir "%PLAYWRIGHT_BROWSERS_PATH%"
set "SYS_BROWSER="
if exist "%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe" set "SYS_BROWSER=1"
if exist "%ProgramFiles%\Microsoft\Edge\Application\msedge.exe" set "SYS_BROWSER=1"
if exist "%ProgramFiles%\Google\Chrome\Application\chrome.exe" set "SYS_BROWSER=1"
if exist "%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe" set "SYS_BROWSER=1"
if defined SYS_BROWSER (
  echo Navegador do Windows ^(Edge/Chrome^) detectado: robo pronto para usar.
) else (
  dir /b "%PLAYWRIGHT_BROWSERS_PATH%\chromium*" >nul 2>&1
  if errorlevel 1 (
    echo Baixando o navegador do robo ^(Chromium^) - so na primeira vez...
    python -m playwright install chromium
    if errorlevel 1 (
      echo Aviso: nao consegui baixar o Chromium agora. O painel abre, mas o robo pode pedir para tentar de novo.
    )
  ) else (
    echo Navegador do robo ja instalado.
  )
)

rem ---------------------------------------------------------------
rem  5) Banco de dados local em arquivo (sem MongoDB, sem instalar nada)
rem     Os dados ficam salvos em backend\data\local_db.json e sobrevivem ao reinicio.
set "MONGO_URL_LOCAL=memory://local"
set "MONGO_URL=%MONGO_URL_LOCAL%"

rem  6) Painel (React build)
rem ---------------------------------------------------------------
if exist "frontend\build\index.html" goto afterbuild

if not exist "frontend\node_modules\@craco\craco\bin\craco.js" (
  echo Instalando dependencias do painel - so na primeira vez...
  pushd frontend
  call npm install --legacy-peer-deps --include=dev --no-audit --no-fund
  if errorlevel 1 (
    echo.
    echo ERRO ao instalar dependencias do painel. Verifique sua internet e tente novamente.
    pause
    exit /b 1
  )
  popd
)

echo Montando o painel...
pushd frontend
set CI=false
set DISABLE_ESLINT_PLUGIN=true
set GENERATE_SOURCEMAP=false
call node node_modules\@craco\craco\bin\craco.js build
popd
if not exist "frontend\build\index.html" (
  echo.
  echo ERRO ao montar o painel. Tire um print desta janela e envie para o suporte.
  pause
  exit /b 1
)
echo. > "frontend\build\.stamp-local-v1"
:afterbuild

rem Atalho na Area de Trabalho (so na primeira vez)
if not exist "%USERPROFILE%\Desktop\TotyShop.lnk" (
  powershell -NoProfile -ExecutionPolicy Bypass -Command "$s=(New-Object -ComObject WScript.Shell).CreateShortcut([Environment]::GetFolderPath('Desktop')+'\TotyShop.lnk');$s.TargetPath='%~f0';$s.WorkingDirectory='%~dp0';$s.Save()" >nul 2>&1
)

echo.
echo ==================================================
echo  PRONTO! O navegador vai abrir sozinho.
echo  Endereco: http://127.0.0.1:8000
echo.
echo  NAO FECHE ESTA JANELA PRETA.
echo  Se fechar, o painel desliga. Pode minimizar.
echo ==================================================
echo.

set "PYTHONUNBUFFERED=1"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "FRONTEND_BUILD=%ROOT%frontend\build"

start "" /b powershell -NoProfile -ExecutionPolicy Bypass -Command "for($i=0;$i -lt 120;$i++){try{Invoke-WebRequest -UseBasicParsing -TimeoutSec 2 http://127.0.0.1:8000/healthz | Out-Null; break}catch{Start-Sleep 2}}; Start-Process 'http://127.0.0.1:8000/'"

cd /d "%~dp0backend"
set /a TENTATIVAS=0
:run
set /a TENTATIVAS+=1
echo.
echo [%TIME%] Subindo o painel... ^(tentativa %TENTATIVAS%^)
echo Os primeiros segundos podem ficar sem mensagem. Normal.
echo.
python -u -m uvicorn server:app --host 127.0.0.1 --port 8000
set "CODIGO=%ERRORLEVEL%"
echo.
echo [%TIME%] O painel parou ^(codigo %CODIGO%^).
if %TENTATIVAS% GEQ 3 (
  echo Nao consegui manter o painel ligado. Tire um print desta janela.
  pause
  exit /b 1
)
echo Religa em 3 segundos...
timeout /t 3 /nobreak >nul
goto run


rem ===============================================================
rem  Sub-rotinas
rem ===============================================================
:findpython
set "PY="
py -3 --version >nul 2>&1
if not errorlevel 1 (
  set "PY=py -3"
  goto :eof
)
python --version >nul 2>&1
if not errorlevel 1 set "PY=python"
goto :eof

:mongoport
powershell -NoProfile -ExecutionPolicy Bypass -Command "try{$c=New-Object Net.Sockets.TcpClient;$c.Connect('127.0.0.1',27017);$c.Close();exit 0}catch{exit 1}" >nul 2>&1
goto :eof

:wingetinstall
where winget >nul 2>&1
if errorlevel 1 (
  echo.
  echo Nao consegui instalar sozinho neste Windows.
  echo Instale manualmente e rode este arquivo de novo:
  echo   Python: https://www.python.org/downloads/  - marque "Add python.exe to PATH"
  echo   Node.js: https://nodejs.org/
  pause
  exit /b 1
)
winget install -e --id %1 --silent --accept-package-agreements --accept-source-agreements
goto :eof

:needrestart
echo.
echo ==================================================
echo  Instalacao do Python/Node concluida.
echo  FECHE esta janela e de dois cliques
echo  em INICIAR_TOTYSHOP.bat DE NOVO.
echo ==================================================
pause
exit /b 0
