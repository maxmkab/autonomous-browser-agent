.PHONY: install check run-headful run-headless verify deploy logs clean

URL ?= https://example.com
TASK ?= Найди раздел с ценами и извлеки тарифы через extract
PY ?= .venv/bin/python

install:
	python3 -m venv .venv
	$(PY) -m pip install -q --upgrade pip
	$(PY) -m pip install -q -r requirements.txt
	.venv/bin/playwright install chromium
	test -f .env || cp .env.example .env

check:
	HEADLESS=true $(PY) main.py snapshot --url "$(URL)"

run-headful:
	HEADLESS=false $(PY) main.py run --task "$(TASK)" --url "$(URL)" --json state/report_headful.json

run-headless:
	HEADLESS=true $(PY) main.py run --task "$(TASK)" --url "$(URL)" --json state/report_headless.json

verify:
	./scripts/bootstrap.sh "$(URL)" "$(TASK)"

deploy:
	./scripts/deploy-vps.sh

logs:
	docker logs -f --tail 50 browser-agent

clean:
	rm -rf state/report_*.json state/last_snapshot.txt
