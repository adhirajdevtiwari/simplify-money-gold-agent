# Shortcuts. Everything here has a plain-command equivalent in README.md.
.PHONY: up down logs verify test trace reset shell

up:            ## build and start the stack
	docker compose up --build -d

down:          ## stop the stack
	docker compose down

logs:          ## tail the JSON event log
	tail -f logs/app.jsonl

verify:        ## exercise the full flow against localhost:8000
	./scripts/verify.sh

test:          ## run the test suite inside the running container
	docker compose exec -T api python -m pytest -q

trace:         ## print the demo user's journey from the log alone
	python3 tools/trace.py --user $${USER_ID:-demo}

reset:         ## wipe the database and the log (fresh start)
	rm -rf data logs && mkdir -p data logs
