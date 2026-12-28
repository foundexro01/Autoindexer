@echo off
setlocal
cd /d "%~dp0"

echo === AutoIndexer EXE build ===
python -m pip install --quiet requests google-auth google-auth-oauthlib pyinstaller pillow

if exist "assets\app.ico" (
    set "ICON=--icon assets\app.ico"
) else (
    set "ICON="
)

if exist "assets\oauth_client.json" (
    echo OAuth client found - one-click Google sign-in will be embedded.
) else (
    echo NOTE: assets\oauth_client.json not found.
    echo       Users will need to select their own OAuth client JSON.
)

rem Python 3.15 abi3t extensions (cryptography) need this compatibility DLL bundled
set "ABI3T_DLL="
for /f "delims=" %%D in ('python -c "import sys,os; p=os.path.join(sys.prefix,'abi3t-compat','python3t.dll'); print(p if os.path.isfile(p) else '')"') do set "ABI3T_DLL=%%D"

if defined ABI3T_DLL (
    python -m PyInstaller ^
      --noconfirm ^
      --clean ^
      --onefile ^
      --noconsole ^
      --name AutoIndexer ^
      %ICON% ^
      --add-binary "%ABI3T_DLL%;." ^
      --add-data "assets;assets" ^
      --collect-data certifi ^
      main.py
) else (
    python -m PyInstaller ^
      --noconfirm ^
      --clean ^
      --onefile ^
      --noconsole ^
      --name AutoIndexer ^
      %ICON% ^
      --add-data "assets;assets" ^
      --collect-data certifi ^
      main.py
)

if errorlevel 1 (
    echo BUILD FAILED
    exit /b 1
)

echo.
echo Built: %~dp0dist\AutoIndexer.exe

rem Build the Windows installer if Inno Setup is available
set "ISCC="
if exist "%USERPROFILE%\AppData\Local\Programs\Inno Setup 6\ISCC.exe" set "ISCC=%USERPROFILE%\AppData\Local\Programs\Inno Setup 6\ISCC.exe"
if not defined ISCC if exist "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" set "ISCC=C:\Program Files (x86)\Inno Setup 6\ISCC.exe"
if not defined ISCC if exist "C:\Program Files\Inno Setup 6\ISCC.exe" set "ISCC=C:\Program Files\Inno Setup 6\ISCC.exe"

if defined ISCC (
    echo Building installer...
    "%ISCC%" installer.iss
    if errorlevel 1 (
        echo INSTALLER BUILD FAILED
        exit /b 1
    )
    echo Installer: "%~dp0dist\AutoIndexer_Setup.exe"
) else (
    echo Inno Setup not found - skipping installer, standalone EXE is ready.
    echo Install it with: winget install JRSoftware.InnoSetup
)

endlocal
