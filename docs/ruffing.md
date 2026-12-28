# Ruffing

The standing tracker for ruff, the project's linter and formatter. ruff checks and formats every tracked Python file,
as configured in `pyproject.toml` `[tool.ruff]`. This file records:

- what is on;
- where each rule is relaxed and why;
- why each code still carries `# noqa` comments;
- what is still to do.

Rules of the road:

- A rule family is selected whole. A site the rule is wrong about carries `# noqa: CODE - reason`.
- A folder the rule is wrong about gets a per-file ignore, with its reason in `pyproject.toml`.
- A rule is off only by design (see [Off by design](#off-by-design)).
- A count a commit can change is not written here: [Measuring](#measuring) has the command that prints it.
- `scripts/check_noqa_suppressions.py` (pre-commit and the CI lint job) holds every site to the generated ledger
  `scripts/noqa_suppressions.toml`: each code suppressed there by a `# noqa`, a `# ruff: ignore[...]` or a
  `# ruff: disable[...]` fence, and those with no reason (`bare`). A count may only fall; a new suppression, or a
  new one without a reason, fails. It also refuses every comment no count can hold: a file-level `# ruff: noqa`,
  `# flake8: noqa` or `# ruff: file-ignore[...]`, a blanket or malformed suppression, a rule's name in place of its
  code, and an `# isort:`, `# fmt:` or `# yapf:` comment that switches import sorting or the formatter off. And it
  refuses every way a file escapes ruff (an exclude, `lint.exclude`, a `format.exclude` beyond `*.md`, a nested ruff
  config, a tracked notebook) and the settings that make `ruff check` rewrite what it should report (`fix`,
  `fix-only`, `unsafe-fixes`).
- `scripts/_suppressions.py` is the one reader of those comments; `check_trailing_commas.py` and `typing_delta.py`
  use it too. A test runs each form through the locked ruff and fails if one ruff honours goes uncounted.
- The same script holds ruff's effective config to `scripts/ruff_config_suppressions.toml`, read from
  `ruff check --show-settings` so every spelling counts the same: each stable rule no file runs (unselected or
  ignored), and each rule a per-file ignore turns off, per glob, a prefix expanded to its codes. A new entry fails,
  and in CI a commit that adds one, even by moving a per-file ignore to a wider glob, needs the
  `Suppression-Growth-Approved:` trailer.
- No gate holds a preview rule or a rule's options (`max-*`, `builtins`, `task-tags`, ...): a change to one is judged
  in review of `pyproject.toml`. The package's own size limits are not there but in a script (next section).

## Status

- Every stable rule is on except those under [Off by design](#off-by-design).
- A preview rule is on only where `select` names its code (`preview` with `explicit-preview-rules`).
- Every suppression gives its reason. Each `# ruff: disable[...]` fence is an `ERA001` one around a TODO-anchored
  pseudo block or a quoted recipe.
- Each complexity ceiling in `pyproject.toml` is a ratchet at the worst function of the whole tree, mostly one in a
  script, a test or an example: none may exceed it, and lowering a ceiling lists the functions above it.
- The package has lower limits of its own: `PACKAGE_LIMITS` in `scripts/check_package_line_count.py`, run by
  pre-commit and the CI lint job. Each is the package's worst value. A limit only falls: a function over one is
  split, and a change that shrinks the worst function lowers the limit. A rule not listed there has its package
  maximum in `pyproject.toml` already.
- The limits sit in a script because ruff has no per-folder options and a nested ruff config is refused: it would
  move ruff's project root, so `rest_framework` would sort as first-party.

`uv run python scripts/check_noqa_suppressions.py` prints the totals, and `scripts/ruff_config_suppressions.toml`
lists each rule off and each per-file entry.

## Coverage by area

Every area runs every rule that is on except the per-file ignores listed for it.

| Area | Per-file ignores |
| --- | --- |
| Package (`django_strawberry_framework/`) | none |
| tests/ | its own list, plus `D102` / `D103` on `test_*.py` |
| examples/ | its own list, plus `D102` / `D103` on `test_*.py`, `D` / `DJ008` on migrations, `INP001` / `UP031` by folder |
| scripts/, docs/fleet/scripts/ | one shared list |
| Root (`conftest.py`, `line_count.py`, `docs/dry/export_dry_review.py`) | `T201`, `INP001` per file |

### `# noqa` by code

The codes most often suppressed, and why; [Measuring](#measuring) prints each one's count.

| Code | Why |
| --- | --- |
| `PLC0415` | a local import: an import cycle, an optional dependency (Channels, DRF, the Postgres driver), or a subsystem bound only when imported |
| `A002` | a `filter` / `id` parameter that is the GraphQL argument name or a public keyword |
| `FBT001` | Django's positional `execute_wrapper(..., many, ...)` |
| `BLE001` | deliberate containment: consumer code may raise anything, a boundary fails closed, cleanup must not mask the primary error |
| `N802` | PascalCase field factories (graphene-django parity), unittest vocabulary |
| `FBT003` | the bool is the value under test, or mirrors `execute_wrapper` |
| `S102` | `exec` of a literal program the test runs |
| `S610`, `S611` | the hostile `.extra()` / `RawSQL` member term is the input under test |
| `N815` | camelCase model fields the naming-collision tests need |
| `E501` | a `path::Symbol` citation wider than the limit on its own line |
| `DJ001` | NULL as fixture input |
| `ANN401` | an `Any` the package does not own, each with a basedpyright reason |

## Per-file ignores

Each row names where the ignore applies and the reason; [Measuring](#measuring) counts the sites one hides.

| Code | Where | Why |
| --- | --- | --- |
| `S101` | tests, examples | assert is the pytest idiom |
| `D102`, `D103` | `test_*.py` | the test name is the summary; most tests carry a contract docstring anyway |
| `RUF012` | tests, examples | `Meta.fields = [...]`, `permission_classes = [...]`, `Meta.ordering`: the consumer idiom, not a `ClassVar` |
| `PLR2004` | tests, examples, scripts | assertions and reports compare against literal expected values |
| `TC001` (examples), `TC002`, `TC003` | tests, examples | strawberry / `DjangoType` classes built inside functions, mostly without `from __future__ import annotations`; the fix would quote hundreds of annotations |
| `D401` | tests, examples | a test docstring states the contract declaratively |
| `TID253` | tests, examples | pytest-django sets up Django and the fakeshop `pythonpath` before collection |
| `DJ008` | tests, migrations | throwaway test models; a migration's `TYPE_CHECKING`-only row shapes |
| `D106` | tests, examples | every site is `class Meta:` |
| `N806` | tests | a class built by `type(...)` or a factory binds to a PascalCase local |
| `INP001` | scripts, examples by folder, `docs/dry/export_dry_review.py` | folders with no `__init__.py` by design: scripts/, fakeshop's top-level modules, `examples/fakeshop/tests/`, `test_query/` |
| `D100`, `D101`, `D103`, `D104`, `D205` | migrations | `makemigrations` writes them |
| `UP031` | `test_query/` | GraphQL text is all braces; `str.format` / f-strings would double them |
| `SLOT000` (both), `SLOT001` (tests) | tests, examples | hostile `str` / `tuple` subclasses model consumer values, which carry an instance `__dict__` |
| `S603`, `S607` | tests, scripts | a fixed argv of git, uv, ruff or `sys.executable` |
| `S105` (examples), `S106`, `S107` (tests) | tests, examples | fixture credentials and the example's dev `SECRET_KEY` |
| `T201` | scripts, `line_count.py`, `docs/dry/export_dry_review.py` | print is the CLI output |
| `PERF203`, `PERF401` | scripts | one-shot scripts are not a performance surface |

"scripts" is `scripts/` and `docs/fleet/scripts/`.

## Off by design

| Code | Why |
| --- | --- |
| `SLF001` | the package shares underscore names across its modules (basedpyright's `reportPrivateUsage` is off for the same reason) |
| `TRY003`, `EM101`, `EM102` | exception-message style only |
| `CPY001` | no copyright headers |
| `FIX002`, `TD003` | a TODO is the `TODO(spec-NNN slice N): ...` anchor, which names a spec or backlog entry, not an issue link; the rest of `TD` and `FIX` is on |
| `D203`, `D213` | the opposites of `D211` / `D212`, which the Google convention selects |

## Config settings

- `logger-objects`: the package logger, so `BLE001` and `LOG` see a handler that logs.
- `flake8-boolean-trap.extend-allowed-calls`: `utils/_narrowing.py::read_attr`, which is `getattr` typed `object`.
- `flake8-import-conventions.aliases`: ruff's default map minus `datetime = dt`.
- `flake8-tidy-imports`:
  - `ban-relative-imports = "parents"`: siblings stay relative.
  - `banned-module-level-imports`: the fakeshop top-level modules, so the package can never import the example
    project.
- `flake8-type-checking`: `quote-annotations`, `runtime-evaluated-decorators` / `-base-classes` (the Strawberry
  decorators and `DjangoType`), and `exempt-modules` (`strawberry`, since a resolver's `Info` is read from its
  annotation at schema build).
- `pep8-naming.classmethod-decorators`: Django's `classonlymethod`; `pep8-naming.ignore-names = []` exempts no name.
- `flake8-pytest-style.warns-require-match-for = ["*"]`: every `pytest.warns` names its text.
- `pylint.allow-dunder-method-names`: Django's `__acall__` and `inspect`'s `__signature__`; `max-statements-in-try`
  is a ratchet like the complexity ones.
- `preview` with `explicit-preview-rules`: a preview rule runs only when `select` names its exact code, so a ruff
  bump never turns one on unreviewed; `preview` also applies stable rules' preview behaviour (`F811` across a
  `TYPE_CHECKING` re-import, `S301` on a `pickle.loads` reference). `B043` and `FURB140` stay off: `del obj.attr`
  on a dynamic attribute and `itertools.starmap` both lose what basedpyright checks.
- `D400`, `D401`, `D404`, `D413` and `D204` / `D215` / `D406`-`D409` are selected by code: the Google convention
  drops them from a `D` prefix select.
- `D421` (preview): a property summary names the value ("The rows ...", "Whether ..."), a method's stays imperative
  (`D401`, which skips properties). It knows only the verbs fetch, get, retrieve, return and yield, so one that
  starts with another verb ("Resolve ...") is reworded in review; a noun it misreads ("Fetch plan of ...") takes an
  article. Both rules know `property` and `functools.cached_property`; Django's `cached_property` and
  `classproperty` would need `pydocstyle.property-decorators`.

## Files ruff skips

`ruff check --show-files` lists exactly the tracked Python files plus `pyproject.toml`;
`scripts/check_noqa_suppressions.py` fails if a tracked `.py` or `.pyi` drops out of it. The files it skips are:

- git-ignored scratch trees (`docs/shadow/`, `.venv/`, `.work/`), through `respect-gitignore`;
- `hunt-ws/` (`extend-exclude`), the untracked bug-hunt evidence copies, which a repo-wide `--fix` would otherwise
  rewrite.

`[tool.ruff.format]` excludes `*.md`, because fenced Python in Markdown is verbatim example content.

`force-exclude = true` applies every exclusion to paths named on the command line too. So `ruff format <paths>`
leaves a named `.md` or `hunt-ws/` file alone, and a `--check` naming only excluded paths checks nothing.

`scripts/check_trailing_commas.py` reads `extend-exclude` at run time and skips the same trees. Its own
`ruff format` calls pass `--no-force-exclude`, so every file its `--fix` edits is reflowed.

## Custom formatter interplay

`scripts/check_trailing_commas.py` (hook `source-layout`, CI `--check`) and ruff share one pipeline, in this order:

1. the script's `--fix`;
2. `ruff check --fix`;
3. `ruff format`.

The script's `--fix` reruns `ruff format` on the files it rewrote. It repeats the comma edit and the format until
nothing changes (`MAX_FIX_ROUNDS`, 3). A file still changing after that is an `unfixable` error, never a pass. The
pipeline reaches a fixpoint: neither side undoes the other's edits.

What each side owns:

- **Single-line collection and signature layout belongs to the script.**
  - It explodes at 4 items (2 in `models.py`).
  - It collapses below that when the one-line form fits `line-length` (99, not E501's 110), measured in ruff's
    display columns.
  - `COM812` only adds commas to constructs that are already multi-line.
- **Imports belong to isort and the formatter.** A parenthesized import stays exploded after a trailing comma
  (`split-on-trailing-comma`).
- **String literals, docstrings (`D2xx` / `D4xx`) and quotes (`Q`) are out of the script's reach.**
- **The script's ASCII check is stricter than `RUF001`-`RUF003`**, which stay on.

Suppressions go on the element, not after a closing bracket:

- The script refuses to explode a line that ends in a ruff suppression (`# noqa`, `# ruff: ignore[...]`),
  `# pyright: ignore` or `# type: ignore`. After the explode the diagnostic moves to an element line, so `RUF100`
  would delete the ruff one and basedpyright would report the ignore as unneeded.
- `--check` reports the line as not fixable, and `--fix` as an `unfixable` error.
- The refusal holds in every `--fix` round. A construct that `ruff format` collapses onto such a line fails that
  round too, so `--fix` never exits 0 on a file `--check` then rejects.

Ruff against itself:

- After a lengthening autofix (a `TC` quote, a `TID252` absolute import), run `ruff check --fix` and `ruff format`
  twice.
- Collapsing a wrapped implicit concatenation in a short collection fires `ISC001`; its fix joins the strings in the
  same pass.
- After any `--unsafe-fixes` pass, rerun the whole pipeline: `PLR1714`, `SIM101` and `C4` can write a single-line
  4-item literal.
- A future `CPY001` header would have to come from
  `scripts/build_kanban_tracked_path_constants.py::render_constants`, since the module it generates passes the same
  pipeline.

## To do

Nothing open.

## Waiting on you

- The example `filter:` / `id:` resolver parameters (`A002`). A fakeshop-level Strawberry `NameConverter` that
  strips a trailing `_` would let them read `filter_` with the wire name unchanged. But `FilterInput`'s docstring
  prescribes `filter:` for consumers. Adopt the converter in the example project?
- Keep the per-file ignores that are policy calls?
  - `DJ008`, `SLOT000` / `SLOT001` and `S105`-`S107` for tests/ and examples/;
  - `S603` / `S607` for tests/ and scripts/;
  - `N806` (PascalCase class bindings in tests, which would read as instances if renamed lowercase);
  - `D102` / `D103` on test functions (turning the rule on means writing a true contract docstring on every function
    that has none).
- Preview `DOC201` / `DOC501` / `DOC402` / `DOC502` (pydoclint): a `Returns:`, `Raises:` or `Yields:` section on
  every function that returns, raises or yields: thousands of sites, mostly `DOC201`. Write the sections?
- Preview `PLR6201` (a set literal for `in` over constants). Its fix hashes the left operand, which changes what an
  unhashable consumer value does. Adopt it?
- `[tool.ruff.format] docstring-code-format = true`: reformats the code examples in 7 docstrings (+17 / -13 lines,
  about +6 package lines). Adopt it?

## Measured and rejected

Each needs new evidence before it is raised again.

- `flake8-tidy-imports.banned-api` (`TID251`) cannot ban builtins (`getattr`, `hasattr`); banning `typing.cast` /
  `typing.Any` needs a `# noqa` at each ledgered home, and basedpyright already counts both.
- `flake8-type-checking.strict`: 71 hits, +92 package lines, no import-time saving.
- `flake8-implicit-str-concat.allow-multiline = false`: 4,401 hits. `pycodestyle.max-doc-length = 99`: 1,582.
- `pylint.allow-magic-value-types = []`: 217 (package 199). `isort.required-imports` (`from __future__ import
  annotations`): 337, deliberate in Strawberry-evaluated modules.
- `dummy-variable-rgx = "^_$"`: about 2,550 new hits. `raises-require-match-for = ["*"]`: 738 (tests 671).
- Preview `B043` (`del obj.attr` for `delattr`) and `FURB140` (`itertools.starmap`): both lose what basedpyright
  checks (a dynamic attribute's delete is a type error; `starmap` takes `Callable[..., T]`).
- Preview `PLC1901`, `PLR6301`, `PLC2801`, `RUF067`, `RUF029`, `FURB189`, `RUF069`: deliberate at every site
  (empty-string versus falsy, overridable hooks, unbound base calls, lazy exports, async on purpose, exact floats).
- Preview `PLC2701` (1,191): off for the reason `SLF001` is. `RUF105` / `RUF106` / `RUF201`: code-to-name rules that
  conflict with the noqa ledger's format.

## Done

Each item's commit holds the detail (`git log -S '<code>' -- pyproject.toml`).

1. `E`, `W`: the formatter wraps at 99; `E501` flags only lines past 110.
2. `F`.
3. `I`, with `django_strawberry_framework` first-party.
4. `UP`, targeting py310.
5. `ANN`, everywhere (item 31 annotated the tests: about 10,100 return types, no `Any`).
6. `D`, Google convention.
7. `A`.
8. `ARG`, `*args` / `**kwargs` padding included: an unused parameter a caller requires starts with an underscore
   (`*_args`, `**_kwargs`), and one a framework passes by keyword is `del`eted.
9. `ASYNC`.
10. `B`.
11. `N`.
12. `C4`.
13. `ERA`: TODO-anchored pseudo blocks sit inside a `# ruff: disable[ERA001]` / `enable` fence (AGENTS.md).
14. `FLY`.
15. `PERF`, except scripts/.
16. `Q`, `RSE`.
17. `RUF`, including `RUF100` (unused noqa) and `RUF001`-`RUF003`.
18. `SIM`.
19. `COM`, `ISC`: `COM812` pairs with `scripts/check_trailing_commas.py`.
20. `PL`.
21. Every other stable family with no site at the time.
22. Dead config ignores deleted.
23. `T201`, except scripts/ and the root tools.
24. Every remaining family selected, so the config names every stable rule.
25. `ISC004`, `PYI055`.
26. `ICN001`, `INP001`.
27. `TD002`, `TD004`, `TD005`.
28. The small real-signal codes (about 340 sites), fixed at the root.
29. `DJ012`, `DJ001`.
30. Security and boundaries (`S`, `BLE001`).
31. Per-file ignores for tests/ and examples/ shrunk from 21 and 14 codes to today's lists.
32. `ANN401`, `D107`.
33. `FBT002`.
34. `FBT001`.
35. `FBT003`.
36. `D400`, `D404`, `D401`, and the complexity ratchets.
37. `# noqa` refactored away (410 to 302 lines): `utils/truth.py` identity reads, `_logger.py`, `id_` parameters.
38. `D413` and `TID252` everywhere; `TC001`-`TC003` and `PLR2004` outside tests/ and examples/.
39. `PLC0415`: 2,074 imports hoisted; the rest are local with a reason.
41. Two redundant re-export paths dropped before the first release, `types.relay.SyncMisuseError` and
    `filters.base.LazyRelatedClassMixin` (2 `PLC0414`); every public path to both names stays.
42. Two `filters/inputs.py` local imports (`PLC0415`) moved to the module's existing top-level imports of
    `types.converters` and `utils.querysets`; no cycle remained.
43. The last `PLC0414` re-export paths dropped: the four decode kinds from `forms.converter` and
    `rest_framework.serializer_converter`, `FieldError` / `NON_FIELD_ERROR_KEY` from `mutations.inputs` (10 lines).
    Every import names the defining module, `utils.inputs` or `utils.errors`; `FieldError` stays public at the
    package root and `mutations`.
44. Parametrized boolean test columns are keyword-only (`*` before the first one), so `FBT001` no longer fires: 64
    `# noqa` lines in 58 test functions.
45. The `# noqa` site ledger, `scripts/noqa_suppressions.toml`, held by `scripts/check_noqa_suppressions.py` (hook
    and CI lint) the way `check_type_suppressions.py` holds basedpyright's: counts per site and code, plus `bare`,
    may only fall, and a commit raising a total needs the `Suppression-Growth-Approved:` trailer.
46. Every `A002` carries its reason (71 lines): the `filter` / `id` parameter name is the GraphQL argument name.
40. A reason on every `# noqa`: the last 47 bare lines carry one, and one redundant test-local import in
    `tests/test_resource_policy.py` joined its module's top-level import. The ledger holds `bare` at 0, so a new bare
    `# noqa` fails.
47. The gate hardened past comments: the config ledger `scripts/ruff_config_suppressions.toml` (rules off
    everywhere and per glob, from ruff's effective settings, walked per entry in CI); a tracked file ruff skips,
    `lint.exclude`, a nested ruff config or a notebook is refused; fences in any spacing ruff reads are counted and
    need a reason (the nine `ERA001` fences got theirs); a malformed `# noqa` (`# noqa : X`, `# noqa X`) is refused;
    a test runs each comment form through ruff and fails if one it honours goes uncounted.
48. Preview `D421`: 73 property docstrings name the value instead of starting with "Return", and 7 more that start
    with a verb the rule does not know.

## Measuring

```bash
uv run ruff --version
uv run ruff rule --all --output-format json     # count by "status": Stable / Preview / Removed
uv run ruff check --show-settings pyproject.toml   # linter.rules.enabled, linter.per_file_ignores, linter.pylint.max_*
uv run ruff check --exit-zero --statistics --config 'lint.per-file-ignores={}' --select <codes> tests   # sites a per-file ignore hides
uv run ruff check --exit-zero --statistics --select SLF001,TRY003,EM101,EM102,CPY001,FIX002,TD003 .   # off by design
uv run ruff check --exit-zero --statistics --select PLR6201,DOC201,DOC501,DOC402,DOC502 .   # a preview rule not on
uv run ruff check --select C901 --config lint.mccabe.max-complexity=0 --output-format concise \
    django_strawberry_framework | sort -t'(' -k2 -n | tail -3   # the package's worst at one size rule
uv run python scripts/check_noqa_suppressions.py   # suppressed codes, bare, config off / per-file entries
uv run python - <<'PY'                          # suppressed codes by rule, then by file
from collections import Counter

from scripts.check_noqa_suppressions import LEDGER, REPO_ROOT
from scripts.check_type_suppressions import kind_totals, load_ledger

ledger = load_ledger(REPO_ROOT / LEDGER, frozenset())
print(kind_totals(ledger).most_common())
print(Counter(site.split("::")[0] for site, _ in ledger.elements()).most_common())
PY
```

Count `# noqa` from comment tokens, not raw grep, so a docstring that quotes one is not counted. Run every
command in a `work.py` copy, never in the shared checkout.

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
