SHELL=bash

.PHONY: help
help: ## Show this help
	@egrep -h '\s##\s' $(MAKEFILE_LIST) | sort | awk 'BEGIN {FS = ":.*?## "}; {printf "\033[36m%-20s\033[0m %s\n", $$1, $$2}'


USERS  = kubectl exec deploy/users-deployment --
CANVAS = kubectl exec deploy/canvas-deployment --
READY  = users-deployment canvas-deployment canvas-worker
# load/ and contract/ live outside users' build context, so they are copied
# into its pod on demand rather than synced. COPYFILE_DISABLE stops macOS tar
# adding ._ AppleDouble files, which ruff then tries to parse.
SHIP   = COPYFILE_DISABLE=1 tar c --no-xattrs load contract | kubectl exec -i deploy/users-deployment -- tar x -C /app
# testkit, the shared integration harness, sits outside both build contexts too;
# lint ships it so mypy can follow the tests' imports into it.
KIT    = for pod in users canvas; do COPYFILE_DISABLE=1 tar c --no-xattrs testkit | kubectl exec -i deploy/$$pod-deployment -- tar x -C /app; done
# Every top-level dir with an app/: the same test testkit/tests/ uses for a service.
SERVICES = $(patsubst %/app/,%,$(wildcard */app/))
# One suite on the host against its own containers: Docker, not the cluster.
SUITE  = uv run --no-project --python 3.13 --with-requirements requirements-dev.txt --with-editable ../testkit \
		python -m pytest -n 8 -p no:randomly tests --cov app --cov-report=term-missing:skip-covered --cov-fail-under 90


.PHONY: lint
lint:  ## Linter code
	@echo "🚨 Linting code..."
	@$(SHIP)
	@$(KIT)
	@$(USERS) sh -c 'ruff check app tests load contract && ruff format --check app tests load contract && MYPYPATH=testkit mypy app tests'
	@$(CANVAS) sh -c 'ruff check app tests testkit && ruff format --check app tests testkit && MYPYPATH=testkit mypy app tests'


.PHONY: format
format:  ## Format code (in the pod, then copied back)
	@echo "🎨 Formatting code..."
	@$(SHIP)
	@$(USERS) sh -c 'ruff check --fix app tests load contract && ruff format app tests load contract'
	@$(USERS) tar c app tests | tar x -C users
	@$(USERS) tar c load contract | tar x
	@$(CANVAS) sh -c 'ruff check --fix app tests && ruff format app tests'
	@$(CANVAS) tar c app tests | tar x -C canvas


.PHONY: tests
tests:  ## Run tests
	@echo "🍜 Running tests..."
	@node --test canvas-model.test.js


.PHONY: integration
integration:  ## Run each service's suite on the host (`svc=canvas` for one): needs Docker, not the cluster
	@echo "🧪 Running each service against its own containers..."
	@# Once, up front: otherwise all 8 workers pull the same images at once on a
	@# fresh CI runner. Only missing images are pulled; a pull of a present one
	@# still asks the registry, which costs a laptop seconds per run.
	@for image in postgres:12 redis:alpine; do \
		docker image inspect $$image >/dev/null 2>&1 || docker pull -q $$image >/dev/null; \
	done
	@# testkit's own tests first: the rules every service is held to, and warm
	@# reuse. Seconds, and a broken rule says so before any suite starts.
	@cd testkit && uv run --no-project --python 3.13 --with pytest \
		--with testcontainers==4.15.0 --with redis==5.3.1 --with pytest-xdist==3.8.0 --with-editable . \
		python -m pytest -q -n 5 tests
	@# `svc=canvas` runs one suite: an agent working on one service waits for no other.
	@for s in $(or $(svc),$(SERVICES)); do (cd $$s && $(SUITE)) || exit 1; done


.PHONY: quick
quick:  ## The inner loop: one service's tests on warm containers, no coverage gate - `svc` needed, `t` a file or node id
	@$(if $(svc),,$(error svc= is required, e.g. make quick svc=canvas t=tests/test_health.py))
	@# Same containers as last run, emptied first; `make stores-down` removes them.
	@cd $(svc) && TESTKIT_WARM=1 uv run --no-project --python 3.13 --with-requirements requirements-dev.txt \
		--with-editable ../testkit python -m pytest -q -p no:randomly $(or $(t),tests)


.PHONY: stores-down
stores-down:  ## Remove the containers `make quick` keeps warm
	@docker ps -aq --filter label=testkit.warm | xargs docker rm -f -v >/dev/null 2>&1 || true


.PHONY: e2e
e2e:  ## Run the browser journeys for canvas.html against the running stack
	@npx playwright test


.PHONY: contract
contract:  ## Run the cross-service contract tests against the running stack
	@echo "🤝 Checking the two services still agree..."
	@$(SHIP)
	@# Without users' addopts: those load the per-worker container harness, and
	@# this suite talks to the live services instead -- a pod has no Docker.
	@$(USERS) pytest -o addopts= -v contract


.PHONY: migrations
migrations:  ## Generate a migration - `msg` needed, `svc` defaults to users
	@kubectl exec deploy/$(or $(svc),users)-deployment -- alembic revision --autogenerate -m "$(msg)"
	@kubectl exec deploy/$(or $(svc),users)-deployment -- tar c migrations/versions | tar x -C $(or $(svc),users)


.PHONY: cluster
cluster:  ## Create the local minikube cluster, once
	@# docker, not minikube's containerd default: Tilt builds straight into a
	@# docker node and has to push to a registry otherwise.
	@minikube start --container-runtime=docker --cpus=$(or $(cpus),4) --memory=$(or $(memory),6g)
	@minikube addons enable ingress


.PHONY: up
up:  ## Start the stack on the current k8s context and wait for it; UI on :10350
	@tilt up > .tilt.log 2>&1 &
	@until tilt get session >/dev/null 2>&1; do sleep 1; done
	@# The session is up before the Tiltfile has registered anything, and
	@# `tilt wait` fails at once on a resource that does not exist yet.
	@until tilt get uiresource $(READY) >/dev/null 2>&1; do sleep 1; done
	@tilt wait --for=condition=Ready uiresource $(READY) --timeout=600s


.PHONY: down
down:  ## Stop the stack and delete what it deployed
	@tilt down
	@pkill -f "tilt up" || true


.PHONY: logs
logs:  ## Tail the users logs
	@kubectl logs -f deploy/users-deployment


.PHONY: shell
shell:  ## Shell into the users pod
	@kubectl exec -it deploy/users-deployment -- bash


.PHONY: load
load:  ## Load-test users from inside the cluster, web UI on http://localhost:8089
	@tilt trigger locust
	@tilt wait --for=condition=Ready uiresource locust --timeout=120s


.PHONY: load-headless
load-headless:  ## Load-test and print a summary - `u`, `r`, `t`, `class` override
	@tilt trigger locust
	@tilt wait --for=condition=Ready uiresource locust --timeout=120s
	@kubectl exec deploy/locust -- locust -f /mnt/locust/locustfile.py \
		--host http://users-service --headless \
		-u $(or $(u),50) -r $(or $(r),10) -t $(or $(t),30s) $(or $(class),ReadUser)
