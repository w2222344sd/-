@echo off
chcp 65001 >nul
cd /d %~dp0
echo [1/3] 가상환경 생성...
python -m venv .venv || (echo Python 3.10 이상을 먼저 설치하세요: https://www.python.org/downloads/ & pause & exit /b 1)
echo [2/3] 패키지 설치...
.venv\Scripts\python -m pip install --upgrade pip
.venv\Scripts\python -m pip install -r requirements.txt
if not exist config.json copy config.example.json config.json >nul
echo [3/3] 완료. Edge 또는 Chrome 이 설치되어 있으면 추가 브라우저 다운로드는 필요 없습니다.
echo 이제 run.bat 을 실행하세요.
pause
