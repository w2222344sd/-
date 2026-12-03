@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo 최초 1회 설치 중입니다... ^(1~2분^)
  where python >nul 2>&1 && (set PY=python) || (set PY=py -3)
  %PY% -m venv .venv || goto :nopy
  .venv\Scripts\python -m pip install -q -r requirements.txt || goto :fail
)
.venv\Scripts\python main.py %*
pause
exit /b
:nopy
echo Python 3.9 이상을 먼저 설치하세요: https://www.python.org/downloads/ ^(설치 시 "Add python.exe to PATH" 체크^)
pause
exit /b 1
:fail
echo 패키지 설치 실패. 인터넷 연결을 확인하고 다시 실행하세요.
rmdir /s /q .venv
pause
exit /b 1
