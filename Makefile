PYTHON ?= python
REPORTS ?= 500000
TRAIN_SAMPLE ?= 20000

.PHONY: ingest build-signals train evaluate demo
ingest:
	$(PYTHON) -m ingestion.load_openfda --reports $(REPORTS) --labels all
	$(PYTHON) -m ingestion.load_medications

build-signals:
	$(PYTHON) -m analytics.signal_mining

train:
	$(PYTHON) -m ml.train_risk_model --sample $(TRAIN_SAMPLE)

evaluate:
	$(PYTHON) -m json.tool ml/metrics.json

demo:
	$(PYTHON) tools/run_demo.py
