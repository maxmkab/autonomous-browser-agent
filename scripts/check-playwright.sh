#!/usr/bin/env bash
# Гард против рассогласования Playwright: тег базового образа обязан совпадать
# с пином пакета в requirements.txt. Иначе Chromium ищется по чужому пути и
# деплой падает с «Executable doesn't exist at /ms-playwright/...».
set -euo pipefail

img=$(grep -oE 'playwright/python:v[0-9]+\.[0-9]+\.[0-9]+' Dockerfile | head -1 | sed 's/.*://; s/^v//')
pin=$(grep -oE '^playwright==[0-9]+\.[0-9]+\.[0-9]+' requirements.txt | head -1 | sed 's/.*==//')

if [ -z "$img" ]; then
  echo "не нашёл тег образа playwright/python в Dockerfile"
  exit 1
fi
if [ -z "$pin" ]; then
  echo "не нашёл жёсткий пин playwright== в requirements.txt"
  exit 1
fi
if [ "$img" != "$pin" ]; then
  echo "рассинхрон: образ v$img, пин $pin — приведите к одной версии"
  exit 1
fi

echo "playwright согласован: образ v$img == пин $pin"
