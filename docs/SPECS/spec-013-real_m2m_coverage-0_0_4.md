# Spec: Real M2M coverage

Target release: `0.0.4` (per [KANBAN.md][kanban] card `DONE-013-0.0.4`).
Status: shipped. A card-snapshot spec: the file is the card's `SpecDoc` target.
Owner: package maintainer.

Why the coverage runs against real managed models, and why each edge is pinned at both tiers, lives in its companion [rationale file][spec-013-rationale].

## Card snapshot

- Card: `DONE-013-0.0.4`, status `done`, milestone `alpha` (pre-`0.1.0`).
- The card's other board fields — labels, priority, relative size, and its item rows — belong to the Kanban database and are rendered into [KANBAN.md][kanban]. This section identifies the card; it does not restate them.

## Scope

Relation-cardinality coverage runs against real managed models in a real example app, never against a test-only fixture app.

An unmanaged fixture model has no table, so its relation edges can be asserted only as annotation shape and never resolved through a query. No test-only fixture app carries these edges: there is no `tests/fixtures/` package.

**The six edges, on real models.** Each cardinality is carried by a managed model in the [`library`][library-models] example app, and the six together are the [M2M traversal][glossary-relation-handling] and adjacent-cardinality surface this card owns:

| Cardinality | `library` edge |
|---|---|
| forward `OneToOneField` | `MembershipCard.patron` |
| reverse `OneToOneField` | `Patron.card` |
| forward `ForeignKey` | `Book.shelf` |
| reverse `ForeignKey` | `Shelf.books` |
| forward `ManyToManyField` | `Book.genres` |
| reverse `ManyToManyField` | `Genre.books` |

**Package-tier coverage** pins annotation shape and optimizer planning for those edges:

- [`tests/types/test_definition_order.py`][test-types-definition-order] `::test_many_to_many_forward_and_reverse_relations_resolve` — `BookType.genres` and `GenreType.books` resolve to `list[…]` of the peer type, `ShelfType.books` to `list[BookType]`, and `BookType.shelf` to `ShelfType`.
- [`tests/types/test_definition_order.py`][test-types-definition-order] `::test_one_to_one_forward_and_reverse_relations_resolve` — `MembershipCardType.patron` is `PatronType`; `PatronType.card` is `MembershipCardType | None`.
- [`tests/optimizer/test_definition_order.py`][test-optimizer-definition-order] `::test_relation_plans_match_cardinality_after_finalization` — the walker prefetches `Book.genres` and `Genre.books` and joins both halves of the one-to-one pair with `select_related`.

**HTTP-tier coverage** pins the same edges through the live `/graphql/` endpoint, in [`examples/fakeshop/test_query/test_library_api.py`][test-library-api]:

- `examples/fakeshop/test_query/test_library_api.py::test_library_branch_shelf_book_loan_graph_over_http` and `examples/fakeshop/test_query/test_library_api.py::test_library_patron_card_and_genre_reverse_paths_over_http` — the traversal graph and the reverse one-to-one / reverse M2M paths in a real response body.
- `examples/fakeshop/test_query/test_library_api.py::test_library_reverse_fk_and_m2m_prefetch_sql_shape_over_http` and `examples/fakeshop/test_query/test_library_api.py::test_library_consumer_prefetched_queryset_cooperates_with_optimizer_over_http` — the M2M is pinned at the SQL level, by asserting the `library_book_genres` join table appears in the prefetch query. A per-row fallback could not produce it.
- `examples/fakeshop/test_query/test_library_api.py::test_library_optimizer_selects_book_shelf_in_http_query` — the forward FK is planned as `select_related` in a served query and, because `ShelfType` declares a `get_queryset` visibility hook, that plan is downgraded to a visibility-scoped `Prefetch`: two queries, the first over `library_book` and the second over `library_shelf`.
- `examples/fakeshop/test_query/test_library_api.py::test_book_genres_m2m_renders_as_list_shape_live` — `BookType.genres` renders as `[GenreType!]!`, read from the served schema by introspection rather than from a locally constructed one.

**Schema coverage.** That the composed project schema exposes `BookType` with `title`, `shelf`, and `genres` is read over live HTTP by [`examples/fakeshop/test_query/test_schema_composition_api.py`][test-schema-composition] `::test_the_composed_schema_publishes_each_apps_types`; the library schema module's out-of-dependency declaration order is pinned with the app, in [`examples/fakeshop/apps/library/tests/test_schema.py`][test-library-schema] `::test_library_djangotype_declaration_order_stays_awkward`.

The `library` app carries many more models and edges than these six; they belong to the cards that added them. This card's many-to-many edge is `Book.genres` / `Genre.books`.

<!-- LINK DEFINITIONS -->

<!-- Root -->
[kanban]: ../../KANBAN.md

<!-- docs/ -->
[glossary-relation-handling]: ../GLOSSARY.md#relation-handling

<!-- docs/SPECS/ -->
[spec-013-rationale]: appx/spec-013-real_m2m_coverage-0_0_4-rationale.md

<!-- docs/builder/ -->

<!-- django_strawberry_framework/ -->

<!-- tests/ -->
[test-optimizer-definition-order]: ../../tests/optimizer/test_definition_order.py
[test-types-definition-order]: ../../tests/types/test_definition_order.py

<!-- examples/ -->
[library-models]: ../../examples/fakeshop/apps/library/models.py
[test-library-api]: ../../examples/fakeshop/test_query/test_library_api.py
[test-library-schema]: ../../examples/fakeshop/apps/library/tests/test_schema.py
[test-schema-composition]: ../../examples/fakeshop/test_query/test_schema_composition_api.py

<!-- scripts/ -->

<!-- .venv/ -->

<!-- External -->
