@echo off
setlocal enabledelayedexpansion
title TotyShop - Painel Local
cd /d "%~dp0"
set "ROOT=%~dp0"
set "FRONTEND_BUILD_VER=v3"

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
  if errorlevel 1 exit /b 1
  set "PATH=%LOCALAPPDATA%\Programs\Python\Python311;%LOCALAPPDATA%\Programs\Python\Python311\Scripts;%LOCALAPPDATA%\Python\Launcher;%ProgramFiles%\Python311;%PATH%"
  call :findpython
)
if not defined PY goto needrestart

rem ---------------------------------------------------------------
rem  2) Configuracao inicial (backend\.env)
rem ---------------------------------------------------------------
if not exist "%ROOT%backend\.env" (
  echo Criando configuracao inicial backend\.env ...
  > "%ROOT%backend\.env" echo # Criado automaticamente pelo INICIAR_TOTYSHOP.bat
  >> "%ROOT%backend\.env" echo # Client ID/Secret do Bling e chave de IA: preencha pelo painel em Configuracoes.
  >> "%ROOT%backend\.env" echo APP_BASE_URL=http://127.0.0.1:8000
  >> "%ROOT%backend\.env" echo MONGO_URL=memory://local
  >> "%ROOT%backend\.env" echo DB_NAME=totyshop
  >> "%ROOT%backend\.env" echo PLAYWRIGHT_BROWSERS_PATH=./tools/ms-playwright
  >> "%ROOT%backend\.env" echo APP_SECRET=totyshop-!RANDOM!-!RANDOM!-!RANDOM!-!RANDOM!
  >> "%ROOT%backend\.env" echo APP_PASSWORD=
  >> "%ROOT%backend\.env" echo TZ_LOCAL=America/Sao_Paulo
  >> "%ROOT%backend\.env" echo BLING_AUTHORIZE_URL=https://www.bling.com.br/Api/v3/oauth/authorize
  >> "%ROOT%backend\.env" echo BLING_TOKEN_URL=https://www.bling.com.br/Api/v3/oauth/token
  >> "%ROOT%backend\.env" echo BLING_API_BASE_URL=https://api.bling.com.br/Api/v3
)

rem ---------------------------------------------------------------
rem  3) Ambiente Python + dependencias (atualiza quando requirements muda)
rem ---------------------------------------------------------------
set "VENV_DIR=%ROOT%backend\.venv"
set "VENV_PY=%VENV_DIR%\Scripts\python.exe"

if exist "%VENV_PY%" (
  "%VENV_PY%" -c "import sys" >nul 2>&1
  if errorlevel 1 (
    echo Ambiente Python antigo/invalido encontrado. Recriando...
    rmdir /s /q "%VENV_DIR%" >nul 2>&1
  )
)
if not exist "%VENV_PY%" (
  echo Criando ambiente Python...
  %PY% -m venv "%VENV_DIR%"
  if errorlevel 1 (
    echo ERRO ao criar o ambiente Python. Instale o Python 3.11 e rode de novo.
    pause
    exit /b 1
  )
)

call :gethash "backend\requirements.txt"
set "REQ_HASH=%HASH%"
if not defined REQ_HASH set "REQ_HASH=unknown"
set "REQ_OK="
if exist "%VENV_DIR%\.req-hash" (
  set /p OLD_HASH=<"%VENV_DIR%\.req-hash"
  if /i "!OLD_HASH!"=="!REQ_HASH!" set "REQ_OK=1"
)
if defined REQ_OK (
  "%VENV_PY%" -c "import fastapi, uvicorn, openpyxl, httpx, motor, mongomock_motor, playwright, itsdangerous, cryptography, dotenv, multipart" >nul 2>&1
  if errorlevel 1 set "REQ_OK="
)
if not defined REQ_OK (
  echo Instalando/atualizando dependencias Python...
  "%VENV_PY%" -m pip install -q --upgrade pip
  "%VENV_PY%" -m pip install -q -r "%ROOT%backend\requirements.txt"
  if errorlevel 1 (
    echo.
    echo ERRO ao instalar as dependencias Python. Verifique a internet e rode de novo.
    pause
    exit /b 1
  )
  > "%VENV_DIR%\.req-hash" echo !REQ_HASH!
)
if exist "%VENV_DIR%\.req-ok-local-v1" del /q "%VENV_DIR%\.req-ok-local-v1" >nul 2>&1

rem ---------------------------------------------------------------
rem  4) Navegador do robo: Edge/Chrome do Windows ou Chromium local
rem ---------------------------------------------------------------
set "PLAYWRIGHT_BROWSERS_PATH=%ROOT%tools\ms-playwright"
if not exist "%PLAYWRIGHT_BROWSERS_PATH%" mkdir "%PLAYWRIGHT_BROWSERS_PATH%"
set "SYS_BROWSER="
if exist "%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe" set "SYS_BROWSER=1"
if exist "%ProgramFiles%\Microsoft\Edge\Application\msedge.exe" set "SYS_BROWSER=1"
if exist "%LOCALAPPDATA%\Microsoft\Edge\Application\msedge.exe" set "SYS_BROWSER=1"
if exist "%ProgramFiles%\Google\Chrome\Application\chrome.exe" set "SYS_BROWSER=1"
if exist "%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe" set "SYS_BROWSER=1"
if exist "%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe" set "SYS_BROWSER=1"
if defined SYS_BROWSER (
  echo Navegador do Windows ^(Edge/Chrome^) detectado: robo pronto para usar.
) else (
  dir /b "%PLAYWRIGHT_BROWSERS_PATH%\chromium*" >nul 2>&1
  if errorlevel 1 (
    echo Baixando o navegador do robo ^(Chromium^) - so na primeira vez...
    "%VENV_PY%" -m playwright install chromium
    if errorlevel 1 (
      echo Aviso: nao consegui baixar o Chromium agora. O painel abre, mas o robo pode pedir para tentar de novo.
    )
  ) else (
    echo Navegador do robo ja instalado.
  )
)

rem ---------------------------------------------------------------
rem  5) Banco de dados local em arquivo (sem MongoDB, sem instalar nada)
rem     Os dados ficam em backend\data\local_db.json e sobrevivem ao reinicio.
rem     (Nada em data\ ou backend\data\ e apagado por este script.)
set "MONGO_URL=memory://local"

rem Garante a tabela de precos embutida (99.901 linhas) na pasta data.
if not exist "%ROOT%data" mkdir "%ROOT%data"
if not exist "%ROOT%data\pricing_table.json" (
  if exist "%ROOT%backend\data\pricing_table.json" copy /y "%ROOT%backend\data\pricing_table.json" "%ROOT%data\pricing_table.json" >nul
)

rem ---------------------------------------------------------------
rem  6) Painel (React build) - usa o build pronto do ZIP; so remonta se
rem     o build estiver ausente ou de uma versao antiga.
rem ---------------------------------------------------------------
set "NEED_BUILD="
set "BUILD_STAMP_OK="
if not exist "%ROOT%frontend\build\index.html" set "NEED_BUILD=1"
if exist "%ROOT%frontend\build\index.html" if exist "%ROOT%frontend\build\BUILD_VERSION.txt" (
  set /p BUILD_VER=<"%ROOT%frontend\build\BUILD_VERSION.txt"
  if /i "!BUILD_VER!"=="%FRONTEND_BUILD_VER%" set "BUILD_STAMP_OK=1"
)
if exist "%ROOT%frontend\build\index.html" if not defined BUILD_STAMP_OK set "NEED_BUILD=1"

if defined NEED_BUILD (
  where node >nul 2>&1
  if errorlevel 1 (
    echo Node.js nao encontrado. Tentando instalar automaticamente...
    call :wingetinstall OpenJS.NodeJS.LTS
    set "PATH=%ProgramFiles%\nodejs;%PATH%"
  )
  where node >nul 2>&1
  if errorlevel 1 (
    if exist "%ROOT%frontend\build\index.html" (
      echo Aviso: Node.js nao encontrado. Usando o painel ja montado nesta pasta.
      set "NEED_BUILD="
    ) else (
      goto needrestart
    )
  )
)

if defined NEED_BUILD (
  echo Montando o painel ^(pode levar 1-2 minutos^)...
  pushd "%ROOT%frontend"
  if not exist "node_modules\@craco\craco\dist\bin\craco.js" (
    echo Instalando dependencias do painel...
    call npm install --legacy-peer-deps --include=dev --no-audit --no-fund
  )
  if exist "build" rmdir /s /q "build"
  set "CI=false"
  set "DISABLE_ESLINT_PLUGIN=true"
  set "GENERATE_SOURCEMAP=false"
  set "BUILT="
  call npm run build
  if not errorlevel 1 set "BUILT=1"
  if not defined BUILT (
    echo Reinstalando dependencias do painel ^(node_modules parcial^) e tentando de novo...
    call npm install --legacy-peer-deps --include=dev --no-audit --no-fund
    if not errorlevel 1 (
      if exist "build" rmdir /s /q "build"
      call npm run build
      if not errorlevel 1 set "BUILT=1"
    )
  )
  popd
  if not defined BUILT (
    echo.
    echo ERRO ao montar o painel. Tire um print desta janela e envie para o suporte.
    pause
    exit /b 1
  )
  if not exist "%ROOT%frontend\build\index.html" (
    echo.
    echo ERRO ao montar o painel. Tire um print desta janela e envie para o suporte.
    pause
    exit /b 1
  )
  > "%ROOT%frontend\build\BUILD_VERSION.txt" echo %FRONTEND_BUILD_VER%
  > "%ROOT%frontend\build\.stamp-local-%FRONTEND_BUILD_VER%" echo ok
)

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

cd /d "%ROOT%backend"
set /a TENTATIVAS=0
:run
set /a TENTATIVAS+=1
echo.
echo [%TIME%] Subindo o painel... ^(tentativa %TENTATIVAS%^)
echo Os primeiros segundos podem ficar sem mensagem. Normal.
echo.
"%VENV_PY%" -u -m uvicorn server:app --host 127.0.0.1 --port 8000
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

:gethash
set "HASH="
for /f "usebackq delims=" %%H in (`powershell -NoProfile -ExecutionPolicy Bypass -Command "try{(Get-FileHash -Algorithm SHA256 -LiteralPath '%~1').Hash}catch{''}"`) do set "HASH=%%H"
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
if errorlevel 1 exit /b 1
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
