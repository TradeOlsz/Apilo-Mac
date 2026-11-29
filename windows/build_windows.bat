@echo off
setlocal
cd /d "%~dp0"
echo === PackPilot - budowanie Windows ===
py -3 -m venv .build-venv
if errorlevel 1 goto error
call .build-venv\Scripts\activate.bat
python -m pip install --upgrade pip
python -m pip install -r packaging\build-requirements.txt
if errorlevel 1 goto error
python -m PyInstaller --noconfirm --clean packaging\ApiloAutomat.spec
if errorlevel 1 goto error
if not exist dist\PackPilot\chrome_extension mkdir "dist\PackPilot\chrome_extension"
echo.
echo Aplikacja została zbudowana w katalogu dist\PackPilot.
echo Następny krok: otwórz windows\ApiloAutomat.iss w Inno Setup i wybierz Compile.
pause
exit /b 0
:error
echo BLAD budowania. Sprawdz komunikat powyzej.
pause
exit /b 1
