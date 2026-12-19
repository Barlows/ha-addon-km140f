.PHONY: install test lint format-check typecheck format clean docker-build

RUFF_VERSION ?= 0.16.9
MYPY_VERSION ?= 1.19.1

install:
	pip install -r km140f/requirements.txt
	pip install pytest pytest-cov ruff==$(RUFF_VERSION) mypy==$(MYPY_VERSION)

test:
	python -m pytest tests/ -v

lint: format-check
	ruff check .

format-check:
	ruff format --check .

format:
	ruff format .

typecheck:
	mypy --config-file mypy.ini .

clean:
	rm -rf __pycache__ .pytest_cache .mypy_cache .ruff_cache *.egg-info .coverage htmlcov coverage.xml
	find . -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true

docker-build:
	docker build -f km140f/Dockerfile -t ha-addon-km140f km140f/

all: lint typecheck test
