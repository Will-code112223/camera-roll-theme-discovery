PYTHON ?= .venv/bin/python

.PHONY: dev backend frontend check

# Starts the API and local interface together. Ctrl-C stops both processes.
dev:
	@$(PYTHON) -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000 --reload --reload-dir backend & backend_pid=$$!; \
	cd frontend && ./node_modules/.bin/vite & frontend_pid=$$!; \
	trap 'kill $$backend_pid $$frontend_pid 2>/dev/null' INT TERM EXIT; \
	wait

backend:
	@$(PYTHON) -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000 --reload --reload-dir backend

frontend:
	@cd frontend && ./node_modules/.bin/vite

check:
	@$(PYTHON) -m compileall -q backend/app
	@$(PYTHON) -m unittest discover -s backend/tests
	@cd frontend && ./node_modules/.bin/tsc -b && ./node_modules/.bin/vite build
