# Outstanding issues: to-do list

Every open issue found outside the bug-hunt and DRY trackers. Each one is verified, fixed at the root, then deleted from
this file in the commit that lands it.

Progress: 4 to do, each waiting on a maintainer decision. Checked against the code on 2026-12-28.

## Waiting on you

- [ ] 22. Nothing shuffles test order: pytest-randomly is not installed, so the order-independence rule has no enforcer.
  Two shuffled module orders over ten registry-heavy modules (2106 passed each) found no dependence;
  a later sweep counted 52 order-dependent tests, so a shuffled run fails at first
  - Research: decide. A: install it, shuffling everywhere (it reseeds Faker and `random`, so `seed_data` changes per
    seed; M). B (recommended): install it off by default (`-p no:randomly` in `pytest.ini`) with a scheduled shuffle
    job that prints the seed (S). C: keep as-is. Then name the enforcer in START.md's order-independence bullet
- [ ] 23. `postgres.yml` runs only on dispatch and weekly, on Python 3.14 and the latest Django; there is no Postgres row
  for the Django 5.2 floor, psycopg2, or more than one alias
  - Research: add matrix rows: a 3.10 / `Django==5.2.20` floor row (pins as in `django.yml`), a psycopg2 row (uninstall
    psycopg, install `psycopg2-binary`), and a sharded row (`settings.py` must define `shard_b` on Postgres when both
    env vars are set; "mutually exclusive" is not enforced today). About 3.4 times the runner minutes. Decide the rows
    and shards. Size M
- [ ] 31. Nothing signals a red `django.yml` run on main: runs failed unnoticed from 2026-10-19 until `3432a4f5` and
  again from `9bb9a42f` until `47edeac0`, and 64 of the 98 runs on main listed on 2026-12-28 since the start of
  December failed (the latest ones passed)
  - Cause: a commit runs only its targeted tests with `--no-cov`, so a stale test in another tree or a branch its change
    left unreached surfaces only in CI. Decide the enforcer: workers check `gh run list` for the run on their push; the
    targeted run adds `--cov=<touched modules> --cov-report=term-missing`; or a pre-commit hook runs a touched module's
    coverage over its own test files. Then name it in START.md's gates. Size S
- [ ] 30. `AGENTS.md` states ruff over the whole tree (`ruff check --fix .`, `ruff format .`); `docs/builder/worker-2.md`
  step 5 and `docs/builder/ARTIFACT.md` scope it to the files the pass touched, never `.`
  - Agents now edit only in private copies, so a repo-wide run no longer reaches another session's files. The Builder's
    parallel workers share one copy, and those two documents already say what to do there. Recommended: close with no
    change, or add "in a copy other workers share, the touched files only" to the `AGENTS.md` line

<!-- LINK DEFINITIONS -->

<!-- Root -->

<!-- docs/ -->

<!-- docs/SPECS/ -->

<!-- docs/builder/ -->

<!-- django_strawberry_framework/ -->

<!-- tests/ -->

<!-- examples/ -->

<!-- scripts/ -->

<!-- .venv/ -->

<!-- External -->
