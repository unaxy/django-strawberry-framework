# Outstanding issues: to-do list

Every open issue found outside the bug-hunt and DRY trackers. Each one is verified, fixed at the root, then deleted from
this file in the commit that lands it.

Progress: 1 to do, waiting on a maintainer decision. Checked against the code on 2026-12-28.

## Waiting on you

- [ ] 22. Nothing shuffles the order tests run in, so START.md's order-independence rule has no enforcer. Two shuffled
  module orders over ten registry-heavy modules (2106 passed each) found no dependence
  - Decide: add `pytest-randomly` to the `dev` group (a new dependency, so it needs the maintainer's consent), off by
    default (`-p no:randomly` in `pytest.ini`), with a weekly job that shuffles and prints the seed. On everywhere is
    the worse choice: it reseeds Faker and `random`, so `seed_data` changes per seed. Then name the job in START.md's
    order-independence bullet. Size S
  - The 52 tests found on 2026-12-27 are a different matter: they assume the order a database returns unsorted rows in,
    and are fixed only when one fails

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
