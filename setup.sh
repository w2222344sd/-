#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt
[ -f config.json ] || cp config.example.json config.json
echo "완료. ./run.sh 로 실행하세요. (Chrome/Edge 가 없으면: .venv/bin/python -m playwright install chromium)"
