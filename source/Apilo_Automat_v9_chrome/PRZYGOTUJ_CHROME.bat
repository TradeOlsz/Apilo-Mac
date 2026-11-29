@echo off
cd /d "%~dp0"
echo Przygotowanie Apilo Automat...
py --version
if errorlevel 1 (
  echo Nie znaleziono Pythona. Zainstaluj Python 3.11 lub nowszy i zaznacz Add Python to PATH.
  pause
  exit /b 1
)
py -m pip install --upgrade pip
py -m pip install -r requirements.txt
if errorlevel 1 (
  echo Nie udalo sie zainstalowac wymaganych bibliotek.
  pause
  exit /b 1
)
py apilo_automat.py
if errorlevel 1 (
  echo Program zakonczyl sie bledem. Zapisz komunikat i skontaktuj sie z pomoca.
  pause
)
