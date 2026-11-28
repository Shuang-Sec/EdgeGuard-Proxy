.PHONY: help render render-games example-check test audit hooks clean

PYTHON ?= python3

help:
	@echo "EdgeGuard-Proxy common targets:"
	@echo "  make render        Render dist/ from local .env (saves auto-generated secrets)"
	@echo "  make render-games  Render dist/ with optional CN game/ACE/UU Remote direct rules"
	@echo "  make test          Run full unit & architectural security-invariant test suite"
	@echo "  make audit         Run strict privacy & git-history sanitization audit"
	@echo "  make example-check Render RFC example configs into .tmp-check for dry validation"
	@echo "  make hooks         Install local git pre-commit privacy sanitization hook"
	@echo "  make clean         Remove temporary validation outputs (preserves .env)"

render:
	$(PYTHON) scripts/render-configs.py --save-secrets

render-games:
	$(PYTHON) scripts/render-configs.py --save-secrets --with-cn-games

example-check:
	$(PYTHON) scripts/render-configs.py --example-check --with-cn-games --output-dir .tmp-check

test:
	$(PYTHON) -m unittest discover -s tests -v

audit:
	$(PYTHON) scripts/audit-sanitization.py --check-git-history

hooks:
	bash scripts/install-git-hooks.sh

clean:
	rm -rf .tmp-check .tmp-ci-std .tmp-ci-games
