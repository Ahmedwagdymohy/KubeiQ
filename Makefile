# The commercial package; skipped when the folder is not there (the core never needs it).
EE := $(wildcard ee/src)

.PHONY: check check-backend check-ee check-frontend check-website check-chart fmt sync-connect sync-chart up down

check: check-backend check-ee check-frontend check-website ## Run every check CI runs

check-backend:
	cd backend && uv run ruff format --check . && uv run ruff check . && uv run mypy src && uv run pytest -q

check-ee: ## Commercial code in ee/, with the backend's environment
ifneq ($(EE),)
	cd backend && uv run ruff format --check ../ee && uv run ruff check ../ee \
		&& uv run mypy --config-file ../ee/pyproject.toml ../ee/src ../ee/tools \
		&& uv run pytest -q -c ../ee/pyproject.toml ../ee/tests
endif

check-frontend:
	cd frontend && pnpm lint && pnpm build

check-website:
	cd website && pnpm lint && pnpm build

check-chart: ## Lint, render and validate the Helm chart (needs helm; HELM=/path/to/helm to choose one)
	deploy/helm/check.sh

sync-connect: ## Copy deploy/connect.sh and deploy/rbac into the backend, which serves them
	cp deploy/connect.sh backend/src/kubeiq/connect/assets/connect.sh
	cp deploy/rbac/*.yaml backend/src/kubeiq/connect/assets/rbac/

sync-chart: ## Copy deploy/Caddyfile and deploy/rbac into the Helm chart, which cannot read outside its folder
	mkdir -p deploy/helm/kubeiq/files/rbac
	cp deploy/Caddyfile deploy/helm/kubeiq/files/Caddyfile
	cp deploy/rbac/*.yaml deploy/helm/kubeiq/files/rbac/

fmt: ## Auto-format backend code
	cd backend && uv run ruff format . $(if $(EE),../ee) && uv run ruff check --fix . $(if $(EE),../ee)

up:
	docker compose up --build -d

down:
	docker compose down
