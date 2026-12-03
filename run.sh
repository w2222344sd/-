#!/usr/bin/env bash
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  echo "최초 1회 설치 중..."
  python3 -m venv .venv && .venv/bin/pip install -q -r requirements.txt || { rm -rf .venv; exit 1; }
fi
exec .venv/bin/python main.py "$@"
