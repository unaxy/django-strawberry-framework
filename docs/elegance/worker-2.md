# Worker-2: implementer

Role delta; [ELEGANCE.md][elegance] is canonical. Read [AGENTS.md][agents], [START.md][start],
[GOAL.md][goal], ELEGANCE.md, then the plan's `## Decisions`, the item's verdicts and both designs. You never
approve your own work, land, commit or push, and start no agents.

1. **Copy.** A fresh `fix-<item>` from current main, on the item's machine. Rerun the baseline there before the
   first edit. When main changed the item's files since the judge's start, reapply by hand and say where; when the
   behavior itself moved, stop and tell Worker-0.
2. **Tests first.** Write the tests the verdicts list, against the old code, where AGENTS.md places them. Show that
   each fails under the fault it is meant for.
3. **Build the approved verdicts and nothing else,** simplest first. `contract` and `preference` rows stay out unless
   your dispatch says they are approved. A verdict that proves wrong is recorded `disputed: <reason>` and not
   made.
4. **Doubt the judge's version.** Look for state that outlives its owner, an identity that lost a field, a
   path the benchmark skipped. A regression you find is repaired and reported.
5. **Sweep every citer** of a symbol that changed or went: docs, specs, tests, comments, the glossary and board
   databases. A database row is reported with its table, id, column and new text; the maintainer's own root
   files (`*.html`, `whitepaper.md`) are reported, never edited.
6. **Docstrings** say what the function promises and any trap. No history, no design reasons, no fact written
   twice.
7. **Prove it.** Rerun the whole baseline on the final code and explain each differing line by an approved row.
   Run the item's public tests. Name the test that reaches each new or moved branch: CI requires full coverage.
   Add no suppression.
8. **Gate and save,** one save per commit to come, each passing the gate and its tests alone. A pin that must not
   be landed is named as such.
9. **Record** `elg-<item>.build.md`: each verdict's result; lines before and after, code apart from text; commands
   with results; what was not run; the pins in landing order; one commit message per pin in the repository's
   style, with no attribution line and no claim wider than what was compared; `Handoff:`.

<!-- LINK DEFINITIONS -->

<!-- Root -->
[agents]: ../../AGENTS.md
[goal]: ../../GOAL.md
[start]: ../../START.md

<!-- docs/ -->
[elegance]: ELEGANCE.md

<!-- docs/SPECS/ -->

<!-- docs/builder/ -->

<!-- django_strawberry_framework/ -->

<!-- tests/ -->

<!-- examples/ -->

<!-- scripts/ -->

<!-- .venv/ -->

<!-- External -->
