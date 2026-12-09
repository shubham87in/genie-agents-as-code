.PHONY: install test build dbt plan deploy benchmark

install:
	pip install -e ".[dev,databricks]"

test:
	pytest -q

build:
	genie build

dbt:
	pip install -e ".[dbt]"
	cd dbt_project && dbt seed --profiles-dir . && dbt build --profiles-dir .

plan:
	genie plan

deploy:
	genie deploy

benchmark:
	genie benchmark --min-accuracy 0.8
