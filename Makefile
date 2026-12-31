# The commercial package; skipped when the folder is not there (the core never needs it).
EE := $(wildcard ee/src)

.PHONY: check check-backend check-ee check-frontend check-website check-agent check-cli check-chart check-headlamp-plugin fmt sync-connect sync-chart sync-cli up down

check: check-backend check-ee check-frontend check-website check-agent check-cli ## Run every check CI runs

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

check-agent: ## The Go agent (skipped without Go; CI always runs it)
	@if command -v go >/dev/null; then \
		cd agent && test -z "$$(gofmt -l .)" && go vet ./... && go test ./...; \
	else echo "Go is not installed: skipping the agent checks (CI runs them)"; fi

check-headlamp-plugin: ## The Headlamp plugin; not part of `check` (skipped until `npm install` ran there)
	@if [ -d integrations/headlamp-plugin/node_modules ]; then \
		cd integrations/headlamp-plugin && npm run tsc && npm run lint && CI=true npm test && npm run build; \
	else echo "integrations/headlamp-plugin has no node_modules: skipping (run npm install there first)"; fi

check-cli: ## The kubeiq command line (skipped without Go; CI always runs it)
	@cmp -s deploy/Caddyfile cli/assets/Caddyfile || { echo "cli/assets/Caddyfile is stale: run make sync-cli"; exit 1; }
	@if command -v go >/dev/null; then \
		cd cli && test -z "$$(gofmt -l .)" && go vet ./... && go test ./...; \
	else echo "Go is not installed: skipping the CLI checks (CI runs them)"; fi

check-chart: ## Lint, render and validate the Helm chart (needs helm; HELM=/path/to/helm to choose one). On a throwaway local cluster: deploy/helm/try.sh --kubeconfig <file> --context <name>
	deploy/helm/check.sh

sync-connect: ## Copy what the backend serves from deploy/: connect.sh, rbac and kube-bench.yaml
	cp deploy/connect.sh backend/src/kubeiq/connect/assets/connect.sh
	cp deploy/rbac/*.yaml backend/src/kubeiq/connect/assets/rbac/
	cp deploy/kube-bench.yaml backend/src/kubeiq/products/security/assets/kube-bench.yaml

sync-chart: ## Copy deploy/Caddyfile and deploy/rbac into the Helm chart, which cannot read outside its folder
	mkdir -p deploy/helm/kubeiq/files/rbac
	cp deploy/Caddyfile deploy/helm/kubeiq/files/Caddyfile
	cp deploy/rbac/*.yaml deploy/helm/kubeiq/files/rbac/

sync-cli: ## Copy deploy/Caddyfile into the CLI, which embeds it for "kubeiq local"
	cp deploy/Caddyfile cli/assets/Caddyfile

fmt: ## Auto-format backend code
	cd backend && uv run ruff format . $(if $(EE),../ee) && uv run ruff check --fix . $(if $(EE),../ee)

up:
	docker compose up --build -d

down:
	docker compose down
