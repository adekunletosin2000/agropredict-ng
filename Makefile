.PHONY: install test fetch train api web

install:
	python -m pip install -e ".[dev]"

test:
	pytest

fetch:
	python -m agropredict.data.fetch_faostat

train:
	python -m agropredict.ml.train

api:
	uvicorn agropredict.api.main:app --reload

web:
	cd web && npm run dev
