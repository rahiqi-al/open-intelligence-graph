# Open Intelligence Graph - shortcuts. `make help` lists them.
.RECIPEPREFIX = >
.PHONY: help install up up-all down ps test ui ask pipeline eval-retrieval eval-answers clean

Q ?= How does Self-RAG decide when to retrieve?

help:            ## list the commands
> @grep -E '^[a-z-]+:.*## ' Makefile | sed 's/:.*## /\t/'

install:         ## venv packages (CPU torch first, then all requirements files)
> pip install torch --index-url https://download.pytorch.org/whl/cpu
> pip install -r requirements.txt -r requirements-ml.txt -r requirements-llm.txt -r requirements-app.txt -r requirements-eval.txt -r requirements-dev.txt

up:              ## core stores: postgres, minio, qdrant, neo4j
> docker compose up -d

up-all:          ## everything: stores, ollama, langfuse, airflow, streamlit app
> docker compose --profile full up -d --build

down:            ## stop all services (data is kept in volumes)
> docker compose --profile full down

ps:              ## service status
> docker compose --profile full ps

test:            ## unit tests + regression checks on the last evaluation
> pytest -q

ui:              ## Streamlit app on http://localhost:8501 (local, not Docker)
> streamlit run app/streamlit_app.py

ask:             ## one question from the terminal: make ask Q="..."
> python scripts/ask.py "$(Q)"

pipeline:        ## trigger the Airflow offline pipeline
> docker compose exec airflow-scheduler airflow dags trigger offline_pipeline

eval-retrieval:  ## Recall@K, MRR, nDCG for 5 retrieval systems
> python scripts/eval_retrieval.py

eval-answers:    ## RAGAS faithfulness / relevancy (slow on CPU; run in background)
> python scripts/eval_answers.py --judge qwen2.5:7b

clean:           ## remove Python caches
> find . -name "__pycache__" -type d -prune -exec rm -rf {} + ; rm -rf .pytest_cache