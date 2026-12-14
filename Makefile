.PHONY: test lint-hygiene submit-check submit-check-strict page

test:
	python3 -m unittest -v

lint-hygiene:
	python3 scripts/lint-hygiene.py

submit-check:
	python3 scripts/submit-check.py --local

submit-check-strict:
	python3 scripts/submit-check.py

page:
	python3 scripts/build-page.py
