#!/usr/bin/env bash
# 운영자 명령 래퍼 (주문 목록 · 렌더 · 발행). 사용법: ./admin.sh list
set -euo pipefail
cd "$(dirname "$0")"
exec .venv/bin/python -m web.admin "$@"
