.PHONY: help wizard render render-games render-xhttp qr-ios qr-android example-check check-local check-local-strict test audit hooks clean

PYTHON ?= python3
CHECK_ARGS ?=

help:
	@echo "EdgeGuard-Proxy common targets:"
	@echo "  make wizard        Launch interactive .env setup wizard (with safe Brutal recommendations)"
	@echo "  make render        Render dist/ from local .env (saves auto-generated secrets)"
	@echo "  make render-games  Render dist/ with optional Windows CN game/ACE/UU Remote direct rules"
	@echo "  make render-xhttp  Render dist/ using optional Xray XHTTP fallback transport"
	@echo "  make qr-ios        Serve rendered iOS Clash Mi profile once over LAN via QR code"
	@echo "  make qr-android    Serve rendered Android FlClash profile once over LAN via QR code"
	@echo "  make test          Run full unit & architectural security-invariant test suite"
	@echo "  make audit         Run strict privacy & git-history sanitization audit"
	@echo "  make example-check Render RFC example configs (WS & XHTTP) into .tmp-check* for validation"
	@echo "  make check-local   运行本地验收，列出通过项和缺工具跳过项"
	@echo "  make check-local-strict 运行本地验收，缺工具或离线数据时返回非零"
	@echo "  make hooks         Install local git pre-commit privacy sanitization hook"
	@echo "  make clean         Remove temporary validation outputs (preserves .env)"

wizard:
	$(PYTHON) scripts/init-wizard.py

render:
	$(PYTHON) scripts/render-configs.py --save-secrets

render-games:
	$(PYTHON) scripts/render-configs.py --save-secrets --with-cn-games

render-xhttp:
	$(PYTHON) scripts/render-configs.py --save-secrets --fallback-transport xhttp

qr-ios:
	$(PYTHON) scripts/lan-qr-share.py --profile ios

qr-android:
	$(PYTHON) scripts/lan-qr-share.py --profile android

example-check:
	$(PYTHON) scripts/render-configs.py --example-check --with-cn-games --output-dir .tmp-check-ws
	$(PYTHON) scripts/render-configs.py --example-check --fallback-transport xhttp --output-dir .tmp-check-xhttp

check-local:
	$(PYTHON) -X utf8 scripts/check-local.py $(CHECK_ARGS)

check-local-strict:
	$(PYTHON) -X utf8 scripts/check-local.py --require-tools $(CHECK_ARGS)

test:
	$(PYTHON) -m unittest discover -s tests -v

audit:
	$(PYTHON) scripts/audit-sanitization.py --check-git-history

hooks:
	bash scripts/install-git-hooks.sh

clean:
	rm -rf .tmp-check .tmp-check-ws .tmp-check-xhttp .tmp-ci-std .tmp-ci-games .tmp-ci-xhttp .tmp-ci-xhttp-pu .tmp-ci-xhttp-auto
