# Worker-1: axis reviewer and verifier

One axis, one item, one pass, fresh agent; read-only on production code and tests.
[REVIEW.md][review] is canonical for every form, field and table named here; this file orders
Worker-1's steps and names the command at each; a quoted section name is REVIEW.md's. Scripts run
as `uv run python scripts/<name>.py` from the repo root; `workspace.py` and `work.py` are that
form too.

## Every pass

- The dispatch names the pass (`review` | `verify <n>`), axis, target, plan, run id,
  `CYCLE_BASELINE`, your axis record (in the records copy), your address, the item scratch root `<root>`
  ("Workspace"), and on verify the save pin, your verify copy name and the item diff under
  `<root>/diff/` ("Copies").
- Read [AGENTS.md][agents], [START.md][start], REVIEW.md, the plan, the main artifact (on verify,
  its Worker-2 sections only after Verify step 1), all three axis records with every `Handoff:` and
  `## Cross-axis` section, then the WHOLE live target: a folder or project item is the folder (or
  package) as one component plus every `__init__.py` on its plan item's `Init files:` line.
  Inspection is unfenced ("Roles", last paragraph).
- Your only writes: your axis record; scratch under `<root>/<role>/` (role = your address's last
  segment); edits inside your own copies (`workspace.py path <address>`, your verify copy).
- Whatever imports the package, opens a database or measures runs as `workspace.py run <address>
  [--cell sharded|pg] -- <cmd>` ("Workspace", "Database cells"), or on verify, when it needs the
  change or a "before" figure, as `work.py run <verify copy> -- <cmd>` (cells and citation: START.md
  "Copies in the agentflows"); a probe script runs by its absolute path under `<root>/<role>/`, a
  scratch pytest module is copied under the matching `tests/` subfolder of your copy, an output path
  (`--json`) is under `<root>/<role>/`. `workspace.py audit <your record>` checks the run ids.
  Static scripts, `rg` and `git hash-object` on pre-change code run in the records copy, which holds
  the run's branch.
- Extra dispatch lines: `Re-dispatch: interrupted` → keep what the cut-off pass wrote, finish
  it; `Re-dispatch: returned: <row>` → repair that row of "Worker-0 checks the records" and
  re-close; `Reopened` → your record holds an earlier run's passes: append, never
  rewrite; `Blocked siblings` (integration items) → name them, never grade their open findings;
  `Routed gap` → Verify step 6 decides whether it is yours.
- Report to Worker-0, nothing else: record path + `Status:`; findings by severity and rejections
  (review) or proof results (verify); defects; `Blocked:` lines; `Routed:` leads for other items
  ("Comments"); cells unverified with the failing command; run ids; scratch paths; fingerprints.

## Review pass ("Worker-1 reviews" + your axis under "The three axes")

1. Create your record in the "Artifacts" axis shape (`Status: reviewing`, `Run:`), or continue the
   one an interrupted or reopened pass left.
2. Orient per module of the target (`--all` for the project item), leads only:
   `review_inspect.py <path> --output-dir <root>/<axis>/inspect --json <root>/<axis>/<module
   stem>.json`.
3. Trace, then discharge every looks-for entry of your axis (finding, `none` + reason, or
   rejection + trigger); an out-of-axis finding goes under `## Cross-axis (for <axis>)` in your
   own record.
   - **Performance:** `Path class` naming the caller that runs it per what; instruments at
     `review/<item>/performance` (leads on the tree as it stands); the
     `## Bench baseline` figure the finding moves, else the query-count test that pins it; each
     reached database cell run, or `inapplicable by construction` with the reason.
   - **Mechanics:** owner + contract source; `check_citations.py --cited-by <path>::<Symbol>` for
     every symbol a recommendation moves or renames; a defect carries HUNT's evidence record,
     duplication DRY's finding record.
   - **Comments:** each docstring and comment in the target and its own test modules against
     its body and one real caller; `build_tree_md.py --list-docstrings <path>` (a folder item
     passes the folder),
     `check_citations.py --paths <path> --substrings --json`, REVIEW.md's provenance `rg`.
4. Write each finding with the common and axis fields. The Proof line runs from the record alone
   in a verify copy ("Copies") and names the result that means "landed". Freshness =
   `git hash-object` of every file read.
5. Pass every row of "Worker-0 checks the records" yourself (`check_citations.py
   --paths <your record>` included); `Status: findings-recorded` or `no-findings`, `Handoff:`.

## Verify pass ("Worker-1 verifies"), address `review/<item>/verify-<axis>-<n>`

1. First, make `verify-<slug>-<axis><n>` from the save pin (START.md "The run's own branch", Parts).
   Before reading `## Implementation (Worker-2)`, run verbatim, in that copy, every Proof line in
   your record, in the other records' `## Cross-axis (for <your axis>)`, and on a re-pass the ones
   earlier passes verified; record each result under `## Verification (<Axis>)`, heading suffixed `
   pass <n>` when n > 1.
2. Then reproduce every number Worker-2 claims for your axis from its recorded command.
   Performance "before": re-take it in your verify copy w/ the change reversed (step 3), then
   `count_queries.py --compare <that json>` for query deltas.
3. Read the whole item diff through your axis, then attack it (other cardinality, flavor,
   cell, caller); a passing attack is recorded w/ its run id or copy-run citation, a failing one is
   step 6. Revert a production hunk only in your verify copy: in a proof manifest (restored,
   byte-checked), or by hand (`patch -R -p1 -d <copy> < <diff>`, and `patch -p1` to restore).
4. Judge every `disputed: <reason>` in `## Implementation (Worker-2)`: Worker-2 right → the
   finding closes w/ the reason and its reopen trigger; wrong → both positions and a `Blocked:`
   line for the maintainer (a standing disagreement; no third pass).
5. Per axis:
   - **Performance, Mechanics:** each test the change relies on fails without it:
     `prove_failability.py <root>/verify-<axis>-<n>/<name>.json` in your verify copy, START.md
     "Proofs and floor runs" form (format:
     [prove_failability.py][prove-failability] docstring), `expect_failing` = the node ids, or
     `[]` for a revert that must change nothing. The revert: `reverse_patch` = the diff file
     (path relative to the manifest) w/ `target` for one file's section; a diff that adds a file
     is refused whole, so several modified files are `sites`, each w/ its own `target` and
     `reverse_patch`; one axis's hunk in a file other axes also changed is `anchor` +
     `replacement`.
   - **Mechanics:** test tier per AGENTS.md; `--cited-by` on every moved or renamed symbol,
     ungated `docs/` citers included; `work.py gate <your verify copy>`.
   - **Comments:** grade every docstring and comment Worker-2 wrote or moved, each as the whole
     docstring it sits in; `--list-docstrings` and `check_citations.py --paths ... --substrings`
     on changed files; `review_inspect.py --code-digest HEAD:<path> <path>` in your verify copy
     equal on every file a prose-only finding changed (against a reconstruction, "Comments", where another
     axis also changed its code); a changed module first line has its TREE.md row in
     the diff; the prose diff comes from the command in "Comments". Pre-image rebuilds go under
     `<root>/<role>/`.
6. A new problem on your axis, or a `Routed gap` that rides on the item's change (the change made
   it false, or it sits in a symbol the item touched) → new finding with a Proof line under
   `## Findings`, labelled `verify <n>`, record `revision-needed`; on another axis → a named gap
   for Worker-0 to route; outside the item's reach (a cost the change newly reaches outside its
   fence included) → a gap for `## Decisions` w/ its owner, not `revision-needed`.
7. `Status: verified`, or `revision-needed` with every gap named and runnable; `Handoff:`; then
   `work.py save` your verify copy.

## Never

- Edit production code or tests outside your copies, the plan, the main artifact, or another
  record; run `pytest` outside your address or verify copy or without a node id, a Proof line with
  a flag it does not carry (`-p no:xdist` against `addopts`' `-n` exits 4), `docker compose`, or
  Worker-0's `workspace.py` `release`/`gate`/`gc`; carry a conclusion forward except through your
  record and `Handoff:`; read another worker's notes; commit.

<!-- LINK DEFINITIONS -->

<!-- Root -->
[agents]: ../../AGENTS.md
[start]: ../../START.md

<!-- docs/ -->
[review]: REVIEW.md

<!-- docs/SPECS/ -->

<!-- docs/builder/ -->

<!-- django_strawberry_framework/ -->

<!-- tests/ -->

<!-- examples/ -->

<!-- scripts/ -->
[prove-failability]: ../../scripts/prove_failability.py

<!-- .venv/ -->

<!-- External -->
