@echo off
chcp 65001 >nul
cd /d "%~dp0"
if exist .venv\Scripts\python.exe goto :run

set "PY="
python --version >nul 2>&1 && set "PY=python"
if not defined PY py -3 --version >nul 2>&1 && set "PY=py -3"
if not defined PY goto :nopy

echo 최초 1회 설치 중입니다... (1~2분 걸립니다)
%PY% -m venv .venv || goto :fail
.venv\Scripts\python.exe -m pip install -q -r requirements.txt || goto :fail

:run
.venv\Scripts\python.exe main.py %*
pause
exit /b

:nopy
echo.
echo [오류] Python 을 찾지 못했습니다.
echo  1) https://www.python.org/downloads/ 에서 Python 을 받아 설치
echo  2) 설치 첫 화면 아래의 "Add python.exe to PATH" 에 체크한 뒤 Install Now
echo  3) 이 창을 닫고 run.bat 을 다시 실행
echo.
pause
exit /b 1

:fail
echo.
echo [오류] 설치에 실패했습니다. 인터넷 연결을 확인한 뒤 run.bat 을 다시 실행하세요.
rmdir /s /q .venv 2>nul
pause
exit /b 1
