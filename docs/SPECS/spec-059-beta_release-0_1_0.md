# Spec: Beta release — cleanup, verification, and the alpha → beta cut-over to `0.1.0`

Planned for `0.1.0` (card `TODO-ALPHA-059-0.1.0`); **this card is the only
card at `0.1.0` and owns the version bump**
([Decision 3](#decision-3--lone-card-at-010--the-release-slice-owns-the-version-cut)).
Number conventions in this spec: bare three-digit numbers (`050` … `059`)
are **kanban card numbers**, dotted numbers (`0.0.16` /
`0.1.0` / `1.0.0`) are **package versions** — card `059` is the card that
cuts version `0.1.0`.
This card is a **release / verification card**: it ships no new subsystem and
no new consumer-facing symbol
([Decision 1](#decision-1--verification-only--the-consumer-surface-is-frozen)).
Its purpose is to make the alpha → beta milestone explicit and give the
cleanup / verification work a single named slice, instead of letting the
transition dissolve into an unstructured handful of doc tweaks and version
bumps spread across the last few patches. Concretely it does five things in
sequence:

1. **Gate on the Alpha queue.** Every other Alpha card must be `DONE` before
   this card's release slice may run — including the cards the card body's
   enumerated `DONE` range omits
   ([Decision 2](#decision-2--the-gating-set-is-the-whole-alpha-queue-not-the-cards-stale-done-range)):
   the rest of the `0.0.16` line (`052` parity-gap closure, `053` debug
   extraction [`spec-053`][spec-053], `054` the `get_queryset` relation
   info, `055` boundary+DRY squeeze
   [`spec-055`][spec-055]), the `0.0.17` line (`056`
   conversion registry, `057` federation), and the `0.0.18` line
   (`058` doc-debt discharge, `080` the nested-connection fetch-strategy
   spec, `081` the mutation write-pipeline spec, `082` the spec-archive
   script).
2. **Run the parity audit.** Build a source-complete inventory against pinned
   ⚛️ (`graphene-django`) and 🍓 (`strawberry-graphql-django`) revisions,
   then disposition every finding as `DONE`, explicitly deferred, or
   rejected with a recorded reason
   ([Decision 6](#decision-6--the-parity-audit-starts-from-a-source-complete-pinned-inventory)) —
   `0.1.0` is, by definition, the feature-parity milestone.
3. **Verify the matrix.** A full test pass under each supported
   `(Python, Django, Strawberry)` combination, with package coverage held at
   100% ([Decision 5](#decision-5--matrix-verification-rides-the-existing-ci-matrix-plus-isolated-venvs)).
4. **Do the milestone doc work.** `0.1.0` is a minor-version rollover, so the
   cut carries more than a version bump
   ([Decision 4](#decision-4--a-milestone-0-cut-carries-more-than-the-version-triplet)):
   the `alpha constraint` status tags in [`docs/GLOSSARY.md`][glossary] are
   lifted or re-worded, the board's `## Progress to 1.0.0` section advances,
   the alpha-status prose in `README.md` and `docs/GLOSSARY.md` flips to
   beta, the PyPI Development-Status trove
   classifier moves from `3 - Alpha` to `4 - Beta`, and the `## [0.1.0]` entry is
   dated atop `CHANGELOG.md`'s patch entries with the cumulative alpha history
   ([Decision 7](#decision-7--the-changelog-010-entry-covers-the-whole-shipped-alpha-line)).
5. **Cut, tag, publish.** The version triplet is verified at `0.1.0`, the
   maintainer tags the release in git, and the tag's CI run publishes the
   build to PyPI through Trusted Publishing once the maintainer approves it
   ([Decision 8](#decision-8--the-maintainer-tags-ci-publishes-through-trusted-publishing)).

Status: **PLANNED — no slice built yet.**
Five slices: Slice 1 (**queue gate + parity audit**), Slice 2 (**matrix
verification + release-readiness checklist**), Slice 3 (**doc status
cross-check** against the actual shipped surface), Slice 4 (**milestone doc
chores + the `CHANGELOG.md` `0.1.0` entry**), Slice 5 (**the `0.1.0` version cut +
tag + PyPI publish + card wrap**).

Permission caveat: [`AGENTS.md`][agents] prohibits `CHANGELOG.md` edits
without explicit permission; this spec's Slice 4 grants that permission for
writing the fresh `[0.1.0]` entry, and no earlier slice touches it.

---

## Key glossary references

Terms this spec relies on (statuses per [`docs/GLOSSARY.md`][glossary]):

- [`DjangoType`][glossary-djangotype],
  [`finalize_django_types`][glossary-finalize_django_types],
  [`DjangoOptimizerExtension`][glossary-djangooptimizerextension] — the core
  read-side surface the doc cross-check verifies against reality.
- [`DjangoConnectionField`][glossary-djangoconnectionfield],
  [`DjangoNodeField`][glossary-djangonodefield],
  [`DjangoNodesField`][glossary-djangonodesfield],
  [`DjangoListField`][glossary-djangolistfield],
  [Relay Node integration][glossary-relay-node-integration] — the Relay
  surface whose parity claims the audit re-verifies.
- [`FilterSet`][glossary-filterset], [`OrderSet`][glossary-orderset] — the
  shipped query-side sidecars counted toward parity.
- [`DjangoMutation`][glossary-djangomutation],
  [`DjangoFormMutation`][glossary-djangoformmutation],
  [`DjangoModelFormMutation`][glossary-djangomodelformmutation],
  [`SerializerMutation`][glossary-serializermutation],
  [Auth mutations][glossary-auth-mutations],
  [`FieldError` envelope][glossary-fielderror-envelope] — the three write
  flavors plus session auth, the largest parity block the audit closes out.
- [`Upload` scalar][glossary-upload-scalar],
  [`DjangoFileType`][glossary-djangofiletype],
  [`DjangoImageType`][glossary-djangoimagetype] — the file/image wire
  contract listed in the shipped-surface cross-check.
- [`DjangoGraphQLProtocolRouter`][glossary-djangographqlprotocolrouter],
  [Debug-toolbar middleware][glossary-debug-toolbar-middleware],
  [`TestClient`][glossary-testclient],
  [`GraphQLTestCase`][glossary-graphqltestcase],
  [Response-extensions debug middleware][glossary-response-extensions-debug-middleware],
  [`DjangoDebugExtension`][glossary-djangodebugextension] — the `0.0.14`
  joint-cut surfaces.
- [Visibility boundary][glossary-visibility-boundary],
  [Sealed execution queryset][glossary-sealed-execution-queryset],
  [`apply_cascade_permissions`][glossary-apply_cascade_permissions] — the
  hardened permission seams whose GLOSSARY status lines the cross-check
  re-verifies.
- [Joint version cut][glossary-joint-version-cut] — the release rule this
  card inverts: as the lone card at `0.1.0` it owns the cut itself.
- [Soft dependency][glossary-soft-dependency],
  [Hard dependency][glossary-hard-dependency],
  [`require_optional_module`][glossary-require_optional_module] — the
  dependency posture the published `0.1.0` wheel must preserve (import
  innocence with extras absent).
- [Live-first coverage mandate][glossary-live-first-coverage-mandate],
  [Strictness mode][glossary-strictness-mode],
  [Plan cache][glossary-plan-cache],
  [Schema audit][glossary-schema-audit] — verification-tier vocabulary; the
  test plan cites the first.
- [Cookbook parity][glossary-cookbook-parity],
  [Single-upstream parity][glossary-single-upstream-parity] — the two
  parity disciplines the Slice 1 audit applies.
- [Cross-subsystem invariants][glossary-cross-subsystem-invariants] — the
  `1.0.0`-scoped goals the beta docs must keep pointed at the beta queue,
  not claim early.
- [`FieldSet`][glossary-fieldset], [`Meta.fields_class`][glossary-metafields_class],
  [`Meta.search_fields`][glossary-metasearch_fields],
  [`AggregateSet`][glossary-aggregateset],
  [`Meta.aggregate_class`][glossary-metaaggregate_class],
  [`Meta.choice_enum_names`][glossary-metachoice_enum_names] — the beta-line
  (`0.1.x`) surfaces this card explicitly does NOT ship; the doc flips must
  keep them `planned`.
- [`ConfigurationError`][glossary-configurationerror] — the
  package's typed refusal; the known surviving `alpha constraint` is a deferred
  check, so nothing raises it there.

## Slice checklist

Each top-level item maps to one commit / PR. **Five slices.** The card is an
M: no new code, but the verification and doc breadth is real and each slice
is a distinct gate.

- [ ] **Slice 1 — Queue gate + parity audit**
  - [ ] Verify every other Alpha card is `DONE`: the card body's
        `DONE-013-0.0.4` … `DONE-044-0.0.14` range (plus `DONE-024-0.0.7`,
        `DONE-045-0.0.14` and `058`), the 0.0.14-line security cards
        `DONE-046-0.0.14` … `DONE-049-0.0.14` the body omits, AND cards `050` and `051`
        (`0.0.15`), `052`–`055` (`0.0.16`), `056`–`057` (`0.0.17`) and `080`–`082` (`0.0.18`)
        ([Decision 2](#decision-2--the-gating-set-is-the-whole-alpha-queue-not-the-cards-stale-done-range)).
        If any is not `DONE`, this card stops here.
  - [ ] Run the parity-disposition audit
        ([Decision 6](#decision-6--the-parity-audit-starts-from-a-source-complete-pinned-inventory)):
        record the exact upstream release/commit for each library, inventory
        every public parity finding directly from those revisions, and join
        every finding by stable ID to `DONE`, a recorded deferral (beta card
        or `BACKLOG.md` row), or a named rejection/non-goal. The output is a
        sibling audit artifact — one source row per finding and no
        board-derived omissions.
  - [ ] Verify no stale skipped tests refer to already-shipped slices
        (board release-readiness item; `rg -n "skip" tests/ examples/` sweep
        with each hit dispositioned).
- [ ] **Slice 2 — Matrix verification**
  - [ ] Full-matrix CI run (workflow_dispatch on
        `.github/workflows/django.yml` — the full matrix including the
        sharded `FAKESHOP_SHARDED=1` rows) green, and a dispatched run of
        `.github/workflows/postgres.yml`, which runs on no push. Both run
        again on the commit to be tagged (Slice 5).
  - [ ] Local floor/ceiling spot-checks in **isolated** venvs (never the
        shared `.venv`): the pinned floor row
        (`Django==5.2.20`, `strawberry-graphql==0.328.0`, Python 3.10) and
        the newest row (Django `latest` on Python 3.14, with `6.1.*` rows
        on 3.12/3.13)
        ([Decision 5](#decision-5--matrix-verification-rides-the-existing-ci-matrix-plus-isolated-venvs)).
  - [ ] The dispatched run's `coverage` job green at 100%
        (`fail_under = 100`), `uv run ruff format .` and
        `uv run ruff check --fix .` clean — the board's release-readiness
        checklist discharged item by item.
- [ ] **Slice 3 — Doc status cross-check**
  - [ ] `README.md`, `docs/README.md`, `CONTRIBUTING.md`,
        `docs/GLOSSARY.md`, `docs/TREE.md`
        cross-checked against the actual shipped surface: every `shipped`
        marker names a real, tested capability; every `planned` marker names
        a live beta card; the `docs/GLOSSARY.md` "Public exports" list covers
        `django_strawberry_framework/__init__.py::__all__`.
  - [ ] GLOSSARY edits go through the glossary **DB** + re-render
        (`scripts/build_glossary_md.py`), never hand-edits; `docs/TREE.md`
        via `scripts/build_tree_md.py`.
- [ ] **Slice 4 — Milestone doc chores + the `CHANGELOG.md` `0.1.0` entry**
  - [ ] Lift or re-word every `alpha constraint` status tag in
        [`docs/GLOSSARY.md`][glossary]: a constraint the alpha line actually
        resolved is lifted; a constraint that survives into beta (e.g.
        [`DjangoType`][glossary-djangotype]'s deferred manual
        relation-cardinality validation) is re-worded so it no longer claims
        the alpha phase ([Decision 4](#decision-4--a-milestone-0-cut-carries-more-than-the-version-triplet),
        [Risks](#risks-and-open-questions)).
  - [ ] Flip the milestone-status prose: `README.md` "Status" section,
        `GOAL.md`'s `0.1.0` beta milestone line and `TODAY.md`'s
        alpha-column pointer, the `CHANGELOG.md` Versioning block's `0.1.0`
        row, and the GLOSSARY status legend and "Alpha-quality" wording.
  - [ ] Advance the board's `## Progress to 1.0.0` section — via the kanban
        DB + `scripts/build_kanban_md.py` / `build_kanban_html.py` regen,
        never a hand edit of the generated exports.
  - [ ] Move the PyPI trove classifier from
        `Development Status :: 3 - Alpha` to `Development Status :: 4 - Beta`
        ([Decision 4](#decision-4--a-milestone-0-cut-carries-more-than-the-version-triplet)).
  - [ ] Date the open `CHANGELOG.md` `## [0.1.0] - Unreleased` heading, atop the
        existing `## [0.0.x]` patch entries, as `## [0.1.0] - YYYY-MM-DD`, with a
        one-paragraph release summary carrying the three parity carve-outs, plus cumulative
        Added / Changed / Fixed / Removed sections covering the shipped alpha line
        ([Decision 7](#decision-7--the-changelog-010-entry-covers-the-whole-shipped-alpha-line);
        permission granted by this slice).
- [ ] **Slice 5 — The `0.1.0` cut + tag + publish + card wrap**
  - [ ] Verify the version triplet, which moved to `0.1.0` when the line
        opened ([Decision 3](#decision-3--lone-card-at-010--the-release-slice-owns-the-version-cut)):
        `django_strawberry_framework/__init__.py::__version__` (the single
        version literal — `pyproject.toml` is `dynamic = ["version", "readme"]` and
        `uv.lock` records no version for the editable root package),
        `tests/base/test_init.py::test_version` (which compares the installed
        metadata with that literal and needs no edit), and the GLOSSARY
        package-version row.
  - [ ] A dispatched run of `django.yml` (full matrix) and one of `postgres.yml`,
        both green on the commit to be tagged.
  - [ ] `uv build` artifact smoke; the maintainer pushes the `v0.1.0` tag
        and approves the `pypi` environment run of `publish.yml`
        ([Decision 8](#decision-8--the-maintainer-tags-ci-publishes-through-trusted-publishing));
        post-publish, a `pip install django-strawberry-framework==0.1.0`
        smoke check in an isolated venv imports cleanly with no extras.
  - [ ] Card flip to Done + `KANBAN.md` / `KANBAN.html` regeneration from
        the DB; `import_spec_terms` run against this spec.

## Problem statement

Alpha's stated exit criterion is feature parity with the two
upstreams — the board's To-Do-Alpha column header says so, `GOAL.md`'s
milestone list pins `0.1.0` as the beta at parity with the overlap of
`graphene-django` and `strawberry-graphql-django`, and `CHANGELOG.md`'s
Versioning block names it the alpha → beta cut-over. Every parity feature card in the alpha queue is done or
scheduled ahead of this card; what has no home is the cut-over itself. When
every other Alpha card is `DONE`, this card is the only thing left between
the current state and the beta release, and without it the transition
becomes an unstructured handful of doc tweaks and version bumps spread
across the last few patches: the parity audit never happens on a named
slice, the full matrix pass never blocks anything, the `alpha constraint`
glossary tags and the README's alpha notice go stale the moment
`0.1.0` ships, and the `0.1.0` release notes never get a single coherent
entry of their own. Tracking the release as its own card forces all of that
to happen once, in order, with evidence.

## Current state

- The package's newest released cut is `0.0.15`; `__version__` reads
  `0.0.16` for the open development line. Ten Alpha cards remain ahead of
  this one, across three
  [joint-version-cut][glossary-joint-version-cut] lines: `0.0.16` — `052`
  (parity-gap closure), `053` (the
  [`DjangoDebugExtension`][glossary-djangodebugextension] extraction,
  [`spec-053`][spec-053]), `054` (the `get_queryset` relation info), and
  `055` (boundary hardening +
  DRY squeeze, [`spec-055`][spec-055]), with `055` landing last and owning
  the cut; `0.0.17` — `056`
  (conversion registry) and `057` (federation, owns the cut); `0.0.18` —
  `058` (doc-debt discharge), `080` and `081` (owning specs for the
  nested-connection fetch-strategy seam and the mutation write pipeline) and
  `082` (the spec-archive script). All are sequenced before this card —
  three alpha patches stand between `0.0.15` and this card's `0.1.0`.
- The card body's Definition-of-done range ("every other Alpha card
  `DONE-013-0.0.4` through `DONE-044-0.0.14` plus `DONE-024-0.0.7` and
  `DONE-045-0.0.14`", plus `058` by name) omits `DONE-046-0.0.14` …
  `DONE-049-0.0.14` and cards 050–057 and 080–082 — a card-text gap this spec resolves by
  Decision 2 and records in [Risks](#risks-and-open-questions).
- The supported matrix per `pyproject.toml`: Python `>=3.10`
  (classifiers 3.10–3.14), `Django>=5.2.20` (classifiers 5.2 / 6.0 / 6.1),
  `strawberry-graphql>=0.328.0`, `graphql-core>=3.3.1,<3.4`, `django-filter>=25.2`,
  `typing-extensions>=4.14.0`, `asgiref>=3.9.1`, `cross-web>=0.6.0`. CI
  (`.github/workflows/django.yml`) carries the pinned floor row
  (`Django 5.2.20` / Python 3.10 / `strawberry 0.328.0`) through the newest
  rows (`6.1.*` on 3.12/3.13, `latest` on 3.14), each in single-DB and
  sharded (`FAKESHOP_SHARDED=1`) variants; the
  full matrix runs on `workflow_dispatch` and on the weekly schedule.
- The board carries its own `## Release readiness checklist` (version sites
  match, README matches exports, docs agree on shipped/planned state, no
  stale skips, mirrored tests, ruff clean, pytest at 100%) — this card is
  where that checklist is actually executed.
- The PyPI trove classifier says `Development Status :: 3 - Alpha`, which
  is wrong for a beta.
- `CHANGELOG.md` has no minor-version entry; every release entry is a
  `0.0.x` patch entry gated behind the maintainer-permission rule. The
  `## [0.0.14]` entry covers cards `DONE-041-0.0.14` … `DONE-049-0.0.14`,
  marking eight breaks **BREAKING**, 047's `"connection"` relation default
  and 048's removed file/image `path` among them; 046's required
  `django_application` stands unmarked under `Added`.
- The two upstream parity audits (the ⚛️ `graphene-django` audit and the 🍓
  `strawberry-graphql-django` audit) produced the card set that became the
  alpha queue; the "Alpha cards must claim upstream parity" board decision
  requires each Alpha card that ships a consumer-facing capability to
  ground its claim in a specific upstream `path::symbol`. The original source inventories, stable finding
  IDs, and audited revisions are not preserved as one immutable release
  artifact. Board cards can prove the disposition of findings they contain,
  not the absence of a finding dropped before card creation; Slice 1 must
  reconstruct a complete pinned inventory before producing the closing
  disposition ledger.
- A `0.1.0` parity audit has run once: its homeable findings are homed on
  existing cards and its six residual code gaps are card
  `052` (Upstream parity-gap closure). This card's open question about an
  audited `extensions.code` on the connection pagination rejections
  (`PaginationArgumentError`) is discharged: every instance carries
  `django_strawberry_framework/utils/errors.py::PAGINATION_INVALID_ERROR_CODE`.
  Slice 1's ledger treats that audit
  as evidence to join, not as the pinned source universe (Decision 6's
  reconstruct-from-pinned-revisions obligation stands).

## Goals

- The alpha → beta cut is a single, evidence-backed event: queue verified
  empty, parity findings dispositioned, matrix green, docs truthful, version
  cut, tag pushed, wheel published.
- `0.1.0` is installable from PyPI and imports cleanly with no optional
  extras present (the [soft dependency][glossary-soft-dependency] import
  innocence holds on the published artifact, not just the repo tree).
- Every status surface — README, `docs/README.md`, GLOSSARY, TREE, GOAL,
  TODAY, the board — agrees the package is a beta, and none of them claims
  anything the shipped surface cannot do.
- The `alpha constraint` vocabulary is retired from
  [`docs/GLOSSARY.md`][glossary]: lifted where the constraint fell, re-worded
  where it survives into beta.
- The `CHANGELOG.md` `[0.1.0]` entry is the readable summary of the whole
  alpha line — a new consumer can learn what the package is from that one
  entry.

## Non-goals

- **No new subsystem, symbol, or behavior change.** The predicted package
  delta is exactly the version string (and the trove classifier). Anything
  discovered mid-verification that needs code gets its own card
  ([Decision 1](#decision-1--verification-only--the-consumer-surface-is-frozen)).
- **No API freeze.** Strict SemVer begins at `1.0.0`
  (`TODO-STABLE-076-1.0.0`), not here. Beta may still break pre-`1.0`
  contracts with documented migrations, exactly as alpha did.
- **No beta-line feature pull-forward.** [`FieldSet`][glossary-fieldset] /
  [`Meta.fields_class`][glossary-metafields_class] (`0.1.1`),
  [`Meta.search_fields`][glossary-metasearch_fields] (`0.1.2`),
  [`AggregateSet`][glossary-aggregateset] /
  [`Meta.aggregate_class`][glossary-metaaggregate_class] (`0.1.3`), and
  [`Meta.choice_enum_names`][glossary-metachoice_enum_names] (`0.1.4`) stay
  `planned`; the doc flips must not soften their status.
- **No migration-guide authoring.** Migration and adoption guides are
  `TODO-BETA-074-0.1.8`.
- **No CI matrix redesign.** The matrix is exercised as it exists; adding
  rows or version floors is not this card.

## Borrowing posture

There is nothing to borrow: this card ships process, not code. The card's
board labels pin it as "release / verification card — gates the alpha → beta
cut; not an upstream-parity feature", so the board's "Alpha cards must claim
upstream parity" decision does not bind it (no `ParityClaim`, no
`Verified in upstream` section — the card body carries neither). The
upstreams enter this card only as the **object** of Slice 1's audit: the two
parity audits' ⚛️ / 🍓 findings are dispositioned against the shipped
surface, applying the established
[single-upstream parity][glossary-single-upstream-parity] rule (a surface
only one upstream ships claims parity with that one, recording the other's
absence plainly) and the [cookbook parity][glossary-cookbook-parity]
obligation (migration claims validate against the working
`django-graphene-filters` cookbook, not a hypothetical app).

## User-facing API

None. The consumer-visible changes are exactly:

- `django_strawberry_framework.__version__` == `"0.1.0"` (the single
  version literal — `pyproject.toml` derives from it via hatch).
- The PyPI Development-Status trove classifier moves from `3 - Alpha` to
  `4 - Beta` ([Decision 4](#decision-4--a-milestone-0-cut-carries-more-than-the-version-triplet)).
- The published release notes (`CHANGELOG.md` `[0.1.0]`) and the beta-status
  documentation set.

Every import path, symbol, wire format, and error contract is byte-identical
to the last shipped alpha patch (the 058 cut, planned `0.0.18`).

## Architectural decisions

### Decision 1 — Verification only — the consumer surface is frozen

**Decision**: this card ships no code beyond the version-triplet sites, which
move when its line opens (the
card's predicted files are `django_strawberry_framework/__init__.py` and
`tests/base/test_init.py`, whose `test_version` needs no edit, plus
`pyproject.toml` for the trove classifier only). Every
verification failure discovered by Slices 1–3 is dispositioned as either
(a) a doc fix (in scope — Slice 3/4 own doc truthfulness), or (b) a code
defect, which **blocks the cut and gets its own card** rather than being
absorbed here. A release card that quietly grows a bug-fix payload defeats
its purpose: the cut must certify the queue that already shipped, not smuggle
one more change past the per-card review discipline.

**Alternative rejected**: folding small fixes into the release card
("while I'm here") — the repo's standing scope-creep rule
([`START.md`][start]) and the audit trail both argue for a clean cut; a
blocking defect at this stage is precisely the signal that the alpha queue
was not actually done.

### Decision 2 — The gating set is the whole Alpha queue, not the card's stale `DONE` range

**Decision**: the Slice 1 gate is "**every other Alpha card is `DONE`**" —
concretely cards `052`–`055` (`0.0.16`), `056`–`057` (`0.0.17`), and `058`
and `080`–`082` (`0.0.18`), in addition to the card body's enumerated `DONE-013-0.0.4` …
`DONE-044-0.0.14` (plus `DONE-024-0.0.7` and `DONE-045-0.0.14`) range, the
0.0.14-line security cards `DONE-046-0.0.14` … `DONE-049-0.0.14`,
`DONE-050-0.0.15` and `DONE-051-0.0.15`, all of which are already satisfied.

**Rationale**: the card's Definition-of-done range enumerates cards
through `DONE-045-0.0.14` plus `058` and omits the rest of the queue. The board
column's own framing — "The final card in this column is the `0.1.0` release
itself" — is the intent; a literal reading of the stale range would let this
card cut `0.1.0` while `0.0.16`–`0.0.18` sit unshipped, which would strand
those patch cuts behind a minor version that already passed them. The card
text is preferred where it decides scope, but here the card text and the
board column conflict with each other; this Decision resolves toward the
column and the conflict is recorded in [Risks](#risks-and-open-questions).

**Alternative rejected**: cutting `0.1.0` ahead of the `0.0.16`–`0.0.18`
lines and re-versioning cards 052–058 and 080–082 onto the `0.1.x` line — they are
parity and maintainability cards, not beta features; renumbering the queue
costs more than holding the milestone until the alpha line drains, and the
maintainer sequenced them into alpha deliberately (extraction before the
boundary card, docs-debt discharge last, all before beta).

### Decision 3 — Lone card at `0.1.0` — the release slice owns the version cut

This card is the **only** non-Done card at `0.1.0`: its
nearest alpha-queue neighbor is `0.0.18` (cards 058 and 080–082, 058 owning that cut,
behind the `0.0.17` and `0.0.16` lines), and the next column starts
the `0.1.x` beta line. So Slice 5 verifies the version triplet —
`django_strawberry_framework/__init__.py::__version__` (the single version
literal; `pyproject.toml` is `dynamic = ["version", "readme"]`),
`tests/base/test_init.py::test_version` (which holds no literal and needs no
edit), and the GLOSSARY package-version row. The literal, that row and the
`CHANGELOG.md` `## [0.1.0] - Unreleased` heading move in the commit that opens
the `0.1.0` line, before Slice 1, as they do on every line; no slice moves them.
The [joint version cut][glossary-joint-version-cut] rule is satisfied
trivially: a queue of one is its own last card. Unusually for the shape,
this triplet is a **minor**-version move, which is why Decision 4 expands
what rides the cut.

### Decision 4 — A milestone (`.0`) cut carries more than the version triplet

**Decision**: because `0.1.0` is a minor-version rollover — the board's
`## To Do - Alpha (0.1.0)` header names it as the column's release target —
the cut carries the milestone-completion chores as **first-class Slice 4
deliverables**, not afterthoughts:

- **`alpha constraint` tags in [`docs/GLOSSARY.md`][glossary]**: each is
  dispositioned. A constraint the alpha line resolved is lifted. A
  constraint that survives (at authoring time, the known survivor is
  [`DjangoType`][glossary-djangotype]'s "manual override validation for
  relation cardinality is deferred; the package trusts relation-field
  annotations supplied by the consumer") is **re-worded, not lifted** — this
  card ships no code, so it cannot resolve a real constraint; the wording
  simply stops claiming the alpha phase (e.g. "current constraint" /
  "deferred to the beta line"). The status-legend definition of
  `alpha constraint` itself is updated or retired to match. All via the
  glossary DB + re-render.
- **`## Progress to 1.0.0`**: the board section advances (Alpha row to
  100%, overall percentage recomputed) — via the kanban DB + regen.
- **Milestone-status prose**: `README.md`'s "Status" section
  ("`0.0.16`, alpha, single maintainer") becomes the beta framing;
  `GOAL.md`'s `0.1.0` milestone line, `TODAY.md`'s alpha-column pointer and
  the `CHANGELOG.md` Versioning block's `0.1.0` row read as reached;
  the "Alpha-quality" wording on the GLOSSARY's package-version line becomes
  the beta wording.
- **The trove classifier**: `Development Status :: 3 - Alpha` →
  `Development Status :: 4 - Beta` in `pyproject.toml` `classifiers` — the
  one place the published index itself encodes the milestone. (`4 - Beta` is
  the exact trove term for this phase.)

**Alternative rejected**: treating the milestone chores as ordinary Slice 5
doc fold-in — these items are invisible to the routine patch-cut checklist
and rot silently when skipped.

### Decision 5 — Matrix verification rides the existing CI matrix plus isolated venvs

**Decision**: the "full test pass under each supported
`(Python, Django, Strawberry)` combination" requirement is discharged by
(a) a full-matrix CI run — `workflow_dispatch` on
`.github/workflows/django.yml`, which runs every row including the pinned
floor (`Django==5.2.20` / Python 3.10 / `strawberry-graphql==0.328.0`) and
the sharded `FAKESHOP_SHARDED=1` variants, with a dispatched
`.github/workflows/postgres.yml` beside it, the only run of the tests marked
`pg`; both are dispatched again on the commit to be tagged, since later slices
change the tree after Slice 2 — and (b) two local spot-checks in
**isolated** venvs (`uv venv <scratch>/... && uv pip install --python <path>`):
the floor row and the newest row (Django `latest` on Python 3.14; the
`6.1.*` rows require
Python ≥ 3.12). The shared `.venv` is never mutated for matrix testing —
`uv pip install` ignores `UV_PROJECT_ENVIRONMENT` and would corrupt the
concurrent sessions' environment.

**Rationale**: CI is the authoritative matrix (it already encodes the
supported combinations and the two database topologies); local isolated
runs exist to make the floor and ceiling reproducible without a CI
round-trip and to smoke the built wheel. Defining the matrix in this spec
would duplicate — and eventually contradict — the workflow file.

**Alternative rejected**: a local tox/nox matrix harness — new tooling for a
one-card need; the CI matrix plus two spot rows covers the same evidence.

### Decision 6 — The parity audit starts from a source-complete pinned inventory

**Decision**: Slice 1 records the exact upstream release or commit used for
each library and inventories the full audited public surface directly from
those immutable revisions. Each source finding receives a stable ID before
it is joined to board evidence in a **disposition ledger**: `DONE` (naming
the shipping card), `deferred` (naming the beta card or `BACKLOG.md` row and
the recorded reason), or `rejected` (naming the decision that rejected it).
Existing audit-derived cards and shipped cards' `Verified in upstream`
claims are evidence for the join, never the source universe. The
[single-upstream parity][glossary-single-upstream-parity] rule applies to
findings only one upstream ships; the
[cookbook parity][glossary-cookbook-parity] rule governs any migration-claim
row. A finding with **no** disposition is a cut blocker: either a card is
created (and the cut waits, per Decision 1) or a deferral is recorded with
maintainer sign-off.

**Rationale**: the parity claim is `0.1.0`'s entire semantic content — the
version means "parity reached". Deriving the source set from cards makes the
proof circular because it cannot detect a finding lost before card creation.
Pinned revisions make the target immutable while the stable-ID one-to-one
join proves completeness and preserves every settled deferral.

**Alternative rejected**: auditing current moving upstream HEADs. New
upstream features are future findings, not alpha debt; pinning the exact
historical target makes the milestone reproducible without chasing drift.

### Decision 7 — The CHANGELOG `0.1.0` entry covers the whole shipped alpha line

**Decision**: a fresh `## [0.1.0] - YYYY-MM-DD` heading is authored atop the
existing patch entries (when the open line already carries a
`## [0.1.0] - Unreleased` heading, that one is dated and no second is added),
carrying (a) a one-paragraph release summary — the package's positioning sentence plus the
parity statement — and (b) cumulative `Added` / `Changed` / `Fixed` / `Removed` sections
covering the shipped alpha line **from `0.0.6` through the last alpha patch actually shipped**
(expected to be `0.0.18`, after the `0.0.16` / `0.0.17` / `0.0.18` lines land), matching the
card text's "covering `0.0.6` through the last shipped alpha patch". The `0.0.14` cards
`DONE-045-0.0.14` … `DONE-049-0.0.14` (sealed visibility boundary, transport security,
resource policy, secure output defaults, dependency + CI hardening) carry their intentional
breaks (046's, 047's and 048's) into `Changed`. Breaking wire-format changes that shipped
mid-alpha (the `0.0.6` `PositiveBigIntegerField` → [`BigInt`][glossary-bigint-scalar] switch,
the `0.0.9` model-anchored `GlobalID` default, the `0.0.11` file/image structured output, the
`0.0.16` nested to-many filter branch that takes `some`, `none` or `every`) are
called out explicitly in `Changed` — a `0.0.5`-era consumer upgrading straight to `0.1.0` must
be able to find every wire break in one entry.

The parity statement carries the three carve-outs the card's Definition of
done requires, one sentence each:

- **Per-field read permissions**: `0.1.0` ships none. The raise-only
  `check_<field>_permission` gates arrive with [`FieldSet`][glossary-fieldset]
  at `0.1.1`; the full declarative capability is the post-`1.0.0`
  `declarative_row_and_field_permissions` row in `BACKLOG.md`.
- **Model `@property` auto-binding**: `0.1.0` binds none, and neither does
  `0.1.1`, whose computed fields need a paired `resolve_<field>`. The owners
  are the post-`1.0.0` `computed_fields_binding` and
  `computed_field_optimizer_hints` rows in `BACKLOG.md`.
- **The migration path**: an unregistered relation target fails at type
  finalization, where `graphene-django` drops the field and
  `strawberry-graphql-django` falls back to a pk-only type, and the migration
  guides that explain it ship at `0.1.8`, not with the beta.

**Alternative rejected**: a thin `[0.1.0]` entry that just links the patch
entries — this entry is the one place the alpha line gets a coherent
narrative; a link farm defers the reading cost to every future consumer.

### Decision 8 — The maintainer tags; CI publishes through Trusted Publishing

**Decision**: Slice 5's terminal actions — the release commit and the
`v0.1.0` tag push — are executed by the maintainer, and the tag push starts
the repository's standing release workflow, `.github/workflows/publish.yml`
(this card uses it; it does not build it). That workflow builds the sdist and
wheel from the tagged tree, refuses a tag that does not match `__version__`,
and holds the upload on the `pypi` environment until the maintainer approves
it; the upload then exchanges a GitHub OIDC token for a PyPI credential
through Trusted Publishing, so no PyPI API token exists for anyone to handle,
and the published files carry PEP 740 attestations naming
`unaxy/django-strawberry-framework`. The executing agent prepares everything
up to that boundary (the triplet check, `uv build`, the built-artifact smoke
check, the commands per [`CONTRIBUTING.md`][contributing]'s publish flow) and
stops. This follows the repo's standing authorization rules
([`AGENTS.md`][agents]: only the maintainer pushes, and agents never
create or switch branches without authorization). Post-publish, the agent-side verification
resumes: an isolated-venv `pip install django-strawberry-framework==0.1.0`
must import cleanly with no extras installed and report
`__version__ == "0.1.0"`.

**Alternative rejected**: `uv publish --token` from the maintainer's machine
— it needs a long-lived PyPI API token on disk, uploads whatever local tree
built the files rather than the tagged one, and publishes no provenance
attestation tying the release to this repository.

## Implementation plan

Per-slice delta table (this card's weight is verification breadth; the code
delta is the triplet, moved when the line opens):

| Slice | Work | Files touched | Risk profile |
|---|---|---|---|
| 1 | Queue gate + parity disposition ledger + stale-skip sweep | the sibling audit artifact (ledger); none in-package | LOW — read-only audit; blockers stop the card |
| 2 | Full-matrix CI dispatch + isolated floor/ceiling venv runs + release-readiness checklist | none (verification only) | MEDIUM — a red row blocks the cut |
| 3 | Doc status cross-check | `README.md`, `docs/README.md`, `CONTRIBUTING.md`, `docs/GLOSSARY.md` (DB+regen), `docs/TREE.md` (regen) | LOW — doc-only |
| 4 | Milestone chores + the CHANGELOG `0.1.0` entry | GLOSSARY DB+regen, kanban DB+regen, `README.md`, `GOAL.md`, `TODAY.md`, `pyproject.toml` (classifier), `CHANGELOG.md` | MEDIUM — permission-gated file; generated-file discipline |
| 5 | Version triplet check + build + tag + publish + card wrap | `django_strawberry_framework/__init__.py`, GLOSSARY version row, kanban regen | MEDIUM — the irreversible step is the maintainer's tag push and publish approval |

Sequencing constraints: Slice 1 gates everything (Decision 2). Slice 2 runs
against the tree after the last alpha patch lands (the 058 cut, planned
`0.0.18`), not before. Slices 3 and 4 may interleave
(both are doc passes) but Slice 4's CHANGELOG entry lands last among the
doc edits so the release date is real. Slice 5 starts only after Slices 1–4
are green: the tag and the publish approval are the last steps, so an aborted
cut leaves `main` on an open, unreleased `0.1.0` line.

## Helper-reuse obligations (DRY)

This card introduces no helpers. Its obligation is the inverse — reuse the
existing release machinery rather than re-spelling it: the glossary DB +
`scripts/build_glossary_md.py` for every GLOSSARY edit, the kanban DB +
`scripts/build_kanban_md.py` / `scripts/build_kanban_html.py` for the board
(both are generated exports; hand edits decay), `scripts/build_tree_md.py`
for `docs/TREE.md`, the [`CONTRIBUTING.md`][contributing] Building /
Publishing sections
(`uv build`, then the tag-triggered `publish.yml`) and its single-sourced "Updating the package
version" section verbatim, and
`scripts/check_spec_glossary.py`
plus `import_spec_terms` for this spec's own term hygiene at card wrap.

## Edge cases and constraints

- **Concurrent sessions**: the maintainer runs parallel sessions against
  this tree. Slice 2's verification runs must be coordinated — a full-suite
  gate is meaningless over a tree carrying another session's half-landed
  work, and the fakeshop `db.sqlite3` must not be reset while a concurrent
  card-wrap is active. Reconcile the working-tree state with the maintainer
  before treating any red as this card's blocker.
- **Generated files**: `KANBAN.md` / `KANBAN.html` / `docs/GLOSSARY.md` /
  `docs/TREE.md` are DB- or script-rendered; every Slice 3/4 edit goes
  through the source and re-render, and the resulting diff is checked to
  contain only the intended change.
- **`uv.lock` scope**: the lockfile carries no version literal for the
  editable root package (dynamic versioning), so the cut does not touch it;
  dependency entries move with dependency-gate cards, never
  with a release cut.
- **Trove classifier wording**: the classifier list is validated by PyPI at
  upload — `Development Status :: 4 - Beta` is the exact registered string;
  a typo fails at publish time, so the built wheel's metadata is checked
  before the maintainer pushes the tag.
- **Isolated-venv discipline**: matrix and smoke installs never touch the
  shared `.venv` (`uv pip install --python <scratch>/<venv>/bin/python`); the
  Django 6.x rows require Python ≥ 3.12.
- **ASCII-only applies to `.py` sources**; the doc flips may keep existing
  typography. Ruff format/check run after any edit that touches Python
  (here: `__init__.py`).

## Test plan

- **No new test surface**: the card adds no code and edits no test;
  `tests/base/test_init.py::test_version` compares the installed metadata
  with `__version__` and holds no version literal (the [live-first coverage
  mandate][glossary-live-first-coverage-mandate] is untriggered — there is
  no new line to cover).
- **Gate 1 (Slice 2)**: full-matrix CI dispatch green — every
  `(Python, Django, Strawberry)` row, single-DB and sharded — plus the two
  isolated-venv spot rows, and `postgres.yml` green. Both workflows are green
  on the commit that gets the tag. Package coverage at 100% (`fail_under = 100`).
- **Gate 2 (Slice 2)**: the board's release-readiness checklist executed
  item by item: version sites match, README status
  matches actual top-level exports, docs agree on shipped/planned state, no stale
  skipped tests, mirrored tests for all source modules, `ruff format` /
  `ruff check` clean.
- **Gate 3 (Slice 5)**: built-artifact verification — `uv build`, then in an
  isolated venv: install the wheel, `import django_strawberry_framework`
  with no extras present (import innocence holds on the artifact),
  `__version__ == "0.1.0"`, and one minimal `DjangoType` +
  [`finalize_django_types`][glossary-finalize_django_types] schema build.
  Post-publish, the same smoke against the PyPI artifact.
- **Suite-run discipline**: per [`AGENTS.md`][agents], the full suite and
  the coverage gate run only in GitHub Actions; local runs are targeted.

## Doc updates

- Slice 3 (truthfulness pass): `README.md`, `docs/README.md`,
  `CONTRIBUTING.md`, `docs/GLOSSARY.md` (DB + re-render),
  `docs/TREE.md` (regen).
- Slice 4 (the milestone set): `docs/GLOSSARY.md` `alpha constraint`
  dispositions + status legend + "Alpha-quality" wording (DB + re-render);
  `README.md` Status section; `GOAL.md` / `TODAY.md` / `CHANGELOG.md`
  Versioning milestone references; `KANBAN.md` / `KANBAN.html`
  `## Progress to 1.0.0` (DB + regen); `pyproject.toml` classifiers;
  `CHANGELOG.md` (permission granted by Slice 4).
- Slice 5: a check of the version triplet's doc member (the GLOSSARY
  package-version row) plus the card flip and board regen; `import_spec_terms` against this
  spec at wrap.

## Risks and open questions

- **Card-text gap (gating range)**: the card's DoD enumerates
  `DONE-013-0.0.4` … `DONE-045-0.0.14` plus `058` and omits
  `DONE-046-0.0.14` … `DONE-049-0.0.14` and cards 050–057 and 080–082. This spec resolves it
  toward the board-column intent (Decision 2) — the conflict is recorded here because the card
  conflicts with the board's own column framing and with [`spec-055`][spec-055]'s sequencing
  decisions rather than with repo docs. Preferred answer: gate on every other Alpha card.
  Fallback: if the maintainer re-orders the queue, the gate set follows the queue, not this
  spec's snapshot.
- **Blocking defects found by verification**: a red matrix row or a parity
  finding with no disposition stops the cut (Decision 1). Preferred answer:
  card the defect, land it as its own patch, then re-enter this card at
  Slice 2. Fallback: none — a release card that ships around a known red
  defeats its purpose.
- **Surviving `alpha constraint` wording**: the known survivor
  ([`DjangoType`][glossary-djangotype]'s deferred relation-cardinality
  validation) needs a beta-appropriate status word; the glossary legend
  defines only `alpha constraint`. Preferred answer: re-tag the
  survivor(s) as plain current-behavior constraints with a deferral pointer
  (no new legend term), and drop `alpha constraint` from the legend once no
  entry uses it. Fallback: rename the legend term to a phase-neutral
  `constraint` and keep the tag. Resolve with the maintainer at Slice 4; the
  full inventory (`rg -n "alpha constraint" docs/GLOSSARY.md`) is taken at
  execution time, not trusted from this spec's snapshot.
- **`Development Status` classifier step**: `4 - Beta` is proposed
  (Decision 4); the maintainer may prefer to hold the current `3 - Alpha`
  one more cycle. Preferred answer: `4 - Beta` — the version number and the
  README will both say beta, and the classifier should not contradict them.
  Fallback: keep `3 - Alpha` until the next cut.
- **Upstream drift during alpha**: features either upstream shipped after
  the pinned audit revisions are not alpha debt (Decision 6) — but Slice 1 should note any
  obvious new upstream surface it trips over as candidate `BACKLOG.md`
  rows, without letting that grow into a re-audit.

## Out of scope (explicitly tracked elsewhere)

- The remaining alpha work — parity-gap
  closure (052), the debug extraction (053, [`spec-053`][spec-053]), the
  `get_queryset` relation info (054), the boundary/DRY squeeze (055,
  [`spec-055`][spec-055]), the conversion
  registry (056), federation (057), the doc-debt discharge (058), the
  fetch-strategy and mutation write-pipeline owning specs (080, 081), and the
  spec-archive script (082); this card gates
  on them and absorbs none of their scope.
- The beta feature line: graph substrate + [`FieldSet`][glossary-fieldset]
  (`0.1.1`),
  [`Meta.search_fields`][glossary-metasearch_fields] + Postgres full-text
  primitives (`0.1.2`), the aggregation subsystem
  ([`AggregateSet`][glossary-aggregateset]) + mutation idempotency
  (`0.1.3`), redaction tier + stable enum naming (`0.1.4`),
  fakeshop activation + Layer-3 HTTP tests
  (`0.1.5`), structural templates + optimizer explain mode (`0.1.6`), the
  filter-key namespace (`0.1.7`),
  and migration guides + the adversarial suite (`0.1.8`).
- The API freeze and stable cut-over — `TODO-STABLE-076-1.0.0`.
- The [Cross-subsystem invariants][glossary-cross-subsystem-invariants]
  (`1.0.0`-scoped) — the beta docs keep pointing at them; this card does not
  claim them.

## Definition of done

- [ ] Every other Alpha card is `DONE` — the card body's
      `DONE-013-0.0.4` … `DONE-044-0.0.14` range (plus `DONE-024-0.0.7` and
      `DONE-045-0.0.14`) and the 0.0.14-line security cards
      `DONE-046-0.0.14` … `DONE-049-0.0.14` verified, AND cards `050` and `051` (`0.0.15`),
      `052`–`055` (`0.0.16`),
      `056`–`057` (`0.0.17`), and `058` and `080`–`082` (`0.0.18`) shipped (Decision 2).
- [ ] The parity artifact pins both upstream revisions and assigns a stable
      ID to every source finding; the one-to-one disposition ledger marks
      each `DONE`, `deferred`-with-reason, or `rejected`-with-decision, with
      zero unjoined or undispositioned rows (Decision 6).
- [ ] Full-matrix CI run green across every supported
      `(Python, Django, Strawberry)` row including the sharded variants, and
      `postgres.yml` green, both on the commit to be tagged;
      floor and ceiling isolated-venv spot runs green; package coverage at
      100% (`fail_under = 100`).
- [ ] The board's release-readiness checklist discharged item by item; no
      stale skipped tests referring to shipped slices.
- [ ] Doc truthfulness pass complete: `README.md`, `docs/README.md`, `CONTRIBUTING.md`,
      `docs/GLOSSARY.md`, `docs/TREE.md` match the actual shipped surface; shipped/planned
      markers correct.
- [ ] Milestone chores landed: `alpha constraint` tags dispositioned in the
      glossary DB + re-rendered; `## Progress to 1.0.0` advanced via the
      kanban DB + regen; alpha-status prose flipped to beta in `README.md`
      and the GLOSSARY, with the `GOAL.md` / `TODAY.md` / `CHANGELOG.md`
      Versioning milestone references swept; trove classifier moved from
      `3 - Alpha` to `4 - Beta` (Decision 4).
- [ ] `CHANGELOG.md` has one dated `## [0.1.0] - YYYY-MM-DD` entry
      with the release summary, the parity statement's three carve-outs, and
      cumulative Added / Changed / Fixed / Removed sections covering the
      shipped alpha line, wire breaks called out (Decision 7).
- [ ] Version triplet verified at `0.1.0`:
      `django_strawberry_framework/__init__.py::__version__` and the GLOSSARY
      package-version row, with `tests/base/test_init.py::test_version` passing.
- [ ] Release tag `v0.1.0` pushed by the maintainer and the `publish.yml`
      upload approved on the `pypi` environment (Decision 8); post-publish
      isolated-venv smoke green (clean import with no extras,
      `__version__ == "0.1.0"`).
- [ ] Card flipped Done, `KANBAN.md` / `KANBAN.html` regenerated from the
      DB, `import_spec_terms` green against this spec.

<!-- LINK DEFINITIONS -->

<!-- Root -->
[agents]: ../../AGENTS.md
[contributing]: ../../CONTRIBUTING.md
[start]: ../../START.md

<!-- docs/ -->
[glossary]: ../GLOSSARY.md
[glossary-aggregateset]: ../GLOSSARY.md#aggregateset
[glossary-apply_cascade_permissions]: ../GLOSSARY.md#apply_cascade_permissions
[glossary-auth-mutations]: ../GLOSSARY.md#auth-mutations
[glossary-bigint-scalar]: ../GLOSSARY.md#bigint-scalar
[glossary-configurationerror]: ../GLOSSARY.md#configurationerror
[glossary-cookbook-parity]: ../GLOSSARY.md#cookbook-parity
[glossary-cross-subsystem-invariants]: ../GLOSSARY.md#cross-subsystem-invariants
[glossary-debug-toolbar-middleware]: ../GLOSSARY.md#debug-toolbar-middleware
[glossary-djangoconnectionfield]: ../GLOSSARY.md#djangoconnectionfield
[glossary-djangodebugextension]: ../GLOSSARY.md#djangodebugextension
[glossary-djangofiletype]: ../GLOSSARY.md#djangofiletype
[glossary-djangoformmutation]: ../GLOSSARY.md#djangoformmutation
[glossary-djangographqlprotocolrouter]: ../GLOSSARY.md#djangographqlprotocolrouter
[glossary-djangoimagetype]: ../GLOSSARY.md#djangoimagetype
[glossary-djangolistfield]: ../GLOSSARY.md#djangolistfield
[glossary-djangomodelformmutation]: ../GLOSSARY.md#djangomodelformmutation
[glossary-djangomutation]: ../GLOSSARY.md#djangomutation
[glossary-djangonodefield]: ../GLOSSARY.md#djangonodefield
[glossary-djangonodesfield]: ../GLOSSARY.md#djangonodesfield
[glossary-djangooptimizerextension]: ../GLOSSARY.md#djangooptimizerextension
[glossary-djangotype]: ../GLOSSARY.md#djangotype
[glossary-fielderror-envelope]: ../GLOSSARY.md#fielderror-envelope
[glossary-fieldset]: ../GLOSSARY.md#fieldset
[glossary-filterset]: ../GLOSSARY.md#filterset
[glossary-finalize_django_types]: ../GLOSSARY.md#finalize_django_types
[glossary-graphqltestcase]: ../GLOSSARY.md#graphqltestcase
[glossary-hard-dependency]: ../GLOSSARY.md#hard-dependency
[glossary-joint-version-cut]: ../GLOSSARY.md#joint-version-cut
[glossary-live-first-coverage-mandate]: ../GLOSSARY.md#live-first-coverage-mandate
[glossary-metaaggregate_class]: ../GLOSSARY.md#metaaggregate_class
[glossary-metachoice_enum_names]: ../GLOSSARY.md#metachoice_enum_names
[glossary-metafields_class]: ../GLOSSARY.md#metafields_class
[glossary-metasearch_fields]: ../GLOSSARY.md#metasearch_fields
[glossary-orderset]: ../GLOSSARY.md#orderset
[glossary-plan-cache]: ../GLOSSARY.md#plan-cache
[glossary-relay-node-integration]: ../GLOSSARY.md#relay-node-integration
[glossary-require_optional_module]: ../GLOSSARY.md#require_optional_module
[glossary-response-extensions-debug-middleware]: ../GLOSSARY.md#response-extensions-debug-middleware
[glossary-schema-audit]: ../GLOSSARY.md#schema-audit
[glossary-sealed-execution-queryset]: ../GLOSSARY.md#sealed-execution-queryset
[glossary-serializermutation]: ../GLOSSARY.md#serializermutation
[glossary-single-upstream-parity]: ../GLOSSARY.md#single-upstream-parity
[glossary-soft-dependency]: ../GLOSSARY.md#soft-dependency
[glossary-strictness-mode]: ../GLOSSARY.md#strictness-mode
[glossary-testclient]: ../GLOSSARY.md#testclient
[glossary-upload-scalar]: ../GLOSSARY.md#upload-scalar
[glossary-visibility-boundary]: ../GLOSSARY.md#visibility-boundary

<!-- docs/SPECS/ -->
[spec-053]: spec-053-debug_extraction-0_0_16.md
[spec-055]: spec-055-boundary_dry_squeeze-0_0_16.md

<!-- docs/builder/ -->

<!-- django_strawberry_framework/ -->

<!-- tests/ -->

<!-- examples/ -->

<!-- scripts/ -->

<!-- .venv/ -->

<!-- External -->
