@echo off
rem Сборка truprep.exe на компьютере с Windows. Нужен Python 3.12 (python.org, галочка "Add to PATH").
cd /d %~dp0\..
python -m venv .venv || goto :err
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
pip install -r requirements.txt pyinstaller || goto :err
pyinstaller --noconfirm packaging\truprep.spec --distpath dist --workpath build || goto :err
echo.
echo Готово: dist\truprep\truprep.exe
pause
exit /b 0
:err
echo ОШИБКА сборки
pause
exit /b 1
