# Spec: Extract `DjangoDebugExtension` into the standalone `django-strawberry-debug` package — the framework keeps a `[debug]` extra and a guarded re-export

Planned for `0.0.16` (card `TODO-ALPHA-053-0.0.16`); **this card shares the
`0.0.16` line with three others (`052` parity-gap closure, `054` the `get_queryset` relation info, and the
boundary+DRY card `055`, which lands last and owns the version bump)**
([Decision 7](#decision-7--joint-0016-cut--card-055-owns-the-version-bump)).
This card moves the
[`DjangoDebugExtension`][glossary-djangodebugextension] — the
[response-extensions debug middleware][glossary-response-extensions-debug-middleware]
shipped by card `044` — out of this distribution and into a **brand-new
standalone package, `django-strawberry-debug`**, published from its own
repository. The framework keeps two things: a
`pip install django-strawberry-framework[debug]` packaging extra that pins
the new package, and a [soft-dependency][glossary-soft-dependency]-guarded
re-export in `extensions/__init__.py` so the shipped import path
`from django_strawberry_framework.extensions import DjangoDebugExtension`
keeps working byte-for-byte.

Why extraction is right **here** when the package-split investigation
(card `055`, the boundary+DRY card) rejected splitting the optimizer: the
verdicts flow from the same evidence standard, applied to opposite facts.
The optimizer is bidirectionally fused to the type system; the debug
extension imports stdlib + Django + graphql-core + `typing_extensions`
**plus a small set of package symbols (the root `logger`,
`conf.django_setting`, `exceptions.ConfigurationError`, the
`utils/introspection.py` and `utils/_narrowing.py` reads, and the
per-operation binding base in `extensions/operation_state.py`)**, no package module but the
`extensions/__init__.py` re-export imports it back, and it works against ANY
`strawberry-graphql` + Django schema — no
`DjangoType`, no registry, no optimizer required. It is the one part of the
codebase with a genuine standalone audience, and the maintainer's sequencing
decision places this card **before** the DRY card so the extraction shrinks
that card's surface (`DjangoDebugExtension` becomes the directory's first
soft-dependency member, a guarded lazy name, before the import-linter contracts are written;
`error_policy` and `resource_policy` stay hard root dependencies).

Status: **PLANNED — no slice built yet.**
Three slices: Slice 1 (**the new package**: repo scaffold, verbatim code
move except the package-import seams, self-contained
test harness, CI, publish
`0.1.0`), Slice 2 (**the framework seam**: delete `extensions/debug.py` and
its package-tier suite, add the guarded lazy re-export beside
`extensions/__init__.py`'s eager hard-dep re-exports, add the `[debug]`
extra, re-shape the live tier), Slice 3
(**docs fold-in + card wrap** — the version cut is not this card's).

Permission caveat: `AGENTS.md` prohibits `CHANGELOG.md` edits without
explicit permission; this spec grants no such permission at any slice. The
`0.0.16` release entry belongs to card `055`'s joint cut
([Decision 7](#decision-7--joint-0016-cut--card-055-owns-the-version-bump)).

---

## Key glossary references

Terms this spec relies on (statuses per [`docs/GLOSSARY.md`][glossary]):

- [`DjangoDebugExtension`][glossary-djangodebugextension],
  [Response-extensions debug middleware][glossary-response-extensions-debug-middleware],
  [Debug SQL row][glossary-debug-sql-row],
  [Debug exception row][glossary-debug-exception-row] — the feature and wire
  contract that move, unchanged, to the new package.
- [Django debug-cursor capture][glossary-django-debug-cursor-capture],
  [Async SQL-capture boundary][glossary-async-sql-capture-boundary],
  [Per-operation extension isolation][glossary-per-operation-extension-isolation],
  [Strawberry extension lifecycle][glossary-strawberry-extension-lifecycle] —
  the mechanism contracts the new package's README and tests carry forward.
- [Developer-only debug posture][glossary-developer-only-debug-posture] —
  the security posture the new package's README must restate verbatim.
- [Debug-toolbar middleware][glossary-debug-toolbar-middleware] — the
  server-side sibling that STAYS in this package (it wraps this package's
  GraphQL view plumbing; it is not generic).
- [Soft dependency][glossary-soft-dependency],
  [Hard dependency][glossary-hard-dependency],
  [`require_optional_module`][glossary-require_optional_module],
  [PEP 562 lazy export][glossary-pep-562-lazy-export] — the seam shape
  `extensions/__init__.py` adopts.
- [Probe URLconf][glossary-probe-urlconf] — the live-tier scaffold Slice 2
  slims to a single re-export proof.
- [`TestClient`][glossary-testclient] — drives the remaining live-tier test.
- [Graphene debug migration][glossary-graphene-debug-migration] — the parity
  story, which now points migrants at the extra instead of a bundled module.
- [Joint version cut][glossary-joint-version-cut],
  [Live-first coverage mandate][glossary-live-first-coverage-mandate] — the
  release and test disciplines Slices 2–3 follow.
- [`DjangoOptimizerExtension`][glossary-djangooptimizerextension] — the
  composability partner; the both-extensions-on-one-schema proof moves to
  the framework's remaining live test.

## Slice checklist

Each top-level item maps to one commit / PR (Slice 1's commits land in the
new repository; Slices 2–3 land here).

- [ ] **Slice 1 — `django-strawberry-debug` exists and is published**
  - [ ] First, in this repository: `schema.py::DjangoSchema.create_extensions_runner`
        accepts any extension that offers the operation-state contract, and
        `extensions/operation_state.py::_OperationBoundExtension` becomes one
        user of it ([Risks](#risks-and-open-questions)). `0.1.0` of the new
        package waits for it.
  - [ ] New repository (`unaxy/django-strawberry-debug`): `pyproject.toml`
        (name `django-strawberry-debug`, version `0.1.0`, deps
        `Django>=5.2.20` + `strawberry-graphql>=0.316.0` with the
        per-operation-isolation part of the framework's floor comment; **no
        dependency on `django-strawberry-framework`**), MIT license, `src/`
        layout (`django_strawberry_debug/__init__.py` re-exporting
        `DjangoDebugExtension`), README ported from spec-044's user-facing
        API: opt-in shape, wire contract tables, security caveats, the
        graphene wire-name narrowing table, the async boundary.
  - [ ] `debug.py` moved **verbatim** except its package-import seams
        ([Decision 3](#decision-3--the-package-import-seams-are-the-only-code-changes)).
  - [ ] `tests/test_debug.py` moved with a self-contained harness (minimal
        `settings` + models; no fakeshop) — same assertions, new fixtures
        ([Decision 5](#decision-5--test-relocation-package-tier-moves-live-tier-shrinks-to-the-seam)).
  - [ ] CI: lint + test matrix (py3.10–3.14 × supported Django/Strawberry
        floors), publish workflow; `0.1.0` on PyPI.
- [ ] **Slice 2 — the framework seam**
  - [ ] Delete `django_strawberry_framework/extensions/debug.py` and
        `tests/extensions/test_debug.py`; sweep all four test trees for
        orphan imports. Known consumers beyond the deleted suite:
        `examples/fakeshop/test_query/test_error_policy_api.py` (the
        error-policy composability row — stays, see Decision 5) and
        `examples/fakeshop/test_query/test_multi_db.py` (the per-alias
        SQL-capture proof — stays, see Decision 5); both import through the
        package path the guarded seam keeps.
  - [ ] Add to `extensions/__init__.py` — beside its eager re-exports of
        the two hard-dependency extensions — the
        [`require_optional_module`][glossary-require_optional_module]-guarded
        [PEP 562 lazy export][glossary-pep-562-lazy-export] of
        `DjangoDebugExtension` from `django_strawberry_debug`
        ([Decision 4](#decision-4--the-framework-seam-debug-extra--guarded-re-export)).
  - [ ] `[project.optional-dependencies] debug = ["django-strawberry-debug>=0.1.0"]`;
        dev group gains the same pin so the suite tests the present-path.
  - [ ] Absence test on the `sys.modules[name] = None` sentinel shape
        (`tests/_soft_dependency.py`); one live-tier re-export +
        optimizer-composability proof retained, with the bracket-release
        tests and the shared-entry test; the rest of
        `examples/fakeshop/test_query/test_debug_extension_api.py` and its
        [probe URLconf][glossary-probe-urlconf] scaffold retire with the
        moved suite ([Decision 5](#decision-5--test-relocation-package-tier-moves-live-tier-shrinks-to-the-seam)).
  - [ ] Coverage gate `fail_under = 100` re-verified after the deletion.
- [ ] **Slice 3 — Docs fold-in + card wrap**
  - [ ] GLOSSARY updates via the glossary DB + re-render (never hand-edit):
        `DjangoDebugExtension`-family entries point at the new package +
        extra; `README.md` feature list and install section likewise;
        `docs/TREE.md` regen.
        [`spec-044`][spec-044] and every other spec describing
        `extensions/debug.py` are rewritten to the seam and the new package
        in the same change.
  - [ ] The version triplet and the `CHANGELOG.md` entry are **not** touched
        here: the triplet already reads `0.0.16`, and the release notes ride
        card `055`'s joint `0.0.16` cut
        ([Decision 7](#decision-7--joint-0016-cut--card-055-owns-the-version-bump)).
        Glossary status flips for this card's surface, and the release-status
        doc moves, stay deferred to that cut; the `README.md` edits above are
        the extraction's own install/feature wording, not release status.
  - [ ] Card flip to Done + `KANBAN.md`/`KANBAN.html` regeneration from the
        DB; `import_spec_terms` run.

## Problem statement

Card `044` built the package's in-response debug surface as
`extensions/debug.py`, held to the
[developer-only debug posture][glossary-developer-only-debug-posture], plus
a package-tier suite and a live tier riding a dedicated
[probe URLconf][glossary-probe-urlconf]. Three facts hold about it: **no
package module but the `extensions/__init__.py` re-export imports it back**
(it is deliberately absent from the root `__all__`); **fakeshop deliberately does not enable it**; and — unlike every
other subsystem — **it imports little from the package**: the root
`logger`, `conf.django_setting`, `exceptions.ConfigurationError`, the
`utils/introspection.py` and `utils/_narrowing.py` reads, and
the per-operation binding base (`OperationState`, `_OperationBoundExtension`) from
`extensions/operation_state.py`. It is a low-coupling
leaf with a genuine standalone audience: any `strawberry-graphql` + Django
project can use it, framework or not. Carrying it inside this distribution
buys the framework's users nothing they wouldn't get from an extra, while
costing this package weight the maintainer is actively trying to shed. Extraction — rejected for the optimizer on coupling
evidence — is exactly right for this module, on the same evidence standard.

## Current state

- `django_strawberry_framework/extensions/` contains five files: `debug.py`
  (the extension), `error_policy.py` and `resource_policy.py` (the two
  security extensions — **hard dependencies**, imported eagerly by the
  package root and `schema.py`), `operation_state.py` (the per-operation
  binding base `_OperationBoundExtension` that the debug, error-policy,
  resource-policy and optimizer extensions all derive from), and
  `__init__.py` (an eager re-export of the three extensions whose docstring
  pins the "not part of the default recipe" posture for `debug` and the
  root-exported posture for the other two).
- `debug.py`'s imports: `sys`, `threading`, `traceback`, `contextlib`,
  `dataclasses`, `itertools`, `typing`,
  `django.db.connections`, `graphql`, `typing_extensions.override`,
  `from django_strawberry_framework import logger`,
  `from django_strawberry_framework.conf import django_setting` (the
  fail-closed `DEBUG` gate),
  `from django_strawberry_framework.exceptions import ConfigurationError`,
  `from django_strawberry_framework.utils import introspection`,
  `from django_strawberry_framework.utils._narrowing import list_of, read_attr`,
  and `from .operation_state import OperationState, _OperationBoundExtension`
  (`collections.abc`, the backend wrapper and Strawberry's `ExecutionContext`
  only under `TYPE_CHECKING`).
  No registry, no `DjangoType`, no optimizer.
- Tests: `tests/extensions/test_debug.py` (package tier) and
  `examples/fakeshop/test_query/test_debug_extension_api.py` (live tier
  over the probe URLconf, driven by
  [`TestClient`][glossary-testclient]). Further consumers outside those two:
  `examples/fakeshop/test_query/test_error_policy_api.py` (the error-policy
  composability row) and `examples/fakeshop/test_query/test_multi_db.py`
  (the per-alias SQL-capture proof), both importing through
  `django_strawberry_framework.extensions`.
- The `strawberry-graphql>=0.328.0` floor lives in `[project].dependencies`;
  its comment names graphql-core 3.3's `Executor` (first in 0.328.0) as the
  reason and states that it includes the `first` + `before` page arithmetic
  `utils/connections.py::page_arguments` relies on (from 0.322.2) and
  spec-044 Decision 6's
  [per-operation extension isolation][glossary-per-operation-extension-isolation]
  (from 0.316.0).
- Card `DONE-044-0.0.14` shipped the extension in the `0.0.14`
  [joint version cut][glossary-joint-version-cut].
- The boundary+DRY card (`TODO-ALPHA-055-0.0.16`) is sequenced behind THIS
  card and writes its import-linter contract for `django_strawberry_debug` against
  the post-extraction tree. All four `0.0.16` cards ship as one
  release ([Decision 7](#decision-7--joint-0016-cut--card-055-owns-the-version-bump)).

## Goals

- `django-strawberry-debug 0.1.0` exists on PyPI: same class, same wire
  contract ([Debug SQL row][glossary-debug-sql-row] /
  [Debug exception row][glossary-debug-exception-row]), same
  [capture mechanism][glossary-django-debug-cursor-capture], same
  documented [async boundary][glossary-async-sql-capture-boundary] — usable
  by any Strawberry+Django project with no framework involvement.
- This package sheds `extensions/debug.py` and its package-tier suite
  while `pip install django-strawberry-framework[debug]`
  and the shipped import path both keep working — **zero breakage** for
  anything `0.0.14` shipped, except the star import (Edge cases).
- The [graphene debug migration][glossary-graphene-debug-migration] story
  survives intact: migrants install the extra instead of getting the module
  bundled.
- The DRY card inherits a smaller surface: `extensions/` gains its first
  soft-dependency member before its boundary contracts are authored (the
  two security extensions remain hard root dependencies).

## Non-goals

- **No behavior changes to the extension.** The wire contract, capture
  mechanics, posture, and error shapes move verbatim; the package-import
  seams are the only code changes
  ([Decision 3](#decision-3--the-package-import-seams-are-the-only-code-changes)).
- **No new capability.** No async SQL-capture work, no knobs, no redaction
  hooks — the spec-044 follow-on list transfers to the new repo's issue
  tracker, not this card.
- **No floor changes.** The `strawberry-graphql>=0.328.0` floor STAYS in
  this package's `[project].dependencies`
  ([Decision 6](#decision-6--the-strawberry-floor-stays-in-the-framework)).
- **No deprecation machinery.** The guarded re-export preserves the only
  import path `0.0.14` shipped; there is nothing to deprecate at 0.0.x.
- **The [Debug-toolbar middleware][glossary-debug-toolbar-middleware] does
  not move.** It wraps this package's GraphQL view plumbing and is not
  generic; it stays exactly where card `042` shipped it.
- **No uv-workspace / monorepo arrangement.** Maintainer-selected: a
  brand-new standalone repository.

## Borrowing posture

- The new package borrows FROM this package: `debug.py` and its suite move
  verbatim (authorship continuity; the spec-044 decisions remain the design
  record and the new README cites them by content, not by link).
- The seam shape is borrowed from this package's own `routers.py` and
  package-root discipline: import-time innocence, a
  [`require_optional_module`][glossary-require_optional_module] guard with
  an install hint naming the extra, and the
  [PEP 562 lazy export][glossary-pep-562-lazy-export] pattern already used
  where a subpackage must not import its soft dependency eagerly.
- Nothing is borrowed from graphene-django beyond what `debug.py` already
  embodies; the new README carries spec-044's wire-name narrowing table so
  the [graphene debug migration][glossary-graphene-debug-migration] contract
  stays documented next to the code that honors it.

## User-facing API

New (this package):

```
pip install django-strawberry-framework[debug]
```

The first import is the one `0.0.14` documented and the second is new; both
work when the extra — or the new package directly — is installed:

```python
from django_strawberry_framework.extensions import DjangoDebugExtension
# or, framework-independent:
from django_strawberry_debug import DjangoDebugExtension

schema = strawberry.Schema(query=Query, extensions=[DjangoDebugExtension])
```

Absence behavior (extra not installed): importing the name raises the
standard [`require_optional_module`][glossary-require_optional_module]
error naming the module and the install hint
(`pip install django-strawberry-framework[debug]`), the same shape every
other soft-dependency seam ships.

## Architectural decisions

### Decision 1 — Extraction, not the in-tree leaf: the split test applied to opposite facts

**Decision**: `DjangoDebugExtension` leaves this distribution for a
standalone package.

**Evidence** (the same standard that rejected the optimizer split): (a) the
import surface is stdlib + Django + graphql-core + `typing_extensions` +
a small set of package symbols (the root `logger`,
`conf.django_setting`, `exceptions.ConfigurationError`, the
`utils/introspection.py` and `utils/_narrowing.py` reads, and the
`extensions/operation_state.py` binding base) —
no type-system contract, no registry, no optimizer; (b)
reverse coupling is zero for the module — no package module but the
`extensions/__init__.py` re-export imports `extensions/debug.py` (the directory as a whole is NOT a leaf:
the root and `schema.py` import the two security extensions); (c) the
standalone audience is real: the feature answers "what SQL did this
operation run" for ANY Strawberry+Django schema, and neither
graphene-parity nor framework machinery is needed to use it; (d) the
maintainer's fatigue is per-distribution weight, and this is the only
module where extraction sheds weight without cutting a live seam.

**Alternative rejected**: keeping it as the in-tree leaf — it achieves isolation but not
weight-shedding, and the maintainer's directive is to shed.

### Decision 2 — The name is `django-strawberry-debug`; earned by generality

**Decision**: PyPI name `django-strawberry-debug`, import package
`django_strawberry_debug`.

**Rationale**: the maintainer's naming rule for the extraction — the
generic `django-strawberry-*` family name only if the package works beyond
this framework; `django-strawberry-framework-debug` if proprietary. The
import-surface proof in Decision 1 settles it: the extension is verified
framework-independent, so the generic name is earned. The name deliberately
mirrors this package's family prefix (it is the maintainer's package, not a
`strawberry-graphql-django` ecosystem artifact).

### Decision 3 — The package-import seams are the only code changes

**Decision**: `debug.py` moves verbatim except its package imports:
`from django_strawberry_framework import logger` becomes a module-level
`logger = logging.getLogger("django_strawberry_debug")`, and
`from django_strawberry_framework.exceptions import ConfigurationError` plus
`utils/introspection.py::describe` (the non-bool `allow_unsafe_production` refusal
path), `conf.py::django_setting` and the `utils/_narrowing.py` reads (`list_of`,
`read_attr`) are replaced by package-local equivalents — the new package cannot depend on the framework,
so it vendors a minimal configuration-error class and value describer of
its own. The moved suite's `pytest.raises(ConfigurationError, ...)`
assertion retargets to the vendored class, and its logger-identity
assertions (`record.name == "django_strawberry_framework"`, in both the
package tier and the live tier) retarget to the new namespace. The remaining
coupling, `OperationState` / `_OperationBoundExtension` (whose module imports the
root `logger`, `exceptions.py`, `utils/introspection.py`, `utils/execution_mode.py`
and `utils/typing.py`), is the per-operation isolation every framework extension
shares; how the new package carries it is open
([Risks](#risks-and-open-questions)).

**Rationale**: near-byte-level continuity is the cheapest correctness
argument —
the package-tier suite moves with the code, and every assertion that passes
over the moved pair proves the move changed nothing. Any refactor beyond
the package-import seams would forfeit that proof and
belongs (if ever) to the new
repo's own lifecycle. The exceptions seam is a real, named behavior delta:
the refusal on a non-bool `allow_unsafe_production` raises the vendored
class in the new package, not the framework's `ConfigurationError`.

### Decision 4 — The framework seam: `[debug]` extra + guarded re-export

**Decision**: `extensions/__init__.py` keeps its eager re-exports of the
two hard-dependency security extensions and replaces only the eager
`DjangoDebugExtension` re-export with the soft-dependency shape: a
[PEP 562 lazy export][glossary-pep-562-lazy-export] `__getattr__` that
resolves `DjangoDebugExtension` through
[`require_optional_module`][glossary-require_optional_module]`("django_strawberry_debug", ...)`
with an install hint naming the `[debug]` extra. The extra pins
`django-strawberry-debug>=0.1.0`.

**Rationale**: the `0.0.14` release documented exactly one import path for
the extension; preserving it byte-for-byte makes the extraction invisible
to consumers who install the extra. The lazy shape (not an eager
try/except) keeps `import django_strawberry_framework.extensions`
innocent when the soft dependency is absent — the same discipline as
`routers.py` and the package root's DRF names.

**Alternatives rejected**: extra-only with the import path dropped
(gratuitous breakage of a shipped path); pure removal with a README
pointer (loses the [graphene debug migration][glossary-graphene-debug-migration]
one-liner and the discoverability of the extra).

**Note on the DRY card**: this card adds only the `debug` extra. The DRY
card's WP-A extras (`drf`, `channels`, `keyset-encryption`,
`debug-toolbar`) land later and inherit the established pattern; its
import-linter contract forbids core an import of `django_strawberry_debug` —
the directory itself stays a hard root dependency through the two
security extensions.

### Decision 5 — Test relocation: package tier moves, live tier shrinks to the seam

**Decision**: `tests/extensions/test_debug.py` moves to the new repository
with a self-contained harness (minimal Django settings + throwaway models —
no fakeshop). In this package, the debug behavior tests are **not**
replaced: what remains is (a) a soft-dep absence test on the
`sys.modules["django_strawberry_debug"] = None` sentinel shape shared via
`tests/_soft_dependency.py`, and (b) ONE live-tier test in
`examples/fakeshop/test_query/` proving the re-export path end-to-end with
the extra installed — a request over a [probe URLconf][glossary-probe-urlconf]
schema carrying `DjangoDebugExtension` (imported through
`django_strawberry_framework.extensions`) alongside
[`DjangoOptimizerExtension`][glossary-djangooptimizerextension], asserting
the `debug` key arrives and the composability contract holds. The rest of
`test_debug_extension_api.py` retires with the moved suite, except its
bracket-release tests and its shared-entry test: they stay here and run through
the re-export, because what they prove is `DjangoSchema`'s guarantee
([Risks](#risks-and-open-questions)).
Consumers outside that file are dispositioned separately:
`examples/fakeshop/test_query/test_multi_db.py`'s per-alias SQL-capture
proof **stays** (it proves the framework's multi-database aliasing, not the
extension — its fixture imports through the package path the guarded seam
keeps), and `examples/fakeshop/test_query/test_error_policy_api.py`'s
composability row **stays** (it proves the framework's error masking beside a
debug factory, and it imports through the same package path).

**Rationale**: the behavior is now the new package's contract to test; this
package's contract is the seam. Keeping behavior stand-ins here would
violate the retire-the-stand-in discipline the
[live-first coverage mandate][glossary-live-first-coverage-mandate] already
enforces. Coverage: `fail_under = 100` is re-verified after the deletion —
the changed `extensions/__init__.py` is fully covered by the absence
sentinel test plus the present-path live test (the dev group installs the
new package, so the present path runs in CI).

### Decision 6 — The strawberry floor stays in the framework

**Decision**: `strawberry-graphql>=0.328.0` remains in this package's
`[project].dependencies`. The new package declares
`>=0.316.0` independently.

**Rationale**: the `0.316.0` part of the floor is
[per-operation extension isolation][glossary-per-operation-extension-isolation]
(spec-044 Decision 6) — a release-wide engine-lifecycle correctness property
affecting every consumer schema **whether or not any debug extension is
enabled** (earlier releases share extension instances and engine-owned
execution contexts across concurrent sync requests). It was never
debug-only; it does not travel with the feature. The rest of the floor is the
framework's own: the connection page arithmetic (from 0.322.2) and the
graphql-core 3.3 `Executor` (from 0.328.0), which the debug extension does
not use.

### Decision 7 — Joint `0.0.16` cut — card `055` owns the version bump

This card shares `0.0.16` with cards `052` (parity-gap closure), `054` (the `get_queryset` relation info), and the
boundary+DRY card `TODO-ALPHA-055-0.0.16`
([`spec-055`][spec-055]), so the line is a
[joint version cut][glossary-joint-version-cut] and **no slice of this spec
moves version state**. Under that rule the last card to land owns the bump,
and the ordering is fixed rather than incidental: card `055` declares a
dependency on this card and writes its import-linter contracts against the
post-extraction tree, so `055` is necessarily last. The version triplet
(`django_strawberry_framework/__init__.py::__version__`,
the GLOSSARY package-version row, and `tests/base/test_init.py::test_version`,
which compares the installed metadata with `__version__`) already stands at
`0.0.16` for the open development line; card `055`'s Slice 5 carries the
release-status doc moves, the glossary status flips, and the `CHANGELOG.md`
release notes — for every card on the line.

**Rejected:** a separate patch cut per card, so each ships alone. It buys
nothing: the cards land back-to-back, the extraction is invisible to
consumers
who never installed the extension, and a maintainability card is not a
release event. One cut for the line is fewer release-status passes over the
same docs.

### Decision 8 — TODO anchors stage the unbuilt slices

Per the repo's staging discipline, when a slice is staged before it is
built, the staging change will place
`TODO(spec-053 Slice N)` source anchors at the sites it will change
(`extensions/__init__.py`, `extensions/debug.py`, and `pyproject.toml`,
which has no `[project.optional-dependencies]` block — the `[debug]`
extra is its first member), removed in the change that ships the slice.
None are placed (Status: PLANNED). This card places **no** anchor on a
version-triplet site — those belong to
card `055`'s joint cut (Decision 7).

## Implementation plan

| Slice | Where | Work | Est. delta (this repo) | Risk profile |
|---|---|---|---|---|
| 1 | new repo | scaffold + verbatim move + package-import seams + harness + CI + publish `0.1.0` | 0 (additive elsewhere) | LOW — verbatim move, proven suite |
| 2 | this repo | delete `debug.py` + package suite; guarded re-export; `[debug]` extra; absence + seam tests; probe slim | net deletion: the module, its package suite and most of the live suite | LOW-MED — coverage re-verify, orphan-import sweep |
| 3 | this repo | docs fold-in + card wrap (no version state) | docs only | mechanical breadth |

Sequencing inside the card is strict: Slice 2 must not land until Slice 1's
`0.1.0` is installable (the dev group and the `[debug]` extra both pin it);
"new package published" precedes "framework deletion".

## Helper-reuse obligations (DRY)

- The guard is [`require_optional_module`][glossary-require_optional_module]
  — no bespoke try/except import machinery.
- The absence test rides the shared `tests/_soft_dependency.py`
  None-sentinel helper — no new absence-simulation shape.
- The live-tier test drives HTTP via [`TestClient`][glossary-testclient] and
  reuses the existing probe-URLconf pattern rather than inventing a new
  harness.
- The new repo's harness is intentionally NOT shared with this repo — a
  cross-repo test dependency would recreate the coupling this card removes.

## Edge cases and constraints

- **Import-time innocence**: after Slice 2,
  `import django_strawberry_framework.extensions` must succeed with the
  soft dependency absent; only attribute access raises. The absence test
  pins this.
- **`__all__` and introspection**: the amended `__init__.py` leaves
  `DjangoDebugExtension` out of `__all__`, since a star import reads every name
  there and would fail without the extra, as spec-039 Decision 12 rules for the
  package root. The price is that `from ...extensions import *` no longer brings
  that class, with the extra installed too. A module `__dir__` lists it, so
  tooling sees the lazy name without importing the soft dependency (PEP 562
  defines that hook too; `routers.py` and the package root define `__getattr__`
  alone). `DjangoErrorPolicyExtension` and `DjangoResourcePolicyExtension` stay
  in `__all__`. Dropping either security extension from `__all__` would
  take a shipped name out of the subpackage's declared exports and its star
  import; the package root imports both classes from their own submodules.
- **Logger continuity**: the moved module logs under
  `"django_strawberry_debug"`, not the framework's logger namespace — the
  new README documents the logger name. The moved suite pins the OLD
  namespace (`record.name == "django_strawberry_framework"` in
  `tests/extensions/test_debug.py` and in the live tier, plus
  the `caplog.at_level` fixtures); every one retargets with the move
  (Decision 3).
- **Post-`044` growth**: the module carries more than card `044` shipped —
  it holds the fail-closed `settings.DEBUG` gate (spec-048 Decision 5) and
  the payload caps (spec-048 Decision 6), and its state lives on the
  per-operation binding base in `extensions/operation_state.py`. Slice 1's verbatim move copies the file
  **as it stands at execution**.
- **ASCII-only in `.py`**; trailing-comma layout; ruff format+check after
  every edit; `path::QualifiedName` doc references swept when
  `extensions/debug.py` disappears (GLOSSARY, TREE and the other specs, Slice 3).

## Test plan

- **New repo (Slice 1)**: the moved package-tier suite green on the
  self-contained harness across the CI matrix; the suite IS the proof the
  move preserved behavior ([Decision 3](#decision-3--the-package-import-seams-are-the-only-code-changes)).
- **This repo, before Slice 1 publishes**: over `DjangoSchema`, an extension that
  offers the two methods and does not derive from the framework's base, one entry
  shared by a nested operation, a refused document and a stream: each operation
  answers its own state, and every hook that was entered is torn down.
- **This repo (Slice 2)**:
  - absence: sentinel-shape test — attribute access raises the
    install-hint error; module import stays innocent.
  - presence (live tier): one request over the probe schema with both
    extensions; asserts the `debug` key, a
    [Debug SQL row][glossary-debug-sql-row] from the optimized plan, and
    the import path `django_strawberry_framework.extensions`. The bracket-release
    tests and the shared-entry test run through the re-export.
  - the full suite green under `fail_under = 100` after the deletion
    (run only in GitHub Actions, per `AGENTS.md`).
- **Extras**: an isolated-venv install (never the shared `.venv`) of
  `django-strawberry-framework[debug]` resolves the new package and the
  import path works.

## Doc updates

- Slice 1 (new repo): README (opt-in, wire contract, security caveats,
  graphene narrowing table, async boundary, logger name), CHANGELOG `0.1.0`.
- Slice 3 (this repo): `docs/GLOSSARY.md` via the glossary DB + re-render
  (the `DjangoDebugExtension` family entries point at the new package +
  extra), `README.md` (feature list + install), `docs/README.md`,
  `docs/TREE.md` regen (`extensions/` subtree shrinks by the moved module),
  `KANBAN.md`/`KANBAN.html` (DB + regen). Glossary status flips,
  `TODAY.md` and `CHANGELOG.md` ride card `055`'s cut (Decision 7).

## Risks and open questions

- **Operation-state coupling**: `DjangoDebugExtension` derives from
  `extensions/operation_state.py::_OperationBoundExtension`; that
  base is the per-operation isolation every framework extension shares, and
  `schema.py::DjangoSchema.create_extensions_runner` is the runner it binds
  through. The new package cannot import it, and neither a vendored base nor
  isolation re-derived against plain `strawberry.Schema` is enough alone: the
  runner recognises its own base class only, so on a `DjangoSchema` one shared
  entry would publish another operation's exception or lose its `debug` key. So
  the runner accepts any extension that offers two methods: one that builds an
  operation's state, and one that binds a state where the extension's hooks read
  it and returns the undo. The runner tears down every hook it entered, whatever
  the extension's class, so what a state holds needs no method to release it. The
  binding is a method of its own because the runner repeats it: at result
  collection, which can come after the hooks' teardown, and at every resume of a
  stream. An extension that offers only the first answers one operation with a
  nested operation's payload, or with no `debug` key. The methods are found by
  name on a consumer's object, so the names are distinctive and written in the
  glossary. The framework's own base is one user of that contract. The contract
  ships here before `0.1.0` of the new package is published. How the new package
  carries its half (a vendored base, or its own) stays Slice 1's choice.
- **Two-repo release choreography**: the framework's `[debug]` pin and the
  new package's version now move independently. Preferred answer: the pin
  stays a floor (`>=0.1.0`) and only rises when the framework's seam test
  actually needs a newer contract; no lockstep releases.
- **New-repo CI baseline**: the framework must not point at a package whose
  own CI is red. Slice 1's definition of done includes a green matrix
  before PyPI publish; Slice 2 is gated on the published artifact.
- **Cross-repo drift**: the wire contract now lives in two docs (the new
  README and this repo's glossary pointers). Preferred answer: the new
  README is authoritative; this repo's glossary entries describe the seam
  and link out, never restating row schemas.

## Out of scope (explicitly tracked elsewhere)

- The boundary+DRY card (`TODO-ALPHA-055-0.0.16`) — depends on this card;
  its contracts are written against the post-extraction tree, and it owns the
  joint `0.0.16` cut for the whole line (Decision 7).
- The spec-044 follow-on list (async SQL capture, knobs, redaction) — moves
  to the new repository's tracker.
- Extraction of any other module — `inspect_django_type` is
  **kept** (agent-facing diagnostic value); the
  [Debug-toolbar middleware][glossary-debug-toolbar-middleware] is
  framework-coupled and stays.

## Definition of done

- [ ] This repo, first: `DjangoSchema`'s runner takes the operation-state contract
      from an extension that does not derive from the framework's base, and the
      two method names are in the glossary.
- [ ] `django-strawberry-debug 0.1.0` on PyPI: verbatim-moved `debug.py`
      (package-import seams changed only), moved suite green on its
      own harness, CI matrix
      green, README carrying the posture + wire contract + async boundary.
- [ ] This repo: `extensions/debug.py` and `tests/extensions/test_debug.py`
      deleted; `extensions/__init__.py` carries the guarded lazy re-export
      beside its eager hard-dep re-exports;
      `[debug]` extra + dev-group pin added; absence sentinel test, one
      live seam/composability test, the bracket-release tests and the
      shared-entry test in place; probe scaffold slimmed; the
      multi-db SQL-capture proof and the live error-policy composability row
      green through the seam.
- [ ] `pip install django-strawberry-framework[debug]` resolves in an
      isolated venv and
      `from django_strawberry_framework.extensions import DjangoDebugExtension`
      works; with the extra absent, the import-innocence + install-hint
      contract holds.
- [ ] Full suite green under `fail_under = 100` after the deletion.
- [ ] Slice 3 shipped: GLOSSARY/README/TREE fold-in, card flipped Done,
      `KANBAN.md`/`KANBAN.html` regenerated from the DB, `import_spec_terms`
      green — with no version triplet, status flip, or `CHANGELOG.md` edit,
      all of which ride card `055`'s joint `0.0.16` cut (Decision 7).

<!-- LINK DEFINITIONS -->

<!-- Root -->

<!-- docs/ -->
[glossary]: ../GLOSSARY.md
[glossary-async-sql-capture-boundary]: ../GLOSSARY.md#async-sql-capture-boundary
[glossary-debug-exception-row]: ../GLOSSARY.md#debug-exception-row
[glossary-debug-sql-row]: ../GLOSSARY.md#debug-sql-row
[glossary-debug-toolbar-middleware]: ../GLOSSARY.md#debug-toolbar-middleware
[glossary-developer-only-debug-posture]: ../GLOSSARY.md#developer-only-debug-posture
[glossary-django-debug-cursor-capture]: ../GLOSSARY.md#django-debug-cursor-capture
[glossary-djangodebugextension]: ../GLOSSARY.md#djangodebugextension
[glossary-djangooptimizerextension]: ../GLOSSARY.md#djangooptimizerextension
[glossary-graphene-debug-migration]: ../GLOSSARY.md#graphene-debug-migration
[glossary-hard-dependency]: ../GLOSSARY.md#hard-dependency
[glossary-joint-version-cut]: ../GLOSSARY.md#joint-version-cut
[glossary-live-first-coverage-mandate]: ../GLOSSARY.md#live-first-coverage-mandate
[glossary-pep-562-lazy-export]: ../GLOSSARY.md#pep-562-lazy-export
[glossary-per-operation-extension-isolation]: ../GLOSSARY.md#per-operation-extension-isolation
[glossary-probe-urlconf]: ../GLOSSARY.md#probe-urlconf
[glossary-require_optional_module]: ../GLOSSARY.md#require_optional_module
[glossary-response-extensions-debug-middleware]: ../GLOSSARY.md#response-extensions-debug-middleware
[glossary-soft-dependency]: ../GLOSSARY.md#soft-dependency
[glossary-strawberry-extension-lifecycle]: ../GLOSSARY.md#strawberry-extension-lifecycle
[glossary-testclient]: ../GLOSSARY.md#testclient

<!-- docs/SPECS/ -->
[spec-044]: spec-044-debug_extension-0_0_14.md
[spec-055]: spec-055-boundary_dry_squeeze-0_0_16.md

<!-- docs/builder/ -->

<!-- django_strawberry_framework/ -->

<!-- tests/ -->

<!-- examples/ -->

<!-- scripts/ -->

<!-- .venv/ -->

<!-- External -->
