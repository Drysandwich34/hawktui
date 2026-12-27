PYTHON ?= python3

.PHONY: build install test clean

build:
	$(PYTHON) scripts/build_zipapp.py

install:
	./install.sh

test:
	PYTHONPATH=src $(PYTHON) -m unittest discover -s tests -v

clean:
	rm -rf dist build *.egg-info src/*.egg-info
	find . -type d -name __pycache__ -exec rm -rf {} +
