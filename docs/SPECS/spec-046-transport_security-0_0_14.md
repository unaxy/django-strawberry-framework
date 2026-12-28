# Spec: Transport security — Django-owned HTTP, a bounded request body, one UTF-8 wire, and WebSocket actor revalidation

Card [`DONE-046-0.0.14`][kanban]. The transport boundary that cards
[`DONE-047-0.0.14`][kanban] (request resource policy),
[`DONE-048-0.0.14`][kanban] (secure defaults), and
[`DONE-049-0.0.14`][kanban] (dependency / CI hygiene) build on: every later bound is
consumed by the transports this spec owns.

This spec owns the HTTP half and the WebSocket wrappers / consumer of
[`DjangoGraphQLProtocolRouter`][glossary-djangographqlprotocolrouter]; [`spec-041`][spec-041]
owns the symbol, its [soft-`channels`][glossary-soft-dependency] guard, and its
[PEP 562 lazy export][glossary-pep-562-lazy-export]
([Decision 14](#decision-14--this-card-amends-spec-041-and-supersedes-three-of-its-decisions)).

The constructor is deliberately not compatible with `strawberry-graphql-django`'s router
([Decision 5](#decision-5--compatibility-policy-an-intentional-alpha-breaking-change-to-a-security-boundary)):
the package's API freeze begins at `1.0.0`, and a security-boundary error is corrected during
alpha rather than preserved as a migration convenience.

Status: **SHIPPED (`0.0.14`).** Five slices: Slice 1 (the protocol split — HTTP to a required
Django ASGI application, the package's Django GraphQL view, WebSocket-only exact routing),
Slice 2 (the cumulative body cap plus the documented proxy / server cap), Slice 3 (the strict
UTF-8 wire contract), Slice 4 (the WebSocket consumer-injection seam, actor revalidation at the
admission and outbound-frame checkpoints, and the WebSocket Host boundary), Slice 5 (the
setup recipe, transport deployment guidance, and the doc fold-in).

---

## Key glossary references

Terms this spec relies on (statuses per [`docs/GLOSSARY.md`][glossary]):

- [`DjangoGraphQLProtocolRouter`][glossary-djangographqlprotocolrouter] — the transport
  helper whose `"http"` value is the consumer's Django application and whose WebSocket
  branch this spec composes.
- [Soft dependency][glossary-soft-dependency],
  [Hard dependency][glossary-hard-dependency],
  [PEP 562 lazy export][glossary-pep-562-lazy-export],
  [`require_optional_module`][glossary-require_optional_module],
  [Eviction-simulated absence][glossary-eviction-simulated-absence] — the optional-import
  discipline the router keeps, and the reason the Django view is *not* subject to it.
- [Channels request adapter][glossary-channels-request-adapter],
  [`request_from_info`][glossary-request_from_info] — the package's own read path; the
  revalidation writes the refreshed actor back where these already read it.
- [Auth mutations][glossary-auth-mutations] — the session surface whose HTTP transport is
  the Django view and whose WebSocket transport the revalidation guards.
- [`get_queryset` visibility hook][glossary-get_queryset-visibility-hook],
  [`DjangoModelPermission`][glossary-djangomodelpermission] — the authorization layers
  that consume the actor the revalidation refreshes.
- [`ConfigurationError`][glossary-configurationerror] — the typed construction-time
  failure for a missing or unusable `django_application`.
- [`Upload` scalar][glossary-upload-scalar], [`DjangoMutation`][glossary-djangomutation],
  [`FieldError` envelope][glossary-fielderror-envelope] — the multipart write path the
  body cap must not break.
- [`DjangoNodesField`][glossary-djangonodesfield] — its `ids` batch is bounded by count,
  through `ResourcePolicy.max_node_ids`; the package view's body cap is the separate byte
  limit on the request body.
- [`TestClient`][glossary-testclient], [`GraphQLTestCase`][glossary-graphqltestcase],
  [Probe URLconf][glossary-probe-urlconf],
  [Schema reload discipline][glossary-schema-reload-discipline],
  [`seed_data`][glossary-seed_data],
  [Live-first coverage mandate][glossary-live-first-coverage-mandate] — the test tiers
  and disciplines that decide where each HTTP-side regression lives.
- [Single-upstream parity][glossary-single-upstream-parity] — the honest-parity rule; this
  spec deliberately **diverges** from upstream's router composition.
- [Joint version cut][glossary-joint-version-cut] — the release rule that owns the version.
- [`DjangoOptimizerExtension`][glossary-djangooptimizerextension],
  [`strawberry_config`][glossary-strawberry_config] — the schema-construction surface the
  view and the router pass through untouched.
- [Developer-only debug posture][glossary-developer-only-debug-posture],
  [Debug-toolbar middleware][glossary-debug-toolbar-middleware] — the development-only
  surfaces this card leaves unchanged.
- [Multi-database cooperation][glossary-multi-database-cooperation] — the rule the
  revalidation's session and user reads satisfy by delegating to Django's own database
  routers rather than pinning an alias of their own.
- [Cookbook parity][glossary-cookbook-parity] — the rule that project-level engine
  configuration (here: the ASGI entrypoint and the URLconf) migrates by documented
  recipe rather than by import-only promise.

## Slice checklist

Each top-level item maps to one commit / PR.

- [ ] **Slice 1 — the protocol split (Django owns HTTP)**
  - [ ] `django_strawberry_framework/routers.py`: the HTTP branch is the
        consumer-supplied Django ASGI application **directly** — no `URLRouter`, no
        `GraphQLHTTPConsumer`, no `AuthMiddlewareStack` on HTTP
        ([Decision 2](#decision-2--http-dispatches-directly-to-a-required-consumer-supplied-django-asgi-application)).
  - [ ] `django_application` is a **required** constructor parameter; `None` or a
        non-callable raises [`ConfigurationError`][glossary-configurationerror] naming the
        requirement and its setup
        ([Decision 3](#decision-3--django_application-is-required-omission-fails-at-construction-with-no-compatibility-fallback)).
  - [ ] `websocket_url_pattern`, keyword-only, default `r"^graphql/?$"` (exact, both-ends
        anchored), governs the WebSocket branch only and is validated at construction
        ([Decision 4](#decision-4--url_pattern-becomes-websocket_url_pattern-with-exact-matching-as-the-secure-default)).
  - [ ] `django_strawberry_framework/views.py`: `DjangoGraphQLView` /
        `AsyncDjangoGraphQLView`, the package's Django GraphQL view, declared in the
        consumer's URLconf
        ([Decision 6](#decision-6--the-graphql-http-endpoint-is-a-package-owned-django-view-in-the-consumers-urlconf)).
  - [ ] `AsyncDjangoGraphQLView` evaluates the lazy `request.user` in one sync boundary once
        the body boundary admits the request, so code reading the actor on the event loop (a
        plain sync resolver, an `async def get_queryset` before its first `await`) reads an
        evaluated actor
        ([Decision 6](#decision-6--the-graphql-http-endpoint-is-a-package-owned-django-view-in-the-consumers-urlconf)).
  - [ ] `examples/fakeshop/config/urls.py` mounts the package's `DjangoGraphQLView` at
        `/graphql/`, so the live tier proves the package's own view and every body-cap row is
        earnable over fakeshop's real `/graphql/`.
  - [ ] `tests/test_routers.py` pins the router composition
        ([Decision 13](#decision-13--test-strategy-which-existing-tests-change-and-why)).
  - [ ] `tests/test_views.py` + a live `examples/fakeshop/test_query/test_transport_api.py`
        tier proving Django middleware, `ALLOWED_HOSTS`, CSRF, security headers, cache policy,
        and exact routing execute on the GraphQL HTTP route.
- [ ] **Slice 2 — the cumulative request-body cap**
  - [ ] `DjangoGraphQLView` / `AsyncDjangoGraphQLView` enforce a cumulative byte cap
        **before** JSON parsing or schema execution, returning `413`, and they *measure*
        the body rather than materializing it — never `len(request.body)`
        ([Decision 7](#decision-7--the-app-level-body-cap-lives-in-the-package-django-view-counted-not-declared)).
  - [ ] The declared multipart ceiling runs before `CsrfViewMiddleware.process_view` can touch
        `request.POST` and invoke `MultiPartParser`, under either arrangement: the chain runs
        the boundary from `GraphQLRequestBodyBoundaryMiddleware.process_view` where it is
        installed, and where it is not, the view is exempt from the CSRF middleware on the
        outside and runs Django's own CSRF check on the inside, **after** the body
        gate
        ([Decision 18](#decision-18--the-body-gate-runs-before-djangos-multipart-parser)).
  - [ ] `django_strawberry_framework/_request_body.py`: the single compatibility helper that
        names `HttpRequest._stream` / `_body` / `_read_started`, handing the view one boolean
        and pinning the Django-range contract that measurement depends on
        ([Decision 7](#decision-7--the-app-level-body-cap-lives-in-the-package-django-view-counted-not-declared)).
  - [ ] `_request_body.py::_measured_remaining` answers a measurement or `None`: a stream
        that declares itself unseekable, a `tell()` raising `OSError`
        (`io.UnsupportedOperation` included), or a probed count of zero or less sends the
        request to the bounded read
        ([Decision 7](#decision-7--the-app-level-body-cap-lives-in-the-package-django-view-counted-not-declared)
        "An unmeasurable stream goes to the bounded read").
  - [ ] `_request_body.py::body_exceeds_limit`'s bounded read: reading the request stream,
        closing it and installing the replacement failing is the module's fail-closed `True`
        plus one operator-side `WARNING` — never an `UnreadablePostError` escaping past
        upstream's `except HTTPException` as a `500`
        ([Decision 7](#decision-7--the-app-level-body-cap-lives-in-the-package-django-view-counted-not-declared)
        "The bounded read is guarded against a broken client").
  - [ ] One settings key, `MAX_REQUEST_BODY_BYTES`, in
        `django_strawberry_framework/conf.py`, with a per-mount view-kwarg override
        (constructor > setting > default) — the `NESTED_CONNECTION_STRATEGY` precedence shape.
  - [ ] The reverse-proxy / ASGI-server hard cap is stated as a **co-requirement**, not an
        alternative, on `conf.py`'s `MAX_REQUEST_BODY_BYTES` key comment and the cap-contract
        docstring in `views.py`
        ([Decision 8](#decision-8--the-deployment-layer-cap-is-a-co-requirement-not-an-alternative)).
  - [ ] The body-cap regression matrix earned live over fakeshop's real `/graphql/`.
- [ ] **Slice 3 — one UTF-8 wire contract**
  - [ ] `django_strawberry_framework/views.py::_RequestBodyBoundaryMixin.parse_json` decodes
        `bytes` with **strict UTF-8** before delegating to upstream with `super()` — one
        method inherited by both package views, and independent of
        `APPLY_UPSTREAM_PATCHES`
        ([Decision 9](#decision-9--the-strict-utf-8-wire-contract-is-enforced-by-the-package-view-its-own-body-source-one-strict-decode)).
  - [ ] `django_strawberry_framework/views.py::_RawBodyRequestAdapter` — a one-property
        subclass of `cross_web.DjangoHTTPRequestAdapter` returning raw bytes, installed as
        `DjangoGraphQLView.request_adapter_class` through upstream's own per-view seam — so
        the sync transport's bytes reach that decode undecoded whatever
        `APPLY_UPSTREAM_PATCHES` says; the async view needs no counterpart and a row pins
        that asymmetry
        ([Decision 9](#decision-9--the-strict-utf-8-wire-contract-is-enforced-by-the-package-view-its-own-body-source-one-strict-decode)).
  - [ ] `_RequestBodyBoundaryMixin.decode_json` and the package consumer's `decode_json`
        use `_json_decode.py::decode_json` to re-raise an exception of exactly `ValueError`
        from the decode chain as `json.JSONDecodeError`, with the original error as `__cause__`.
        Subclasses pass through as raised. Upstream's `parse_json` and `iter_json` answer the
        translated error independently of `APPLY_UPSTREAM_PATCHES`
        ([Decision 9](#decision-9--the-strict-utf-8-wire-contract-is-enforced-by-the-package-view-its-own-body-source-one-strict-decode)).
  - [ ] `_RequestBodyBoundaryMixin._enforce_body_charset_declaration` refuses a non-multipart
        body whose declared `charset` this endpoint will not honour, with the same controlled
        `400`
        ([Decision 9](#decision-9--the-strict-utf-8-wire-contract-is-enforced-by-the-package-view-its-own-body-source-one-strict-decode)).
  - [ ] `_RequestBodyBoundaryMixin.parse_json` also answers a document nested past the
        parser's C stack (`RecursionError`) with the same `400`, and a parsed body that is
        not a GraphQL-over-HTTP envelope (a JSON scalar, an array holding a non-object) with
        a controlled `400`; `_RequestBodyBoundaryMixin.parse_query_params` keeps that
        envelope check off the GET `variables` / `extensions` parses.
  - [ ] The multipart control-document guard: each view overrides upstream's
        `parse_multipart` with a delegate over one shared mixin helper (the async view's
        request adapter's form data must be awaited before it can be handed over), which
        also answers a malformed `map` that fails inside upstream's
        `replace_placeholders_with_files` with Strawberry's own multipart `400` — and the
        request boundary refuses a form whose
        effective encoding does not canonicalize to UTF-8; a `operations` / `map` value
        carrying Django's replacement marker `U+FFFD` is refused too, both with the same
        controlled `400`, **before** either value reaches `parse_json`
        ([Decision 17](#decision-17--multipart-control-fields-stay-django-parsed-behind-a-strict-loss-detection-guard)).
  - [ ] A UTF-8 BOM is **rejected** with the same controlled `400`
        ([Decision 10](#decision-10--a-utf-8-bom-is-rejected)).
  - [ ] The UTF-16/32/BOM rows in `examples/fakeshop/test_query/test_products_api.py` assert
        `400`, and `tests/test_views.py` follows those bytes from the view's own adapter into
        the package view that refuses them.
- [ ] **Slice 4 — WebSocket actor revalidation through an injection seam**
  - [ ] `websocket_consumer_class=` injection on the router; an injected factory's calling
        convention **and** its returned application are validated before anything is
        mounted, and whatever is injected still sits inside all three router-applied
        wrappers — `DjangoWebSocketHostValidator`, `AllowedHostsOriginValidator`, and
        `AuthMiddlewareStack` — by construction
        ([Decision 11](#decision-11--a-websocket-consumer-classfactory-injection-seam-with-a-revalidating-package-default),
        [Decision 19](#decision-19--a-django-backed-websocket-host-boundary-beside-channels-origin-check)).
  - [ ] The package's default WebSocket consumer revalidates the session actor at **two**
        checkpoints — operation admission (`handle_subscribe` / `handle_start`) and every
        information-bearing outbound operation frame (`next` / `data` / operation `error`,
        through the derived `websocket_adapter_class`) — and writes the refreshed actor
        back onto `scope["user"]`. A failed validation at either checkpoint revokes and
        closes the whole connection
        ([Decision 16](#decision-16--revocation-is-connection-scoped-and-gated-at-the-websocket-adapters-outbound-frame-seam)).
        The session store is resolved through
        `django_strawberry_framework/utils/sessions.py::session_store_class`, outside the
        structurally opt-in `auth` package ([`spec-040`][spec-040] Decision 3).
  - [ ] `consumers.py::_StopAwareSchema` / `consumers.py::_stop_aware_results`, installed on
        both protocol handler subclasses by `consumers.py::_install_stop_aware_schema`: the
        package owns the generator upstream's `schema.subscribe` / `schema.stream` returns,
        so a revoked operation's result loop **ends** rather than being cancelled, and its
        inner source is closed in the wrapper's own `finally`
        ([Decision 16](#decision-16--revocation-is-connection-scoped-and-gated-at-the-websocket-adapters-outbound-frame-seam)
        "How a revoked operation stops").
  - [ ] `consumers.py::_ConnectionRevocation` on `consumer._revocation`: the five-state
        revocation / close machine, its synchronous published decision, its connection-owned
        shielded close attempt bounded by `_MAX_REVOCATION_CLOSE_ATTEMPTS`, the outcome recorded
        by the attempt itself, the cancelled-attempt ruling, and the consumer's `disconnect`
        settling it
        ([Decision 16](#decision-16--revocation-is-connection-scoped-and-gated-at-the-websocket-adapters-outbound-frame-seam)
        "The close is a state machine").
  - [ ] The derived adapter's delegated arm is conditional: once the revocation is
        **decided** its `send_json` writes no further frame, delegated connection-control frames
        included, so the end-of-operation `complete` upstream emits when a revoked operation's
        result loop ends is dropped rather than committed after the `4403`. The delegated arm
        reads the latch and writes under the connection's actor lease, so a control frame cannot
        commit after a concurrently published decision; it performs no actor validation
        ([Decision 16](#decision-16--revocation-is-connection-scoped-and-gated-at-the-websocket-adapters-outbound-frame-seam)
        "Delegation is not unconditional").
  - [ ] `websocket_revalidation_window=` — an explicit, bounded, opt-in revocation delay
        (default `0.0` = revalidate at every admission **and** every information-bearing
        outbound operation frame), with a typed construction-time
        domain: a finite built-in `int` or `float`, `>= 0.0`, that converts to a `float`, or
        [`ConfigurationError`][glossary-configurationerror] — whose `got ...` tail renders
        through `django_strawberry_framework/utils/introspection.py::describe`, the one shared value-describer, also used by
        both router injection seams and by the view's cap resolution.
  - [ ] Maximum connection lifetime, idle-socket lifetime, and aggregate connection limits
        documented as transport-resource policy the deployment owns, with the enforcement
        seam named
        ([Decision 12](#decision-12--maximum-connection-lifetime-is-documented-and-seamed-not-silently-enforced)).
  - [ ] `consumers.py::DjangoWebSocketHostValidator` — the private ASGI middleware that
        builds Django's own `ASGIRequest` over the handshake's `Host` / `X-Forwarded-Host`
        headers and `scope["server"]` and calls the public `request.get_host()`, composed
        **outside**
        `AllowedHostsOriginValidator` so Host and Origin stay two separate checks, denying
        through Channels' own `WebsocketDenier` so the two denials are indistinguishable on
        the wire
        ([Decision 19](#decision-19--a-django-backed-websocket-host-boundary-beside-channels-origin-check)).
  - [ ] `routers.py::_STRAWBERRY_CHANNELS_BROKEN_HINT` interpolates `STRAWBERRY_FLOOR` and
        `CHANNELS_FLOOR` from `django_strawberry_framework/utils/imports.py`, so a recovery hint
        never recommends a version the package metadata rejects; `tests/test_routers.py`'s
        `_STRAWBERRY_FLOOR_SUBSTRING` pins it.
- [ ] **Slice 5 — setup recipe, deployment guidance, doc fold-in**
  - [ ] The setup recipe: the `asgi.py` router composition **plus** the required Django
        `urlpatterns` entry, in [`docs/README.md`][docs-readme].
  - [ ] Transport deployment guidance in [`docs/README.md`][docs-readme]: CSRF, the boundary
        middleware, cache / `Vary`, security headers, IDE and GET controls, and the body-limit
        deployment expectation — the reverse-proxy cap stated as a **co-requirement** with its
        concrete directive, and the multipart carve-out named, so a reader of the proxy-cap
        paragraph alone cannot conclude that multipart is byte-counted
        ([Decision 8](#decision-8--the-deployment-layer-cap-is-a-co-requirement-not-an-alternative)).
  - [ ] [`docs/GLOSSARY.md`][glossary] via the glossary DB + re-render (never
        hand-edited); [`docs/TREE.md`][tree] regenerated for `views.py`, `_request_body.py`,
        `consumers.py`, `utils/sessions.py`, and `middleware/request_body.py`, plus the new
        tests; [`README.md`][readme] / [`TODAY.md`][today] transport wording. The render reads
        each module docstring's first line, so a module whose docstring is missing fails the
        regenerate rather than silently omitting the row.
  - [ ] `examples/fakeshop/test_query/README.md` indexes `test_transport_api.py` and states
        why its rows step outside the shared request harness.
  - [ ] Card flip to Done + `KANBAN.md` / `KANBAN.html` regeneration from the DB.
  - [ ] No version triplet movement and no `CHANGELOG.md` edit
        ([Decision 15](#decision-15--the-version-bump-is-deferred-to-the-joint-cut)).

## Problem statement

A GraphQL route that turns the session cookie into an authenticated actor must run Django's
request lifecycle. `strawberry-graphql-django`'s router composes HTTP as
`AuthMiddlewareStack(URLRouter([re_path(url_pattern, GraphQLHTTPConsumer...)]))` with the
Django application as an optional fallback behind it, and three consequences follow from that
composition:

1. **The security-preserving branch is the optional one.** `AuthMiddlewareStack` supplies
   cookies, sessions, and `scope["user"]`; it is not Django's ASGI handler and it does
   not execute `MIDDLEWARE`. `SecurityMiddleware`, `CsrfViewMiddleware`,
   `CommonMiddleware`, the `ALLOWED_HOSTS` request boundary, and every consumer
   tenant / rate-limit / audit / cache / security-header middleware are skipped on the one
   route that accepts credentials.
2. **A prefix route overmatches.** A `^graphql` regex with no right anchor claims
   `/graphql-admin` and `/graphqlanything` before the Django fallback can see them.
3. **The body is unbounded.** `channels.generic.http.AsyncHttpConsumer.http_request`
   appends every ASGI body fragment and hands `b"".join(...)` to the consumer, and Django's
   `DATA_UPLOAD_MAX_MEMORY_SIZE` is never consulted because Django's ASGI handler is
   bypassed.

Two narrower hazards share the transport surface. `json.loads` on `bytes` auto-detects
UTF-16 and UTF-32, which creates a parser differential between the application and every
proxy, WAF, access log, and body scanner in front of it. And a WebSocket scope's actor is
captured at handshake, so a logout, password reset, account disable, or session revocation
performed anywhere else is invisible to an established connection unless something
revalidates it, and a logout stays invisible even then where the session engine keeps no
server-side record.

The package therefore routes HTTP through the boundary Django already ships and tests,
rather than reproducing a partial Django security stack around a bare Channels consumer.

## Current state

The Django, Channels and Strawberry behavior this design rests on:

- **Django's own body checks are partial, and differ across the supported range.** Both
  `cross_web` adapters (`DjangoHTTPRequestAdapter.body` and
  `AsyncDjangoHTTPRequestAdapter.get_body`) read Django's `HttpRequest.body`, and that property
  (a) rejects a declared-over-limit request from `CONTENT_LENGTH` **without reading the body**,
  on every supported release (gated on `DATA_UPLOAD_MAX_MEMORY_SIZE is not None`), and
  (b) on the 5.2.x series from the floor and the 6.x series from 6.0.4 additionally rejects
  ASGI's `SpooledTemporaryFile` on its **actual buffered size**: a stream that declares
  `seekable()` true is sought to its end, and on 5.2.x any other (the spool on Python 3.10,
  which has no such method) is read to one byte past Django's limit. Django 6.0.0 through
  6.0.3 have no such check, so against an absent or understated header the package's own
  **counted** check is the only application-level bound there — the reason for
  [Decision 7](#decision-7--the-app-level-body-cap-lives-in-the-package-django-view-counted-not-declared)'s
  "counted, not declared", and the reason the body-cap test matrix never combines a lowered
  `DATA_UPLOAD_MAX_MEMORY_SIZE` with the ASGI harness (see
  [Edge cases](#edge-cases-and-constraints)).

  Whichever check fires, the outcome is a **`400`, not a `413`**: `RequestDataTooBig` is
  raised **lazily** out of `HttpRequest.body`, i.e. inside the view, where
  `django/core/handlers/exception.py::response_for_exception` maps `SuspiciousOperation` to
  `400`. `ASGIHandler.create_request`'s `except RequestDataTooBig` → `413` branch guards
  only the `ASGIRequest(scope, body_file)` construction, and `ASGIRequest.__init__` never
  touches the body, so that `413` is unreachable for this flow on either transport.

  What Django does **not** do at all is stop the body from being received:
  `ASGIHandler.read_body` drains the entire request into a `SpooledTemporaryFile` (rolling
  to disk past `FILE_UPLOAD_MAX_MEMORY_SIZE`) *before* any cap is evaluated. This is why
  the deployment-layer cap is a co-requirement rather than a fallback
  ([Decision 8](#decision-8--the-deployment-layer-cap-is-a-co-requirement-not-an-alternative)).
- **`DATA_UPLOAD_MAX_MEMORY_SIZE` is a project-wide knob shared with file uploads.** A
  project that raises it for an upload endpoint silently raises any GraphQL body ceiling
  derived from it — the reason the package cap has its own key.
- **`json.loads` on `bytes` accepts ten encodings.** UTF-8, UTF-8-with-BOM, UTF-16 (BOM and
  BOM-less, LE and BE), and UTF-32 (BOM and BOM-less, LE and BE) all parse, because
  `json.loads` applies RFC 8259 encoding auto-detection to `bytes`. Under a strict UTF-8 decode
  followed by `json.loads` on the resulting `str`, plain UTF-8 succeeds and every other shape
  reaches a `400` with **no new rejection branch**; the ten-shape table is in
  [Decision 9](#decision-9--the-strict-utf-8-wire-contract-is-enforced-by-the-package-view-its-own-body-source-one-strict-decode).
- **Channels' WebSocket origin check reads no `Host`.**
  `channels.security.websocket.OriginValidator.__call__` reads the `Origin` header and
  nothing else, and `AllowedHostsOriginValidator` is a factory that configures it with
  `settings.ALLOWED_HOSTS` — or, under `DEBUG` with that setting empty, with its own
  hardcoded `["localhost", "127.0.0.1", "[::1]"]`. A handshake carrying an allowed `Origin`
  and a hostile `Host` passes it, which is why the package adds its own Host boundary
  ([Decision 19](#decision-19--a-django-backed-websocket-host-boundary-beside-channels-origin-check)).
- **Strawberry's WebSocket `get_context` is not a per-operation seam.**
  `GraphQLWSConsumer.get_context` is called **once per connection** inside
  `AsyncBaseHTTPView.run`. The per-operation entry points are
  `BaseGraphQLTransportWSHandler.handle_subscribe` and the `graphql_ws` sibling's
  `handle_start`, reached through the `graphql_transport_ws_handler_class` /
  `graphql_ws_handler_class` class attributes on the view — both overridable.
- **Strawberry's Django view defaults are permissive.** `strawberry.django.views.GraphQLView`
  defaults to `graphql_ide="graphiql"`, `allow_queries_via_get=True`, and
  `multipart_uploads_enabled=False`; the package view inherits every one of those keywords.

## Goals

1. **One authoritative HTTP boundary.** Every GraphQL HTTP request traverses the
   consumer's real Django ASGI application, URLconf, and complete `MIDDLEWARE` stack —
   the same boundary as the rest of the application, tested as such.
2. **No unsafe mode to fall into.** There is no GraphQL-only HTTP mode and no flag that
   enables one; omitting the Django application fails loudly at construction with an
   actionable message.
3. **A bounded request body as a package contract.** An explicit cumulative-byte cap,
   enforced pre-parse and pre-execution on the GraphQL HTTP path, counted rather than
   declared, with a `413` proving neither JSON parsing nor schema execution ran — and a
   refusal that is itself bounded, since a limit enforced after an unbounded allocation is a
   detector rather than a bound — plus a documented deployment-layer cap the package states
   it depends on.
4. **One wire encoding, on every JSON document a request body carries.** An
   `application/json` request body is UTF-8, strictly, with one documented BOM policy and
   byte-identical sync / async behavior. A multipart `operations` / `map` control document
   — which Django, not the package, decodes — must be decoded by Django in UTF-8, must not
   have declared any other encoding, and must survive that decode without a replacement marker
   ([Decision 17](#decision-17--multipart-control-fields-stay-django-parsed-behind-a-strict-loss-detection-guard)).
   Both halves are package policy, gated by no setting. Every GET query-string parameter
   (`operationName` as much as `query` / `variables` / `extensions`) is text Django decodes
   from the URL, outside this goal
   ([Decision 9](#decision-9--the-strict-utf-8-wire-contract-is-enforced-by-the-package-view-its-own-body-source-one-strict-decode)).
5. **A WebSocket actor that cannot go stale silently.** Session revalidation on by default
   for the package's own consumer at **both** transport checkpoints — operation admission
   and every information-bearing outbound operation frame — so a revoked actor can neither
   start another operation nor emit another result from one already running, with any
   accepted revocation delay expressed as an explicit, bounded, opt-in number. A running
   subscription sees a change to a still-valid actor's own row from a later event on
   ([Decision 11](#decision-11--a-websocket-consumer-classfactory-injection-seam-with-a-revalidating-package-default),
   [Decision 16](#decision-16--revocation-is-connection-scoped-and-gated-at-the-websocket-adapters-outbound-frame-seam)).
6. **A transport that is configurable rather than frozen.** A consumer-class injection
   seam that cannot escape the package's Host, Origin, and authentication wrappers — three
   separate checks, each named by the wrapper that delivers it
   ([Decision 19](#decision-19--a-django-backed-websocket-host-boundary-beside-channels-origin-check))
   — so a deployment needing stronger revocation extends the transport instead of forking
   it.
7. **A setup a reader can execute.** The `asgi.py` router composition, the required
   `urlpatterns` entry, and the transport deployment expectations, in one place.

## Non-goals

- **A central request resource-policy object.** Query depth / complexity / cost budgets,
  variable cardinality, collection bounds, and per-file upload limits are
  [`DONE-047-0.0.14`][kanban]. This card ships exactly one
  transport bound — the cumulative body cap — and deliberately does not invent the policy
  object that later card owns.
- **Secure defaults for the IDE, GET, introspection, and error masking.** The card's
  regressions *prove* `graphql_ide=None` and `allow_queries_via_get=False` are supported
  on the package view; *changing the shipped IDE, GET and introspection defaults* is
  not carded. `DjangoSchema`-level production error policy and the
  [`DjangoDebugExtension`][glossary-djangodebugextension] disclosure gate belong to
  [`DONE-048-0.0.14`][kanban].
- **The full deployment contract.** The production-security profile and the
  mechanical `check --deploy`-style checklist belong to the later cards' doc slices; this
  card ships only the transport guidance
  ([Out of scope](#out-of-scope-explicitly-tracked-elsewhere)).
- **A fakeshop `asgi.py` / live Channels tier.** Fakeshop stays WSGI-only. The
  [live-first coverage mandate][glossary-live-first-coverage-mandate] is satisfied for the
  HTTP half (fakeshop serves the package's Django GraphQL view over
  `django.test.Client`); the WebSocket half remains the documented
  genuinely-unreachable-live case that keeps `tests/test_routers.py` communicator-driven.
- **A second GraphQL protocol engine.** All three revalidation seams delegate to
  Strawberry's own classes with `super()` — the two admission pre-hooks on the protocol
  handlers and the outbound-frame gate on the WebSocket adapter
  ([Decision 16](#decision-16--revocation-is-connection-scoped-and-gated-at-the-websocket-adapters-outbound-frame-seam));
  the package implements no message loop, no subprotocol negotiation, and no frame
  serialization; the `handle` overrides contain an escape from upstream's own message loop
  rather than replacing it. It owns exactly **one** piece of an operation's lifecycle: the
  stop-aware result source
  ([Decision 16](#decision-16--revocation-is-connection-scoped-and-gated-at-the-websocket-adapters-outbound-frame-seam)
  "How a revoked operation stops") wraps the generator upstream's own `schema.subscribe` /
  `schema.stream` returns, so that a revoked operation can end and its generator can be
  closed. It produces no result of its own: every value is the real schema's, masked per
  event by the production error policy ([`spec-048`][spec-048] Decision 11).
- **A second Host-validation implementation, or a second `ALLOWED_HOSTS` matcher.**
  [Decision 19](#decision-19--a-django-backed-websocket-host-boundary-beside-channels-origin-check)'s
  WebSocket Host boundary adapts the ASGI handshake and then calls Django's public
  `HttpRequest.get_host()`; the package parses no hostnames, matches no wildcards, and adds
  no setting of its own.
- **A package-enforced connection lifetime, idle timeout, or connection-count limit.**
  Those are transport-resource policy owned by the ASGI server, the reverse proxy, or a
  deliberately injected consumer
  ([Decision 12](#decision-12--maximum-connection-lifetime-is-documented-and-seamed-not-silently-enforced),
  [Decision 16](#decision-16--revocation-is-connection-scoped-and-gated-at-the-websocket-adapters-outbound-frame-seam)
  "The idle-socket consequence"). They are DoS-relevant and documented as such; they are
  not required to make the package's authorization boundary true.
- **A private copy, subclass, or monkeypatch of Django's `MultiPartParser`.** Django owns
  multipart framing, limits, and file streaming outright
  ([Decision 17](#decision-17--multipart-control-fields-stay-django-parsed-behind-a-strict-loss-detection-guard)).
- **Reintroducing a Channels HTTP mode as an "advanced transport".** This spec declines it
  ([Decision 2](#decision-2--http-dispatches-directly-to-a-required-consumer-supplied-django-asgi-application);
  the rejected alternatives live in [the rationale companion][rationale-d2]).
- **A new [`DjangoType`][glossary-djangotype] `Meta` key.** Transport configuration is not
  type configuration; `DEFERRED_META_KEYS` is untouched.
- **A `channels` extras group or a hard dependency.** `channels` stays soft
  ([`spec-041`][spec-041] Decision 5). The Django view is a
  [hard-dependency][glossary-hard-dependency] surface and needs no guard at all.

## Borrowing posture

The router borrows upstream's WebSocket composition and deliberately **does not** borrow
its HTTP branch.

- **Borrowed, verbatim:** the WebSocket composition
  (`AllowedHostsOriginValidator(AuthMiddlewareStack(URLRouter([...])))`), the
  engine-owned consumers from `strawberry.channels`, and the `ProtocolTypeRouter`
  subclass shape. **Borrowed but not sufficient:** that composition validates `Origin` only,
  so the package wraps one more layer *outside* it
  ([Decision 19](#decision-19--a-django-backed-websocket-host-boundary-beside-channels-origin-check)).
  Channels' own validator is left untouched — the addition is a separate check for a
  separate question, never a replacement for or a re-implementation of theirs.
- **Deliberately not borrowed:** `strawberry_django.routers.AuthGraphQLProtocolTypeRouter`'s
  HTTP branch, its optional `django_application`, its prefix `url_pattern` shared across both
  protocols, and its constructor signature. Composition parity with an upstream whose HTTP
  branch bypasses Django's middleware would be parity with a defect — and [`GOAL.md`][goal]'s
  non-goal "a thin wrapper around `strawberry-graphql-django`" cuts against inheriting an
  unsafe boundary for migration convenience.
- **Borrowed from Django instead:** `get_asgi_application()`, the URLconf, `MIDDLEWARE`,
  and `HttpRequest.body`'s existing size checks — the declared-`CONTENT_LENGTH` one on
  every supported release, the buffered-size one on 5.2.x and from 6.0.4 — whose
  `RequestDataTooBig` surfaces as a `400` (see [Current state](#current-state)). Django's own
  documented ASGI arrangement is the shape; the package's contribution is the WebSocket
  composition plus the three package-owned bounds (body cap, UTF-8 wire, actor
  revalidation).
- **Borrowed from Strawberry:** `strawberry.django.views.GraphQLView` /
  `AsyncGraphQLView` are subclassed rather than reimplemented
  ([Decision 6](#decision-6--the-graphql-http-endpoint-is-a-package-owned-django-view-in-the-consumers-urlconf)).
  Both are part of the existing hard `strawberry-graphql` dependency, and their imports are
  the standard library, `asgiref`, `cross_web`, `django`, `strawberry.http`,
  `strawberry.subscriptions`, and their own `strawberry.django.context` sibling. No optional-import guard applies: `asgiref` is Django's own hard dependency, and
  every other name is already a hard dependency of this package.
- **`graphene-django` ships no ASGI/Channels helper**, so the honest-parity claim is
  parity *plus a documented divergence*, which per [Cookbook parity][glossary-cookbook-parity]
  is the class of change that migrates by recipe (the two-place setup) rather than by the
  import-only promise: the migration-guide symbol-equivalents row carries a **call-site
  change** alongside the import change.

## User-facing API

### The consumer's `asgi.py`

```python
# myproject/asgi.py
import os

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "myproject.settings")

from django.core.asgi import get_asgi_application

# Django is fully initialized here
django_asgi = get_asgi_application()

from django_strawberry_framework.routers import DjangoGraphQLProtocolRouter

from myproject.schema import schema

application = DjangoGraphQLProtocolRouter(
    schema,
    # REQUIRED
    django_application=django_asgi,
)
```

### The consumer's URLconf (required for HTTP GraphQL)

```python
# myproject/urls.py
from django.urls import path

from django_strawberry_framework.views import DjangoGraphQLView

from myproject.schema import schema

urlpatterns = [
    # ... the rest of the project
    path("graphql/", DjangoGraphQLView.as_view(schema=schema)),
]
```

### The constructor

```python
DjangoGraphQLProtocolRouter(
    # the strawberry.Schema (extensions ride along)
    schema,
    # REQUIRED: get_asgi_application()
    django_application,
    *,
    # WebSocket-only, exact by default
    websocket_url_pattern=r"^graphql/?$",
    # class or factory; None -> the package default
    websocket_consumer_class=None,
    # seconds of accepted revocation delay
    websocket_revalidation_window=0.0,
)
```

### The view

```python
DjangoGraphQLView.as_view(
    schema=schema,
    # None -> the MAX_REQUEST_BODY_BYTES setting
    max_request_body_bytes=None,
    # every upstream strawberry.django.views.GraphQLView kwarg still applies:
    graphql_ide="graphiql",
    allow_queries_via_get=True,
    multipart_uploads_enabled=False,
)
```

`AsyncDjangoGraphQLView` is the async twin with an identical surface. The choice between
them follows the consumer's resolvers, not the transport: the async view for `async def`
resolvers (it runs a plain `def` resolver on the event loop, where reading the database
raises "You cannot call this from an async context"), the sync view for plain `def` ones (it
fails an `async def` resolver).

### The setting

```python
DJANGO_STRAWBERRY_FRAMEWORK = {
    # Cumulative request-body ceiling for the GraphQL HTTP path, in bytes.
    # None disables the package cap and leaves only Django's
    # DATA_UPLOAD_MAX_MEMORY_SIZE and the deployment-layer cap.
    "MAX_REQUEST_BODY_BYTES": 1_048_576,
}
```

### Consumer-visible behavior

- **The schema passes through untouched** on both protocols and in the view: a schema
  built with [`strawberry_config()`][glossary-strawberry_config] and
  [`DjangoOptimizerExtension`][glossary-djangooptimizerextension] keeps both.
- **HTTP path matching is Django's.** `path("graphql/", ...)` matches `/graphql/` and
  nothing else; `/graphql` is handled by `CommonMiddleware`'s `APPEND_SLASH`, and
  `/graphql-admin` / `/graphqlanything` reach the rest of the URLconf or `404`.
  [`docs/README.md`][docs-readme] "Transport" warns that an `APPEND_SLASH` redirect is a
  `301` most clients will not re-`POST` under `DEBUG=False`, and a `RuntimeError` rather than
  a redirect at all under `DEBUG=True`. Post to the trailing-slash URL, or declare
  both patterns deliberately.
- **WebSocket path matching is the router's, and is exact.** `r"^graphql/?$"` matches
  `/graphql` and `/graphql/` and rejects every prefix extension.
- **A body over the cap gets `413`** (a multipart form when it *declares* a length over the
  cap) with a `text/plain` reason, before `parse_json` and
  before schema execution — and, on a multipart request, before `request.POST`,
  `request.FILES`, `MultiPartParser`, or any upload handler, because the ordering is supplied
  either by the chain, where `GraphQLRequestBodyBoundaryMiddleware` is installed, or by the
  view itself, which is `csrf_exempt` on the outside and runs Django's CSRF check on the inside
  of the gate
  ([Decision 18](#decision-18--the-body-gate-runs-before-djangos-multipart-parser)). Three
  shapes can lose that order and still get the `413`: project middleware that reads
  `request.POST` first, a hand-written wrapper that drops the callback's attributes, and a
  callback that dispatches a view other than the one the chain prepared, whose own multipart
  check can follow the chain's CSRF parse.
  That exemption is an **ordering mechanism, not a CSRF bypass**: every request past the
  body boundary still undergoes Django's complete CSRF implementation.
- **Non-UTF-8 request JSON gets `400`** — the same controlled response malformed JSON
  already gets, on both package views, whatever `APPLY_UPSTREAM_PATCHES` says.
- **An integer literal longer than the interpreter's integer string conversion limit is
  unparsable JSON.** Wherever a request's JSON carries one — the body, the GET `variables` /
  `extensions` parameters, the multipart `operations` / `map` fields — both package views
  answer upstream's own `400`, whatever `APPLY_UPSTREAM_PATCHES` says; a WebSocket frame
  carrying one gets upstream's own non-JSON refusal from the package consumer
  ([Decision 9](#decision-9--the-strict-utf-8-wire-contract-is-enforced-by-the-package-view-its-own-body-source-one-strict-decode)).
- **Code on the event loop may read `request.user` under `AsyncDjangoGraphQLView`.** Once
  the body boundary admits a request, the async view evaluates Django's lazy `request.user` in
  one `sync_to_async` worker, so a plain sync resolver, or an `async def get_queryset` before
  its first `await`, running on the event loop reads an already-loaded actor instead of
  raising `SynchronousOnlyOperation` on a session-carrying request. A synchronous
  `get_queryset` does not run on the loop: `utils/querysets.py::apply_type_visibility_async`
  runs it in a `sync_to_async` worker, where it may read the database ([Decision 6](#decision-6--the-graphql-http-endpoint-is-a-package-owned-django-view-in-the-consumers-urlconf)).
- **A multipart `operations` / `map` control document must be effectively UTF-8 and must
  survive Django's decode intact**, or it gets the same controlled `400`: an explicit
  non-UTF-8 `charset` on the form is refused, and so is a value carrying Django's
  replacement marker `U+FFFD`. Ordinary browser `JSON.stringify` output — including genuine
  multibyte UTF-8 — is unaffected, and a client that genuinely needs a replacement character
  in its document sends the ASCII escape `\ufffd`
  ([Decision 17](#decision-17--multipart-control-fields-stay-django-parsed-behind-a-strict-loss-detection-guard)).
- **A revoked actor cannot admit another operation or emit another information-bearing
  operation frame over an open socket.** The connection is revoked and closed at whichever
  checkpoint notices first — the next operation's admission, or the next `next` / `data` /
  operation `error` frame an already-running subscription tries to send. Detection is
  event-boundary-driven: a socket sitting idle is not interrupted at the instant of the
  revocation, and it has no authorization capability while idle. A logout made elsewhere
  revokes only under a server-side session engine. From the decision onward
  no JSON frame reaches that socket — not the suppressed payload, and not the `complete` the
  ended operation would otherwise produce. Closes are not gated by revocation: a close the
  connection's message handling issues afterwards still passes the adapter's `close`, and what
  the client observes then depends on the server
  ([Decision 16](#decision-16--revocation-is-connection-scoped-and-gated-at-the-websocket-adapters-outbound-frame-seam)).
- **A WebSocket handshake is validated on `Host` *and* `Origin`, as two separate checks.**
  A hostile `Host` is denied against Django's own `ALLOWED_HOSTS` boundary before
  authentication or consumer construction; a cross-origin or missing `Origin` is denied by
  Channels' validator. Passing one never substitutes for passing the other
  ([Decision 19](#decision-19--a-django-backed-websocket-host-boundary-beside-channels-origin-check)).
- **Migration from upstream's router changes two places.** Both the `asgi.py` call site
  and the URLconf change:

  ```diff
  - application = AuthGraphQLProtocolTypeRouter(schema)
  + application = DjangoGraphQLProtocolRouter(schema, django_application=django_asgi)
  ```

  ```diff
  + from django_strawberry_framework.views import AsyncDjangoGraphQLView
  +
    urlpatterns = [
  +     path("graphql/", AsyncDjangoGraphQLView.as_view(schema=schema)),
    ]
  ```

  Upstream's HTTP branch runs Strawberry's async consumer, so `AsyncDjangoGraphQLView` is its
  like-for-like replacement for `async def` resolvers; a project whose resolvers are plain
  `def` mounts `DjangoGraphQLView` instead.

### Error shapes

- **`django_application` omitted entirely** — `TypeError` from Python's own signature
  binding, naming the missing parameter. Deliberate: a required parameter should fail as
  a required parameter.
- **`django_application=None` or a non-callable** — [`ConfigurationError`][glossary-configurationerror]
  at construction, naming the requirement and its security reason: that the `http`
  branch must be a Django ASGI application so GraphQL HTTP runs inside Django's middleware
  (host check, CSRF, security headers), and that the setup is
  `get_asgi_application()` plus the `urlpatterns` entry, naming `AsyncDjangoGraphQLView` for
  `async def` resolvers and `DjangoGraphQLView` for plain `def` ones. The explicit-`None` branch
  exists so a caller passing `None` gets that prose instead of a `TypeError`.
- **Body over the cap** — `413` with reason `"Request body exceeded the configured
  GraphQL request-body limit."`, raised by the body boundary before the view parses
  anything. Distinct from Django's own rejection when the consumer's
  `DATA_UPLOAD_MAX_MEMORY_SIZE` is the lower ceiling and fires first, which is a **`400`**
  `SuspiciousOperation` on both transports rather than a `413` (see
  [Current state](#current-state) for why the `413` branch in
  `ASGIHandler.create_request` is unreachable here) — both are correct, and the tests
  assert which one fired. The `413` is therefore the package's own signature.
- **Non-UTF-8 body** — `HTTPException(400, "Unable to parse request body as JSON")` for a
  strict-decode failure, or upstream's own `400` for a decodable-but-not-JSON payload such
  as BOM-less UTF-16 or a UTF-8 BOM. The reason string is upstream's own `parse_json`
  literal, reproduced verbatim rather than invented, so the two mechanisms are
  indistinguishable on the wire and no caller can attribute a rejection by message.
- **Integer literal past the interpreter's digit limit** — in any JSON document a package
  view parses, upstream's own `HTTPException(400, "Unable to parse request body as JSON")`,
  raised by upstream's `parse_json` itself; in a WebSocket frame, upstream's own
  non-JSON refusal (`4400` / `"WebSocket message must be valid JSON"` on
  `graphql-transport-ws`, the frame dropped on legacy `graphql-ws`), never the `1011`
  internal-error close. The package writes no status, reason or close of its own.
- **Multipart control document the endpoint refuses to decode** — the same
  `HTTPException(400, "Unable to parse request body as JSON")` as every other refused
  request document, raised before `parse_json` sees either value. Identical status and
  reason for every refusal cause (a non-UTF-8 declared `charset`, a non-UTF-8 encoding
  Django would decode with, and a `U+FFFD`
  in a decoded control value) and identical to a plain malformed-JSON rejection, for the
  same reason the nine encoding shapes share one response: a caller must not be able to
  attribute a rejection by message
  ([Decision 17](#decision-17--multipart-control-fields-stay-django-parsed-behind-a-strict-loss-detection-guard)).
- **Revoked actor on an open socket** — a **connection close**, code `4403`, reason
  `"Forbidden"`, on both protocols and at both checkpoints. No protocol-specific operation
  `error` frame precedes it: the actor is connection-scoped, so the close *is* the
  rejection, and the pending frame that triggered the gate is suppressed rather than sent.
  `4403` / `"Forbidden"` is upstream's own authentication-failure close on
  `graphql-transport-ws`, reproduced verbatim so every cause of a revocation
  closes identically and, on that protocol, identically to a connection `on_ws_connect` rejected
  ([Decision 16](#decision-16--revocation-is-connection-scoped-and-gated-at-the-websocket-adapters-outbound-frame-seam)).
  Exactly **one** such close is ever in flight, and the close is attempted a **bounded**
  number of times: if the transport refuses it the next security checkpoint retries once, and
  past that bound the connection is abandoned with the outbound gate still refusing every
  information-bearing frame — the refusal never depends on the close having reached the wire
  ([Decision 16](#decision-16--revocation-is-connection-scoped-and-gated-at-the-websocket-adapters-outbound-frame-seam)
  "The close is a state machine"). And once the revocation is decided **no further JSON frame
  is written** — not the pending payload, and not the end-of-operation `complete` upstream
  produces when the revoked operation's result loop ends. Closes are not gated by revocation: a
  close the connection's message handling issues afterwards still passes the adapter's `close`,
  and what the client observes then depends on the server.
- **Cross-origin or missing-`Origin` WebSocket handshake** — denied by
  `AllowedHostsOriginValidator` before the GraphQL protocol starts.
- **Hostile-`Host` WebSocket handshake** — denied by the package's
  `DjangoWebSocketHostValidator` before `AllowedHostsOriginValidator`, before
  authentication, and before the consumer is constructed. The denial carries no detail
  about why; Django's `DisallowedHost` message is the *only* exception normalized into a
  denial, and any other exception from the projection propagates so a genuine bug stays
  visible instead of being reported as a rejected host
  ([Decision 19](#decision-19--a-django-backed-websocket-host-boundary-beside-channels-origin-check)).
- **`channels` absent** — the install-hint `ImportError` at the consumer's
  `from django_strawberry_framework.routers import ...` line.
  `django_strawberry_framework.views` needs **no** `channels`, so a WSGI-only project adopts
  the whole HTTP half without touching the soft dependency.

## Architectural decisions

### Decision 1 — Spec filename and canonical naming

This spec lives at `docs/SPECS/spec-046-transport_security-0_0_14.md`: card NNN `046`, topic
slug `transport_security`, target version `0.0.14` with dots as underscores, per the
[`docs/SPECS/NEXT.md`][next] convention. The companion term ledger is
`docs/SPECS/appx/spec-046-transport_security-0_0_14-terms.csv`, and the companion **rationale**
file — [`spec-046-transport_security-0_0_14-rationale.md`][rationale], carrying the rejected
alternatives and the derivations for every decision below, keyed to the decision it belongs
to — is where this spec's deliberative layer lives. This document is the contract and states
only what is currently true.

*Naming derivation: [rationale companion, Decision 1][rationale-d1].*

### Decision 2 — HTTP dispatches directly to a required, consumer-supplied Django ASGI application

**Decision.** The router's `"http"` key is the consumer's Django ASGI application,
**directly**. No `URLRouter`, no `re_path`, no `GraphQLHTTPConsumer`, and no
`AuthMiddlewareStack` on the HTTP branch:

```python
{
    "http": django_application,
    # Decision 19
    "websocket": DjangoWebSocketHostValidator(
        AllowedHostsOriginValidator(
            AuthMiddlewareStack(URLRouter([re_path(websocket_url_pattern, consumer)])),
        ),
    ),
}
```

The router **does not instantiate, import, or route to `GraphQLHTTPConsumer`**. The GraphQL
HTTP endpoint is declared in the
consumer's Django URLconf
([Decision 6](#decision-6--the-graphql-http-endpoint-is-a-package-owned-django-view-in-the-consumers-urlconf)),
so it inherits the full `MIDDLEWARE` stack, `ALLOWED_HOSTS`, CSRF, security headers,
cache policy, and every consumer-authored middleware, with exactly one home for the
endpoint's URL.

There is no `AuthMiddlewareStack` on the HTTP branch: Django's own
`SessionMiddleware` + `AuthenticationMiddleware` do that job inside the stack the request
traverses, and doing it twice would layer a Channels-shaped scope actor underneath a
Django-shaped request actor on the same request. On the HTTP route this router serves the
actor is `request.user`: the
[Channels request adapter][glossary-channels-request-adapter] is a WebSocket-only shape
**in the package's own composition**, and
[`request_from_info`][glossary-request_from_info] resolves the plain `HttpRequest` on HTTP
exactly as it does for any WSGI deployment.

**What this does not remove.** The package does not *compose* a Channels HTTP GraphQL
route; it still *supports* one. `auth/sessions.py::Transport.CHANNELS_HTTP`,
`auth/sessions.py::classify_transport`'s `scope["type"] == "http"` arm, and the
`auth/mutations.py` resolve bodies' Channels-HTTP branches serve a consumer who mounts
`strawberry.channels.GraphQLHTTPConsumer` in their own `ProtocolTypeRouter`; that composition
simply does not come from this package, and the
[`ConfigurationError`][glossary-configurationerror] of
[Decision 3](#decision-3--django_application-is-required-omission-fails-at-construction-with-no-compatibility-fallback)
names the URLconf entry that serves GraphQL HTTP instead.
`tests/auth/test_mutations.py::_channels_router` is that consumer-mounted composition
([Decision 13](#decision-13--test-strategy-which-existing-tests-change-and-why)).

*Rejected alternatives: [rationale companion, Decision 2][rationale-d2].*

### Decision 3 — `django_application` is required; omission fails at construction with no compatibility fallback

**Decision.** `django_application` is a **required** constructor parameter, and there is
no GraphQL-only HTTP mode. Passing `None` explicitly, or any
non-callable, raises [`ConfigurationError`][glossary-configurationerror] at construction
with the message shape in [Error shapes](#error-shapes). There is no
`allow_insecure_http=True`, no deprecation period, and no silent degradation.

The router does **not** call `get_asgi_application()` itself. The consumer calls it at
the normal point in `asgi.py` — after `DJANGO_SETTINGS_MODULE` is set and before the
schema import — and passes the result in.

**Why deriving it internally is wrong.** `get_asgi_application()` calls
`django.setup()`, so *when* it runs is load-bearing: calling it inside the router
constructor would place Django initialization after the consumer's schema import (which
itself imports models and calls `finalize_django_types()`), producing
`AppRegistryNotReady` for some consumers and working by accident for others depending on
import order in `asgi.py`. Requiring the parameter makes the ordering the consumer's
explicit, visible, documented decision — and Django's own ASGI documentation already
puts `get_asgi_application()` at exactly that point. Requiring it also makes the
security property *structural*: there is no code path in which HTTP is served without
Django.

**Why both a required parameter and an explicit-`None` check.** A required positional
parameter makes `DjangoGraphQLProtocolRouter(schema)` fail immediately, but Python's
`TypeError` cannot explain that the deployment was insecure. A caller passing
`django_application=None` binds the signature successfully and needs the
prose. Both paths therefore fail, with the second one explaining why.

*Rejected alternatives: [rationale companion, Decision 3][rationale-d3].*

### Decision 4 — `url_pattern` becomes `websocket_url_pattern`, with exact matching as the secure default

**Decision.** The WebSocket route is `websocket_url_pattern`, keyword-only, defaulting to
`r"^graphql/?$"`. It governs the WebSocket branch **only**; HTTP path matching belongs
entirely to the Django URLconf. There is no `url_pattern=` alias. The value must be a `str`
that compiles as a regular expression, checked at construction
(`routers.py::_validated_websocket_url_pattern`), because Django's `re_path` would otherwise
stringify a non-string into a route that never matches.

`r"^graphql/?$"` is anchored at both ends, so — with Channels' leading-slash strip —
`/graphql` and `/graphql/` match and `/graphql-admin`, `/graphqlanything`,
`/graphql/extra` do not: the URLs a WebSocket client uses, with no prefix overmatch.

*Rejected alternatives: [rationale companion, Decision 4][rationale-d4].*

### Decision 5 — Compatibility policy: an intentional alpha breaking change to a security boundary

**Decision.** The router's constructor is **intentionally not** byte-compatible with
`strawberry_django.routers.AuthGraphQLProtocolTypeRouter`: `django_application` is required,
the route keyword is `websocket_url_pattern`, and GraphQL HTTP requires a `urlpatterns` entry.
The difference is announced, migrated, and tested — not mitigated by a flag.

**What stays stable.** The
[`DjangoGraphQLProtocolRouter`][glossary-djangographqlprotocolrouter] symbol name and
import path, the [soft-`channels`][glossary-soft-dependency] guard and its install hints,
the [PEP 562 lazy export][glossary-pep-562-lazy-export] shape, the WebSocket composition
and its Origin semantics, the schema pass-through, and the package's
[Channels request adapter][glossary-channels-request-adapter] read path on WebSocket.

**The Host boundary is not a signature change.** The WebSocket composition carries an
**outer** wrapper
([Decision 19](#decision-19--a-django-backed-websocket-host-boundary-beside-channels-origin-check)),
so a handshake whose `Host` is not in `ALLOWED_HOSTS` is denied. That changes no signature,
import, or setting: a deployment whose `ALLOWED_HOSTS` is correct for HTTP sees no
difference, and one that does was accepting handshakes addressed to a host it never allowed.

*Rejected alternatives: [rationale companion, Decision 5][rationale-d5].*

### Decision 6 — The GraphQL HTTP endpoint is a package-owned Django view in the consumer's URLconf

**Decision.** The package ships `django_strawberry_framework/views.py` with
`DjangoGraphQLView` (subclassing `strawberry.django.views.GraphQLView`) and
`AsyncDjangoGraphQLView` (subclassing `AsyncGraphQLView`). The documented
`urlpatterns` entry names the package view, and it is the seam that carries the body cap.
It is a leaf-module import — `from django_strawberry_framework.views import
DjangoGraphQLView` — never a package-root export, matching the established posture for
every integration surface (`routers.py`, `middleware/debug_toolbar.py`,
`extensions/`). Both views stay generic over Strawberry's `Context` and `RootValue` type
variables (`strawberry.http.typevars`, each defaulting to `None`) exactly as the upstream
views are, so a consumer whose `get_context` returns its own context type subclasses
`DjangoGraphQLView[MyContext, None]` (or the async twin) and the override type-checks.

The subclass adds **one subject** on both transports — the raw request body — plus, on the
async view alone, the evaluation of the request actor; it inherits everything else. The body
subject is two questions: how many of the body's bytes will be processed (the
cumulative cap,
[Decision 7](#decision-7--the-app-level-body-cap-lives-in-the-package-django-view-counted-not-declared))
and how those exact bytes become text (the strict UTF-8 wire contract,
[Decision 9](#decision-9--the-strict-utf-8-wire-contract-is-enforced-by-the-package-view-its-own-body-source-one-strict-decode)).
Answering them takes **six** overridden hooks; where each decision body sits, and which three of
the six are hosted on the mixin itself rather than declared per view, are stated once under
*Helper-reuse obligations (DRY)*.

The async view's second subject is the request actor. Django's `AuthenticationMiddleware`
leaves `request.user` a `SimpleLazyObject` whose first read loads the session and the user
row, and under the async view a plain sync resolver, or an `async def get_queryset` that reads
the actor before its first `await`, runs on the event loop, where that read raises
`SynchronousOnlyOperation` (a synchronous `get_queryset` runs in a `sync_to_async` worker,
`django_strawberry_framework/utils/querysets.py::apply_type_visibility_async`).
`django_strawberry_framework/views.py::AsyncDjangoGraphQLView.run` therefore evaluates the
proxy once, through `django_strawberry_framework/views.py::_evaluate_request_user` in one
asgiref `sync_to_async` worker, after the
body boundary and before CSRF and execution. It evaluates the proxy in place, by reading
`is_authenticated`, rather than assigning `await request.auser()`: before Django 6.1 the
synchronous `login` replaces `request.user` but not `request.auser`, so a primed `auser` cache
would keep answering the pre-login actor for the rest of a request in which a project called
it (the package's own `login` field sets both, [`spec-040`][spec-040] Decision 11). A request without
`AuthenticationMiddleware` has no `user`, and its worker runs the CSRF check alone
([Decision 18](#decision-18--the-body-gate-runs-before-djangos-multipart-parser)); a failure inside the evaluation
(a session or user store outage) propagates. The sync view needs no counterpart, because its
resolvers already run in a sync context.

Every upstream kwarg (`graphql_ide`, `allow_queries_via_get`,
`multipart_uploads_enabled`) keeps working, unchanged, so the
regression proving `graphql_ide=None` and `allow_queries_via_get=False` are supported
is a proof about the shipped surface rather than about a package reimplementation.

*Rejected alternatives: [rationale companion, Decision 6][rationale-d6].*

### Decision 7 — The app-level body cap lives in the package Django view, counted not declared

**Decision.** `DjangoGraphQLView` / `AsyncDjangoGraphQLView` enforce a cumulative
request-body ceiling before `parse_json` and before schema execution:

1. **Declared over-limit rejects immediately.** If `CONTENT_LENGTH` is present and
   exceeds the limit, return `413` without reading the body.
2. **Actual bytes decide otherwise.** For a non-multipart request, measure the received
   body and reject at `413` if it exceeds the limit — a `Content-Length` that is absent or
   lying cannot buy a larger body. The measurement never materializes the body it may be
   about to refuse (see below). On WSGI Django's `LimitedStream` truncates reads at the
   declared length, so the declared value cannot understate what the application receives;
   on ASGI the spooled body file is measurable outright, so the refusal costs no allocation
   at all.
3. **Multipart is bounded by declaration plus Django's parser, not by materializing the
   body.** For a multipart request the view applies step 1 and then hands off to Django's
   `MultiPartParser` rather than reading `request.body` — reading it would force the whole
   payload into memory and defeat Django's streaming upload handlers, breaking the
   [`Upload` scalar][glossary-upload-scalar] path this package ships. Per-file count,
   per-file size, and aggregate size are [`DONE-047-0.0.14`][kanban]'s;
   this card's contract for multipart is the declared-size gate plus an explicit
   statement of what it does and does not bound. The gate precedes Django's parser except in
   the three shapes [Consumer-visible behavior](#consumer-visible-behavior) names. See
   [Decision 18](#decision-18--the-body-gate-runs-before-djangos-multipart-parser).
4. **The limit is configured once, overridable per mount.** `MAX_REQUEST_BODY_BYTES` in
   `DJANGO_STRAWBERRY_FRAMEWORK`, overridden by a `max_request_body_bytes=` view kwarg —
   the constructor > setting > default precedence of the
   `NESTED_CONNECTION_STRATEGY` knob. **The package default is `1_048_576`
   (1 MiB)** — the "default" rung of that ladder, and the value the settings example above
   shows: a GraphQL request body is a query document, so its legitimate size sits orders of
   magnitude below Django's upload-shaped 2.5 MB `DATA_UPLOAD_MAX_MEMORY_SIZE`. It is stated
   once in the package, in `conf.py`'s reader, and the view never restates it. `None`
   disables the package cap explicitly; a `None` *kwarg*, by contrast, means "this mount did
   not override anything" and defers to the setting, so a single mount cannot disable a cap
   the project has set.

**Method scoping, stated because steps 2 and 3 split on it.** The limit is resolved on every
request, so a misconfigured mount fails loud on `GET` too, but it bounds nothing on a `GET`:
this endpoint reads no body for one. Which of steps 2 and 3 a body-bearing request takes is
then decided by a single named discriminator, `views.py::_is_multipart_form_post`, true only
for a `multipart/form-data` **POST** — `HttpRequest._load_post_and_files` installs an empty
`QueryDict` without consulting the content type at all unless the method is `"POST"`. So a
stale `multipart/form-data` `Content-Type` on any other method describes a form Django will
never parse, and such a request takes step 2 and is **counted like any other body** — the
stricter direction — rather than being handed off under step 3. Naming the discriminator once
is also what stops this carve-out and
[Decision 17](#decision-17--multipart-control-fields-stay-django-parsed-behind-a-strict-loss-detection-guard)'s
encoding guard drifting apart on a request shape.

**How the body is measured, and why not `len(request.body)`.** `HttpRequest.body` performs
an unbounded `self.read()` into one `bytes` value, so counting it would detect an
over-limit body only *after* the attacker-sized allocation the cap exists to prevent — and
on ASGI that read also copies back a `SpooledTemporaryFile` that
`ASGIHandler.read_body` may already have rolled to disk, synchronously, on the event loop
for `AsyncDjangoGraphQLView`. Django's own `body` narrows that window by size-checking a
seekable stream first on the 5.2.x series and from 6.0.4; **Django 6.0.0 through 6.0.3 carry
no such check**, which is precisely where the package's counted bound has to stand alone. So the cap asks a question
instead of reading a body, in descending order of cheapness. A body an earlier middleware
already cached is measured from that cache and still refused — the allocation cannot be
undone, but processing it can be. A measurable stream (the ASGI spool) is size-probed with
`seek` / `tell`, its original position restored, with **nothing read** — and it is the
probe's *answer* that is judged, not merely its arithmetic: a count of zero or less is a
measurement failure, never an empty body, so the request falls through to the bounded read
below. Zero is the one answer a size probe must not be believed on, because the cap reads
it as "within the limit" while nothing has been read, which hands the request straight to
`HttpRequest.body` with no package bound at all — and on Django 6.0.0 through 6.0.3 that
property's only ceiling is the `CONTENT_LENGTH` this cap exists precisely not to trust. A
stream the probe
cannot answer for (genuinely non-seekable, or refused as above) is read through
`request.read` — so Django keeps its own bookkeeping — in bounded chunks to at most
`limit + 1` bytes, one byte more than the largest legal body
and the least information that distinguishes "exactly at the limit" from "over it". Over
the limit the collected chunks are never joined and the remainder is left unread, so a
refusal holds at most those `limit + 1` bytes and never copies them. Under it, the bytes are
handed back as a *stream* — the consumed stream closed, a rewound `BytesIO` over the same bytes
installed, `_read_started` reset to the `False` the request was constructed with — never by
pre-filling `request._body`, so `HttpRequest.body` still runs in full and Django's own
ceiling still fires exactly where it always did. Two states are unmeasurable, and the cap
defers rather than guessing: a synthetic `HttpRequest` that carries no `_stream` at all,
and a stream some other component already read from without caching `_body` — where
`HttpRequest.body` itself raises `RawPostDataException`, so nothing downstream can process
that request either and there is no bypass left to close. All three private attributes live
in **one** module, `_request_body.py`, which hands the view a single boolean: the
version-divergent knowledge is the risk, so it is single-sited beside the documented Django
contract it depends on rather than spread across the two view classes.

**An unmeasurable stream goes to the bounded read.** The size probe answers a count or
nothing: a stream that declares itself unseekable, a `tell()` that raises `OSError`
(`io.UnsupportedOperation` is one), or a probed count of zero or less sends the
request to the bounded read; a position or end that is not an `int` raises `TypeError`. A count of zero or
less is a measurement failure, not an empty body: verifying a zero costs exactly one `read`,
so the fail-safe direction is affordable, and a genuinely empty body is still allowed — by
measurement rather than by assumption. The stream is Django's own (the ASGI spool or WSGI's
`LimitedStream`) or one a consumer middleware installed, which is trusted application code,
so any other error from the probe's calls into it propagates.

**The bounded read is guarded against a broken client.** A stream `OSError` from
`request.read`, which Django re-raises as `django.http.request.UnreadablePostError`, the
consumed stream's `close`, and the replacement stream installed in its place failing all mean
the same thing — the package cannot prove this body is within the limit — so all of them
produce the same **fail-closed** answer and the same controlled rejection, with one
operator-side `WARNING` carrying the traceback because the wire deliberately cannot say why.
The shape is not exotic: an ordinary client that hangs up mid-POST raises
`UnreadablePostError`, which would otherwise propagate through
`views.py::_RequestBodyBoundaryMixin` and past upstream's `except HTTPException` as a `500` —
the *response* and the *attribution* wrong rather than a hole, which is why the answer is
this module's documented `bool`, not a new exception type. A partially collected prefix is
dropped with the request rather than installed: `_read_started` stays `True` and `_body` is
never written, so anything that did reach for the body would get Django's own
`RawPostDataException`, never a fragment of a body nobody sent. `BaseException` stays uncaught,
so cancellation and process control still propagate.

**Why its own key rather than `DATA_UPLOAD_MAX_MEMORY_SIZE`.** Django's knob is
project-wide and shared with file uploads: a project that raises it to accommodate an
upload endpoint silently raises the GraphQL body ceiling to match. A GraphQL request body
is a *query document*, whose legitimate size is orders of magnitude smaller than a file
upload, so the two want different numbers. Django's knob is also not a package contract
— the package cannot test "our limit holds" against a value the consumer owns for
unrelated reasons. Both still apply, and whichever is lower wins; the tests assert which
one fired.

**Why the view rather than earlier.** No application-level cap can prevent the ASGI
server or Django's `read_body` from *receiving* the bytes — `read_body` drains the whole
request into a spooled temporary file before any cap is evaluated, and no application code
can change that. What the view *can* guarantee, and
does, is that the application never parses, allocates a document from, or executes a
schema against an over-limit body (for a multipart form, one that declares a length over the
limit: item 3), and that the rejection is a tested package contract
with a controlled `413`. The un-fixable half is [Decision 8](#decision-8--the-deployment-layer-cap-is-a-co-requirement-not-an-alternative).

*Rejected alternatives: [rationale companion, Decision 7][rationale-d7].*

### Decision 8 — The deployment-layer cap is a co-requirement, not an alternative

**Decision.** An explicit reverse-proxy / ASGI-server body cap is a **required** part of the
deployment contract, with concrete directions (`client_max_body_size` on nginx, and the
statement that **the package relies on no ASGI server's body cap** — Daphne, the server
verified, ships no total-request-body limit: its size knobs bound WebSocket messages and
frames rather than an HTTP body, and its request-buffer size controls fragment delivery rather
than total accepted body). Naming one of those knobs as if it capped the body would hand
the reader exactly the false comfort this decision exists to remove: the proxy line is
load-bearing **because** the package assumes the layer below the application supplies
nothing.
Routing through Django restores the authoritative middleware lifecycle but **does not**
provide every transport resource bound, and the package's view cap bounds what the
application *processes*, not what the server *accepts*.

**Two surfaces.**

- **The code documentation**: `conf.py`'s `MAX_REQUEST_BODY_BYTES` key comment (the surface a
  consumer reads while configuring the key) and `views.py`'s cap-contract docstring on
  `_RequestBodyBoundaryMixin` (the surface a consumer reads while mounting the view) each
  state that the deployment-layer cap is required *alongside* the package cap, never an
  alternative to it.
- **The consumer-facing prose**: the [`docs/README.md`][docs-readme]
  transport guidance, where the concrete directive lives, together with the multipart
  carve-out (on a multipart **POST** — the one request shape
  `views.py::_is_multipart_form_post` admits — the bound is the declaration plus Django's
  `MultiPartParser`, not a byte count; a multipart content type on any other method takes
  the counted path like any other body, per
  [Decision 7](#decision-7--the-app-level-body-cap-lives-in-the-package-django-view-counted-not-declared)'s
  method scoping, and the carve-out must be stated with that scope so a reader cannot read
  the looser half as the whole rule) — and, alongside it, the statement that the
  declared limit precedes the parser and upload handlers, with the three shapes that can lose
  that order ([Consumer-visible behavior](#consumer-visible-behavior)).

**Why this is a decision and not a documentation footnote.** The most likely failure is not
a code bug — it is a reader concluding "routing through Django bounds the body." Django's
`ASGIHandler.read_body` refutes that in source: it buffers the full
request, rolling to disk past `FILE_UPLOAD_MAX_MEMORY_SIZE`, *before* `HttpRequest.body`
evaluates any limit. So an unbounded request still consumes bandwidth and disk on a
Django-routed deployment. Naming that boundary explicitly, in a numbered decision, is
what keeps the two layers from collapsing into one in the reader's head.

*Rejected alternatives: [rationale companion, Decision 8][rationale-d8].*

### Decision 9 — The strict UTF-8 wire contract is enforced by the package view: its own body source, one strict decode

**Decision.** `views.py::_RequestBodyBoundaryMixin.parse_json` decodes `bytes` input with
**strict UTF-8** and then delegates with `super()` to upstream's `parse_json`, which stays
the only JSON parser in the path. A `UnicodeDecodeError` from that decode becomes
`HTTPException(400, "Unable to parse request body as JSON")` — upstream's own literal,
reproduced verbatim. A `str` input (the GET query-param path and the multipart
`operations` / `map` form fields, all of which Django has already decoded) passes through
**untouched, by identity**, and `_RequestBodyBoundaryMixin.parse_query_params` keeps the
body-envelope check off the two query-param sites.

**Scope, stated so the decode is not read as more than it is.** This decision governs the
one document the package receives as *bytes*: the `application/json` request body. It is
**not** a wire-encoding contract for multipart, and cannot be, because Django decodes
multipart field data — with `force_str(..., errors="replace")` — before the package is
handed anything: `operations` and `map` arrive as `str` with every decode failure already
collapsed to `U+FFFD`, so a `str` pass-through here is the only correct behavior and a
strict decode here would have nothing left to be strict about. The multipart control
documents get their own boundary, one step earlier, in
[Decision 17](#decision-17--multipart-control-fields-stay-django-parsed-behind-a-strict-loss-detection-guard).
The two together are what makes Goal 4's "one wire encoding" true of every JSON document
a request *body* carries; this decision alone governs the ordinary JSON body, and neither
governs the GET query-string parameters (Method scope, below). The mixin sits first in both
views' bases, so it is the MRO owner of `parse_json` for the sync and async view alike:
one method, both transports, no duplication and no possible drift.

**The bytes have to arrive undecoded, and that half is the view's too.** A decode the
bytes never reach is not an enforcement, and on the sync transport they do not reach it by
default: upstream's `cross_web.DjangoHTTPRequestAdapter` UTF-8-decodes inside a
*property*, so `parse_json` is never entered with `bytes` at all and the
`UnicodeDecodeError` raised there escapes `dispatch`'s `except HTTPException` as an
unhandled `500` — the original upstream bug. The package view therefore supplies its own
body source: `views.py::_RawBodyRequestAdapter`, a one-property subclass of that same
adapter returning raw `self.request.body`, installed through `request_adapter_class` —
upstream's own per-view seam, the class attribute every integration sets, and the single
place `strawberry.http.sync_base_view` decides who answers `request_adapter.body`.
Subclassing keeps every other adapter member upstream's. The async view needs no counterpart —
`AsyncDjangoHTTPRequestAdapter.get_body` already hands over the raw bytes, which is exactly
the contract the sync subclass reproduces — and a test pins that asymmetry so it cannot
silently become a gap.

A consumer who mounts **Strawberry's own** view keeps upstream's adapter and upstream's
`parse_json`, so an undecodable body is upstream's unhandled `500` there. The package view's
`parse_json` also owns the rest of the malformed-body contract: a document nested past the
parser's C stack (`RecursionError`, which upstream's `except json.JSONDecodeError` misses)
gets the same `400`, and a parsed body that is not a GraphQL-over-HTTP envelope (a JSON
scalar, or an array holding a non-object, which upstream's `parse_http_body` reaches with
`.get("query")`) gets a controlled `400`. The *success* set narrows on the package view.

**The declared half: a `charset` this endpoint will not honour is refused at the boundary.**
The strict decode governs the bytes; `views.py::_RequestBodyBoundaryMixin
._enforce_body_charset_declaration` governs what the client *said* about them. One byte
sequence must not be `é` to this view and two Latin-1 characters to any hop that honours the
declaration, so a request declaring an encoding this endpoint will not decode with is refused
rather than having its bytes silently reinterpreted. The contract:

- **Absent is not a declaration**, and is the overwhelmingly common case. It passes, leaving
  the strict decode as the only encoding contract — which is the stronger one, because it
  inspects the bytes rather than a header.
- **Anything present must canonicalize to UTF-8.** Every alias Python's codec machinery
  resolves to UTF-8 is accepted. `utf-8-sig` is **not**: it is a different codec, and its BOM is
  what [Decision 10](#decision-10--a-utf-8-bom-is-rejected) refuses. An unknown codec name is
  not either.
- **A refusal is the shared `HTTPException(400, "Unable to parse request body as JSON")`**, the
  same wire shape the strict decode's failure produces, so a client cannot distinguish which of
  the two encoding boundaries refused it.
- **Multipart is excluded here** and belongs to the narrower owner in
  [Decision 17](#decision-17--multipart-control-fields-stay-django-parsed-behind-a-strict-loss-detection-guard):
  Django consults the declaration itself on that path, and the package's business there is loss
  detection on the control documents.

**Method scope, with its consequences stated rather than discovered.** The guard is skipped
for `GET` only — deliberately the same scope as
`django_strawberry_framework/views.py::_enforce_request_body_limit`'s, so the two body
boundaries do not disagree about which requests they govern. The consequence is that a method
carrying an unhonourable `charset` which this endpoint does not serve is refused with `400`
before method routing decides anything, where upstream would have answered `405`. The
direction is stricter and the reason string is shared, which is why the scope agrees with the
cap's rather than being widened to enumerate methods. The other consequence is on `GET`
itself: the endpoint reads no body there, yet Django still promotes a usable declared `charset`
onto `request.encoding`, and a WSGI request decodes its whole query string with it, so a WSGI
`GET` declaring `charset=iso-8859-1` executes `variables` decoded as Latin-1. Django's
query-string decode also turns an undecodable percent-escape into `U+FFFD` rather than refusing
it. Every query-string parameter, `operationName` as much as `query` / `variables` /
`extensions`, is therefore outside the strict UTF-8 wire contract.

**Nothing on this path is gated.** `APPLY_UPSTREAM_PATCHES` gates only the package's Relay
connection-page rebind (`_strawberry_patches.py::apply`, dispatched from
`apps.py::DjangoStrawberryFrameworkConfig.ready` at Django app load, the
[Django `AppConfig`][glossary-django-appconfig] seam). The wire contract and the
malformed-body refusals are view-owned code, both halves of the decode included: a policy is
only as ungated as the least-owned step on the path to it, and the path to the decode runs
through the body source. A consumer who deliberately mounts
`strawberry.django.views.AsyncGraphQLView` instead keeps upstream's own RFC 8259 `bytes`
auto-detection; upstream's sync `GraphQLView` decodes the body as UTF-8 in its request adapter,
before the parse, so it auto-detects nothing.

**Which docs, by surface.** The code documentation sits in two places, one per half, plus
`_json_decode.py`'s module docstring for the digit-limit refusal. `views.py`'s `parse_json`
docstring carries the decode and the malformed-body refusals; `_RawBodyRequestAdapter`'s
docstring carries the other half — what upstream's property-scoped decode costs, why
`request_adapter_class` is the seam, and why the class is scoped to the package view.

**An integer past the interpreter's digit limit is answered through upstream's decode seam,
on the view.** `json.loads` refuses an integer literal longer than CPython's integer string
conversion limit (`sys.get_int_max_str_digits`, 4,300 digits by default, present from
3.10.7 on and configurable per process) with a plain `ValueError`, not a
`json.JSONDecodeError`, wherever the literal sits in a document. Strawberry decodes every
JSON document a request carries through one method, `BaseView.decode_json` (`json.loads` in
every supported release): `parse_json` reaches it for the body, the GET `variables` /
`extensions` parameters and the multipart `operations` / `map` fields, and the Channels
adapter's `iter_json` reaches it for incoming WebSocket text messages. Both callers answer a
`JSONDecodeError` and nothing else. `views.py::_RequestBodyBoundaryMixin.decode_json`
(both views) and the package consumer's `decode_json`
(`consumers.py::build_revalidating_consumer_class`) delegate with `super()` through
`_json_decode.py::decode_json`. The helper re-raises an exception of exactly `ValueError`
from the decode chain as `json.JSONDecodeError` and preserves the original on `__cause__`.
This includes a cooperating consumer decoder's own plain `ValueError`. Subclasses such as
`JSONDecodeError` and `UnicodeDecodeError` pass through as raised. Upstream answers the
translated error as unparsable JSON. HTTP uses its own `400` and literal.
`graphql-transport-ws` closes with `4400`, and legacy `graphql-ws` drops the message.
It is answered in the decode seam rather than in `parse_json` for two reasons: the
package's resource policy names this limit as what bounds an integer a request carries and
says such a request is refused as malformed input (spec-047 Decision 13), on every transport;
and the WebSocket never enters `parse_json`, so only the decode seam reaches both transports.
A consumer who mounts Strawberry's own view or injects its own WebSocket consumer keeps
upstream's answer. The `RecursionError` translation stays in `parse_json`: the WebSocket's
loop containment already answers it on that transport.

**Measured behavior** (verified, not assumed — the full shape set for an
`application/json` **request body**, so no reader has to infer a sibling's behavior from a
named one; the multipart control-document shapes are tabulated separately in
[Decision 17](#decision-17--multipart-control-fields-stay-django-parsed-behind-a-strict-loss-detection-guard)):

| request body | strict `decode("utf-8")` | `json.loads(str)` | outcome |
|---|---|---|---|
| plain UTF-8 (ASCII or multi-byte) | ok | ok | **success** |
| UTF-16 with BOM | `UnicodeDecodeError` | — | `400` at the decode |
| UTF-32 with BOM | `UnicodeDecodeError` | — | `400` at the decode |
| an invalid UTF-8 byte inside otherwise-JSON | `UnicodeDecodeError` | — | `400` at the decode |
| raw binary | `UnicodeDecodeError` | — | `400` at the decode |
| UTF-16-LE without BOM | ok | `JSONDecodeError` | `400` at `json.loads` |
| UTF-16-BE without BOM | ok | `JSONDecodeError` | `400` at `json.loads` |
| UTF-32-LE without BOM | ok | `JSONDecodeError` | `400` at `json.loads` |
| UTF-32-BE without BOM | ok | `JSONDecodeError` | `400` at `json.loads` |
| UTF-8 with BOM | ok | `JSONDecodeError` | `400` at `json.loads` |

Every non-UTF-8 form therefore reaches a `400` through **one** rejection branch, not nine:
the four undecodable shapes ride the single `except UnicodeDecodeError` the boundary owns,
and the other five are refused by upstream's own parser with no package branch at all. The
authoritative split across the nine rejected shapes is
**4 `UnicodeDecodeError` / 5 `json.JSONDecodeError`**: the BOM'd multi-byte
forms carry a BOM that is not valid UTF-8, while the BOM-less multi-byte forms of an ASCII
document, the ones tabulated, decode into NUL-studded text that only the parser refuses
(non-ASCII text can make them undecodable too). Status and message are
identical across all nine — deliberately, so one byte sequence has one interpretation at
every hop — which makes `__cause__` the only thing that records which mechanism fired, and
the only way a test can pin the five **inherited** rejections against a future `json`
that tolerated them.

*Rejected alternatives: [rationale companion, Decision 9][rationale-d9].*

### Decision 10 — A UTF-8 BOM is rejected

**Decision.** A leading UTF-8 BOM (`EF BB BF`) makes the request a `400`. The package
does **not** strip it, and does not decode with `utf-8-sig`.

**Why reject.** RFC 8259 §8.1 says implementations MUST NOT add a BOM and **MAY** ignore
one — permission, not obligation — so both directions are conformant and the choice is
ours to justify. Three reasons decide it. (a) It is the direct consequence of the strict
decode: a BOM'd body decodes to a `str` beginning `\ufeff`, which `json.loads` rejects,
so rejection needs zero extra code and no lenient branch whose behavior could drift from
the declared contract. (b) Accepting-and-stripping re-creates precisely the parser
differential the wire contract exists to close: a proxy, WAF, access log, or body scanner
that does not
strip the BOM sees a different document than the application does. Rejecting means one
byte sequence has one interpretation at every hop. (c) A GraphQL-over-HTTP request body
is machine-generated by a client library, not a hand-saved text file; a BOM signals a
misconfigured client, and a `400` is the fastest way for that client's author to find
out.

*Rejected alternatives: [rationale companion, Decision 10][rationale-d10].*

### Decision 11 — A WebSocket consumer-class/factory injection seam, with a revalidating package default

**Decision.** The router takes `websocket_consumer_class=None`, accepting a
`GraphQLWSConsumer` subclass **or** a factory callable. A class must subclass
`GraphQLWSConsumer` and is mounted through its own `as_asgi(schema=schema)`; a factory is
called as `factory(schema=schema)` and must return the ASGI application to mount. Anything
else — a class that is not a `GraphQLWSConsumer` subclass, or a non-callable — is a
[`ConfigurationError`][glossary-configurationerror] at construction.

**A factory is validated on both halves of its contract, before anything is mounted.** The
*calling convention* is pre-bound with `.bind(schema=schema)` against the factory's own
signature, never the one a decorator reports through `__wrapped__`, before the factory is
invoked at all, with the binding `TypeError` preserved as `__cause__`; a factory whose signature
cannot be read (on Python 3.14 also one annotated with a name only a type checker imports) is
judged by the call instead. A subclass's `as_asgi` is called and validated the same way. The
*returned object* must then be callable, and a coroutine object — what an `async def`
factory returns — is `close()`d on the way out, because dropping it makes CPython emit an
unraisable "never awaited" `RuntimeWarning` from the collector at an unrelated moment, in
the consumer's process. What "a valid ASGI application" means at this seam is stated rather
than implied: **the object is callable, and it is not a Channels consumer**: neither a subclass
nor an instance of `channels.consumer.AsyncConsumer`, the base of every Channels consumer. The
application `as_asgi()` returns is a function that builds one consumer per connection, and a
consumer holds its connection's state. A consumer *instance* is callable, so mounted directly it
would serve every socket from one shared state, and an operation sent on one socket could run as
another socket's user; a consumer *class* would fail at every handshake. A subscripted class
passed as `websocket_consumer_class` (`GraphQLWSConsumer[None, None]`) is refused by the same
check: at run time it is not a class but a callable that builds one instance, so the router takes
it for a factory. ASGI conformance — accepting `(scope, receive, send)`, awaiting, emitting the
right events — is observable only by running a real connection through the object, which router
construction must not do, and an arity check on the result would falsely reject legitimate
`*args` middleware, `functools.partial` mounts, and callable instances whose `__call__` is a C
slot. So the validation converts every shape that *cannot* be an ASGI
application (`None`, a scalar, a mapping, a coroutine), and a consumer class or instance, into
an actionable `ConfigurationError` naming the contract, the factory, and the received value.
Any other callable is mounted as given: construction cannot tell whether it speaks ASGI or
keeps its connections apart, and nothing guarantees that one which does not will fail at the
handshake, so that much is the factory author's to get right. A `TypeError` raised from inside
a correct factory's body is never normalized — that is why the convention is pre-bound rather
than caught around the call.

`None` selects the package's own `GraphQLWebSocketConsumer`, a thin `GraphQLWSConsumer`
subclass that revalidates the session actor at both of
[Decision 16](#decision-16--revocation-is-connection-scoped-and-gated-at-the-websocket-adapters-outbound-frame-seam)'s
checkpoints. Whatever is injected, the router applies
`DjangoWebSocketHostValidator(AllowedHostsOriginValidator(AuthMiddlewareStack(URLRouter([...]))))`
around it — the
wrappers are the router's, not the consumer's, so an injected class **cannot** escape
**Host** validation (the package's own validator, delegating to Django's
`HttpRequest.get_host()`), **Origin** validation (Channels'
`AllowedHostsOriginValidator`), or **authentication** (`AuthMiddlewareStack`). Three
wrappers, three named checks — the Host half is
[Decision 19](#decision-19--a-django-backed-websocket-host-boundary-beside-channels-origin-check)'s
own boundary rather than a property of Channels' Origin validator. That structural
guarantee is the whole reason the seam is safe to offer — and it is a guarantee about the
*wrappers* only: the outbound-frame gate rides on the package's own consumer, so an injected
consumer opts out of it exactly as it opts out of the admission hooks. Later supported
Strawberry releases run an Origin check of their own in the consumer, after all three wrappers
(`AsyncBaseHTTPView._check_websocket_origin`: a missing `Origin`, one matching the raw
`Host` header, or a handshake carrying `Sec-Fetch-Site: same-origin` is admitted, anything else is
put to the `is_websocket_origin_allowed` hook).
The package consumer answers that hook `True`: Channels' validator has already admitted the
`Origin`, and a raw-header comparison would refuse a `Host` that Django's `get_host()`
admits (a trailing dot, `X-Forwarded-Host`, a server-supplied name). An injected consumer
keeps upstream's answer, so it may refuse a cross-origin handshake the router admitted and
can never admit one the router refused.

**Where the revalidation hooks in, and why not `get_context`.** Strawberry's
`GraphQLWSConsumer.get_context` is called **once per connection**, inside
`AsyncBaseHTTPView.run`, before either protocol handler's message loop starts — so it is
not a per-operation seam. The per-operation **admission** entries are
`BaseGraphQLTransportWSHandler.handle_subscribe` and the `graphql_ws` sibling's
`handle_start`, reachable through the `graphql_transport_ws_handler_class` /
`graphql_ws_handler_class` class attributes on the view. The package's consumer points
those at two subclasses whose admission hook is three lines each: await one shared package
function, return without admitting the operation if it refused, otherwise delegate with
`super()`. The revalidation logic is single-sited in that function;
the per-protocol subclasses carry no revalidation logic of their own. Each also carries an `__init__` that
delegates with `super()` and then calls one shared installer for the stop-aware result source
([Decision 16](#decision-16--revocation-is-connection-scoped-and-gated-at-the-websocket-adapters-outbound-frame-seam)
"How a revoked operation stops") — the same single-siting rule, and the reason a mechanism
that has to serve both protocols is spelled once rather than twice.

Admission is only **half** the boundary. An admitted subscription iterates its result
source inside one task and never
returns through `handle_subscribe`, so an admission hook cannot stop an *already-running*
operation from emitting results after its actor is revoked. The second checkpoint — a gate
on the outbound frame, installed through the consumer's `websocket_adapter_class` — is
[Decision 16](#decision-16--revocation-is-connection-scoped-and-gated-at-the-websocket-adapters-outbound-frame-seam),
and it is what makes the revalidation contract whole. Everything below in this
decision describes the admission checkpoint; read it together with Decision 16, which owns
the second checkpoint, the shared connection state, and the failure response both
checkpoints produce.

**What the revalidation does.** It reloads the session and resolves the actor for the
scope, writes the refreshed actor back onto `scope["user"]`, and — when the session is no
longer valid (its server-side record gone, the session expired, the user disabled or
deleted, the password rotated) — revokes and closes the whole connection
([Decision 16](#decision-16--revocation-is-connection-scoped-and-gated-at-the-websocket-adapters-outbound-frame-seam)),
rather than failing one operation and leaving the socket authorized. The reload
goes through `channels.auth.get_user`, reused verbatim rather than reimplemented, over a
store the deployment's `SESSION_ENGINE` resolves — and that resolution is read from
`utils/sessions.py::session_store_class`, **outside** the `auth` package. `auth` is
structurally opt-in ([`spec-040`][spec-040] Decision 3) and its `__init__` eagerly imports
`.mutations` / `.queries`, so reaching the resolver through `auth.sessions` would make the
first authenticated operation on a socket import and register the whole GraphQL auth
subsystem, on the event loop, to read one settings string. Hosting the expression in
`utils/` — which the transport layer and the auth layer both already depend on — keeps one
expression for the engine and leaves `auth` opt-in. Writing
back is what makes the rest of the package compose for free: the
[Channels request adapter][glossary-channels-request-adapter] reads
`scope["user"]`, so every surface reached through
[`request_from_info`][glossary-request_from_info] — the
[`get_queryset` visibility hook][glossary-get_queryset-visibility-hook]'s user reads,
[`DjangoModelPermission`][glossary-djangomodelpermission], the
[`FilterSet`][glossary-filterset] / [`OrderSet`][glossary-orderset]
`check_<field>_permission` input gates, and the
[auth-mutation][glossary-auth-mutations] `current_user` path — observes the actor of
the last checkpoint with **no change to `utils/permissions.py`**.

**Reading the user inside an event returns the actor of the last checkpoint that read the
session, however long ago that was.** The outbound checkpoint runs once the event's fields are
resolved, so on an idle socket the first event after a user's own row changes (`is_staff`, a
tenant key) is still resolved with the old row, and its frame goes out if the session is valid.
The change is seen by the first event resolved after a checkpoint has read it: the following
event under a window of `0.0`, later while a positive window still reuses a validation. A
**revoked** actor is different: the checkpoint that reads the session refuses the frame, so
under `0.0` not even that first event is sent, and under a positive window frames stop at the
first checkpoint after the window runs out. A hook or resolver that must see a change on the
first event queries the user's row itself, by the actor's key. `has_perm` caches its answers on
the actor object, so a removed permission can show for as long unless it is asked of a newly
queried user.

Two boundary cases the contract states rather than leaves emergent. A connection that has
never carried an authenticated actor has no session actor to revalidate, so it passes through
with no session read at all: only an authenticated socket pays the cost. A connection that was
authenticated and whose scope actor has become anonymous (a same-connection `logout`) is
refused, also with no session read, and closed. And `scope["user"]` is
**never** downgraded to anonymous on a failed validation — the stale actor stays exactly
where it was. A revoked session must not quietly become an anonymous one that keeps
executing, and the invariant still matters after
[Decision 16](#decision-16--revocation-is-connection-scoped-and-gated-at-the-websocket-adapters-outbound-frame-seam)
closes the socket, because the close is not instantaneous: sibling operation tasks are still
ending while the connection's revocation is published, and any of them that reaches a
checkpoint in that window must take the same denial path rather than find an anonymous actor
that looks permissible for an unauthenticated read.

**The bounded window is explicit, and it means the same thing at both checkpoints.**
`websocket_revalidation_window` is **the maximum age of a successful actor validation that
may authorize a new operation or an information-bearing outbound operation frame**. `0.0`
(the default) revalidates at every admission and at every `next` / `data` / operation
`error` frame. A positive value permits reuse of the last successful validation only while
it is younger than that value. There is no artificial minimum interval, no second setting,
and no background task, and an idle authenticated socket performs **zero** database reads —
freshness is spent at event boundaries, not on a timer. The value is expressed as a number
in the constructor so the delay is a stated deployment decision rather than an emergent
cache behavior. The trade is one session read per authorized
event, or a named number of seconds during which a revoked session may still be served.

The window's domain is typed and checked at construction: a **finite built-in `int` or
`float`, `>= 0.0`, that converts to a `float`**. The type check is exact, so a subclass of either
(`bool` included, although `isinstance(True, int)` is `True`), any other numeric type such as
`Decimal`, and every non-numeric value are refused, and the conversion runs in its own guarded step so an integer
with no `float` image raises the promised
[`ConfigurationError`][glossary-configurationerror] with the `OverflowError` chained as
`__cause__` rather than escaping as a raw arithmetic error; the sign and finiteness tests
then run on the converted `float`. `nan` and `inf` are refused as well, and the reason is
unusability rather than size: `nan` loses every comparison, so a window spelled that way
would silently never expire and never say why, and `inf` is the saturation sentinel a
failed computation produces rather than a number of seconds any deployment chose. A
negative value, `nan`, and `inf` all raise **one** message, because they differ in how they
detect an unusable value, not in what the deployment must change.
What is deliberately **not** refused, so the rationale is not read as more than it is, is a
finite but astronomical window: `10**300` and `1e308` are accepted, and a window that large
*is* "never revalidate again". The package sets no upper bound, for the same reason
[Decision 12](#decision-12--maximum-connection-lifetime-is-documented-and-seamed-not-silently-enforced)
sets no maximum connection lifetime — there is no correct default, any ceiling would be a
constant invented here rather than derived from anything, and the window is a deliberate
consumer trade-off (one session read per authenticated **checkpoint** against a named
revocation delay — never per operation, since the outbound frame is a checkpoint too) that the
deployment can price and the package has no standing to second-guess. The
guard is about values the package cannot *use*, not about values it disapproves of.

A **positive** window cannot be combined with `websocket_consumer_class`: the window
configures the package's own consumer, so pairing it with an injected class that owns its
own revalidation policy is a construction error rather than a silently ignored knob. An
explicit `0.0` alongside an injected class is accepted, because it configures nothing either
way and is already the public default — the rule is about the window's *effect*, not about
its presence in the call. Distinguishing "omitted" from "explicitly zero" would need a
private sentinel in a public signature, which is a worse API than a rule that keys on the
value that matters.

**One deliberate constraint, stated as a constraint.** The revalidation performs a
session read per authorized event — an admission or an information-bearing outbound frame —
or one per window, which is database work on the socket's
critical path. Where an *authenticated subscription* is concerned that is per emitted result
rather than per client message, which is the cost
[Decision 16](#decision-16--revocation-is-connection-scoped-and-gated-at-the-websocket-adapters-outbound-frame-seam)
prices explicitly and the window exists to let a deployment reduce.
The session and user reads honor their models' **normal Django
database-router decisions** — the store the deployment's `SESSION_ENGINE` resolves and
`channels.auth.get_user` both perform ordinary router selection, and the package captures no
alias of its own — which is what [Multi-database cooperation][glossary-multi-database-cooperation]
asks of a library: cooperate with the consumer's routing rather than pin around it.
Reimplementing `get_user` to force an alias would be strictly worse, and the window exists
precisely so a deployment can price the read.

*Rejected alternatives: [rationale companion, Decision 11][rationale-d11].*

### Decision 12 — Maximum connection lifetime is documented and seamed, not silently enforced

**Decision.** The package does **not** impose a maximum WebSocket connection lifetime, a
socket idle timeout, or an aggregate connection limit. [`docs/README.md`][docs-readme]
documents (a) that an established socket should have a deployment-enforced
maximum lifetime, (b) the ASGI-server and proxy settings that provide it, (c) the
upstream `connection_init_wait_timeout` and `keep_alive` constructor knobs an injected
consumer subclass or factory can set, and (d) that with revalidation on, the **authorization** bound is the
revalidation window and the checkpoints of
[Decision 16](#decision-16--revocation-is-connection-scoped-and-gated-at-the-websocket-adapters-outbound-frame-seam)
rather than the connection lifetime — while the **resource** bound remains the deployment's,
because a revoked socket producing no further events stays physically open until something
that owns connections closes it.

**Which bound lifetime is, and which it is not.** Lifetime is not the bound on *what a
revoked actor can do* — a revoked connection cannot admit an operation or emit an
information-bearing operation frame, and dies at the attempt — but it remains the bound on
*how long the socket, its subscription task, its session object, and its stale actor
reference occupy the server*. That residue is DoS-relevant and is named as such
([Decision 16](#decision-16--revocation-is-connection-scoped-and-gated-at-the-websocket-adapters-outbound-frame-seam)
"The idle-socket consequence"); it is not an authorization hole, because the idle socket has
no authorization capability while idle.

*Rejected alternatives: [rationale companion, Decision 12][rationale-d12].*

### Decision 13 — Test strategy: which existing tests change, and why

**Decision.** Every contract this spec states has a named test home, and the tier is decided
by the [live-first coverage mandate][glossary-live-first-coverage-mandate].

**The HTTP-branch contract** (`tests/test_routers.py`):

- `tests/test_routers.py::test_http_branch_is_the_supplied_django_application_by_identity`
  — the `"http"` value **is** the supplied Django application object, identically; the
  HTTP branch is not auth-wrapped and routes no GraphQL.
- `tests/test_routers.py::test_the_router_module_never_names_the_http_consumer` —
  `GraphQLHTTPConsumer` is neither imported nor referenced in `routers.py`.
- `tests/test_routers.py::test_construction_requires_the_django_application_argument` and
  `tests/test_routers.py::test_construction_rejects_an_unusable_django_application` —
  omission is a `TypeError`, and explicit `None` or any non-callable is a
  [`ConfigurationError`][glossary-configurationerror].
- `tests/test_routers.py::test_custom_websocket_url_pattern_reaches_only_the_websocket_re_path`
  and `tests/test_routers.py::test_default_websocket_url_pattern_admits_the_bare_and_trailing_slash_paths`
  with `tests/test_routers.py::test_default_websocket_url_pattern_matches_exactly` —
  `websocket_url_pattern` reaches the WebSocket `re_path` only, and the default
  pattern is exact (`/graphql`, `/graphql/` connect; `/graphql-admin`,
  `/graphqlanything`, `/graphql/extra` do not).
- `tests/test_routers.py::test_http_branch_delegates_every_path_to_the_supplied_application`
  — the HTTP branch delegates every path to the supplied application unchanged.

**The WebSocket composition** (`tests/test_routers.py`):
`tests/test_routers.py::test_a_websocket_handshake_with_an_allowed_host_and_origin_connects`
(matching Origin), `tests/test_routers.py::test_the_websocket_host_and_origin_checks_are_independent`
(mismatched / missing Origin),
`tests/test_routers.py::test_an_allowed_origin_on_another_allowed_host_connects` (an `Origin`
Channels admits on a host other than `Host` connects; upstream's consumer-side hook defers to
that verdict),
`tests/test_routers.py::test_websocket_branch_wraps_origin_validator_outside_the_auth_stack`
(the origin validator sits outside the auth stack, the walk gains an outer layer for the
package's Host validator, and the `"http"` value is not an `OriginValidator`),
`tests/test_routers.py::test_schema_object_passes_through_unchanged_with_extensions_intact`,
`tests/test_routers.py::test_authenticated_session_round_trip_reaches_the_resolver` (a real
session cookie flows through `AuthMiddlewareStack` to the actor), and
`tests/test_routers.py::test_request_contract_resolves_over_the_websocket_branch` (the
[Channels request adapter][glossary-channels-request-adapter] contract). The
[eviction-simulated absence][glossary-eviction-simulated-absence] block and the cached-class
tests construct no router.

**The Channels-HTTP auth surface.** `tests/auth/test_mutations.py::_channels_router` composes
its own `ProtocolTypeRouter` over Strawberry's `GraphQLHTTPConsumer` / `GraphQLWSConsumer`,
because the package router serves no GraphQL over HTTP while the auth layer still supports a
consumer-mounted Channels HTTP consumer
([Decision 2](#decision-2--http-dispatches-directly-to-a-required-consumer-supplied-django-asgi-application)
"What this does not remove"). `utils/permissions.py::ChannelsRequestAdapter.__getattr__` and
`utils/permissions.py::_channels_scope` are covered by `tests/utils/test_permissions.py`.

**The wire contract.** The UTF-16/32/BOM rows of
`examples/fakeshop/test_query/test_products_api.py`
(`examples/fakeshop/test_query/test_products_api.py::test_post_utf16_json_body_is_rejected_as_400`,
`examples/fakeshop/test_query/test_products_api.py::test_post_utf16_le_json_body_is_rejected_as_400`,
`examples/fakeshop/test_query/test_products_api.py::test_post_utf8_bom_json_body_is_rejected_as_400`)
assert `400`. `tests/test_views.py::test_the_sync_view_hands_parse_json_raw_bytes` pins that
the view's own adapter returns raw bytes, and the package view's `parse_json` is what
refuses them. For the BOM row that distinction is load-bearing — `json.loads` on `bytes`
detects `utf-8-sig` and strips the BOM itself, so an adapter-only assertion would record
that body as *accepted*.

**The revocation, ordering, Host and probe contracts.**

- `tests/test_routers.py`'s revocation rows assert a **connection close** (`4403` /
  `"Forbidden"`) with no preceding operation error, at both checkpoints and on both
  protocols
  ([Decision 16](#decision-16--revocation-is-connection-scoped-and-gated-at-the-websocket-adapters-outbound-frame-seam)).
- `tests/test_routers.py` carries a controlled **multi-yield** subscription beside the
  single-yield `Subscription.tick`: a single-yield fixture cannot pin the active-operation
  gate, because operation 1 finishes before the revocation lands. The single-yield fixture
  serves the admission rows; the multi-yield one serves the outbound-frame rows.
- `tests/test_routers.py`'s `_STRAWBERRY_FLOOR_SUBSTRING` pins
  `routers.py::_STRAWBERRY_CHANNELS_BROKEN_HINT`'s Strawberry floor.
- `examples/fakeshop/test_query/test_transport_api.py`'s declared-cap rows carry a
  `Client(enforce_csrf_checks=True)` sibling with a parser / upload-handler sentinel
  ([Decision 18](#decision-18--the-body-gate-runs-before-djangos-multipart-parser)),
  and the file carries the multipart control-field encoding matrix
  ([Decision 17](#decision-17--multipart-control-fields-stay-django-parsed-behind-a-strict-loss-detection-guard)).
  Status `413` alone is not evidence of ordering, and a plain `Client()` — whose CSRF
  checks are off — cannot observe it.
- `tests/test_views.py`'s stream-shape rows carry the probe's fall-back to the bounded read —
  a stand-in whose `tell()` raises and one whose probe answers zero
  ([Decision 7](#decision-7--the-app-level-body-cap-lives-in-the-package-django-view-counted-not-declared)
  "An unmeasurable stream goes to the bounded read").

**Placement.** The middleware / Host / CSRF / header / cache / routing regressions and
the entire body-cap matrix live in `examples/fakeshop/test_query/` over the real
`/graphql/` — fakeshop serves the package's Django GraphQL view, so the
[live-first coverage mandate][glossary-live-first-coverage-mandate] applies with no
exemption. The router's composition assertions and the WebSocket revalidation matrix stay
in `tests/test_routers.py` (communicator-driven), the documented
genuinely-unreachable-live case: fakeshop has no `asgi.py`. `tests/test_consumers.py` covers
what the consumer module answers without a socket: the resolved revalidation window and the
Host check's defaults for absent headers. `tests/test_views.py` covers the import boundary and
public surface (the `channels`-free import proof, the `as_view()` kwarg-binding matrix, the
async-twin coroutine marking, and the exact `__all__` / stays-off-the-package-root assertion),
the cap's argument validation, the settings-precedence matrix, the stream-shape rows whose
whole point is a negative witness a real server cannot provide (a body file whose `read`
raises if the cap ever calls it, a stream that records every requested size, the Python 3.10
spool shape reproduced from any interpreter), the nine-shape wire matrix — status and message
are identical across all nine by design and `__cause__`, the only discriminator, is exposed by
no HTTP response — and the two adapter-installation rows, whose subject is a class attribute
(`request_adapter_class` on each view) rather than a response. Error masking on HTTP
subscription frames over both `multipart-subscription` and `graphql-sse` is live, on a
subscription mount beside fakeshop
(`examples/fakeshop/test_query/test_error_policy_api.py::test_a_streamed_subscription_event_carries_the_policy_message`).
Fakeshop has no subscription app.

The multipart control-field matrix and the CSRF-ordering row are **live** — they are
request-shaped, and a direct `parse_json(str)` call or a mocked request proves nothing about
either boundary
([Decisions 17](#decision-17--multipart-control-fields-stay-django-parsed-behind-a-strict-loss-detection-guard)
and [18](#decision-18--the-body-gate-runs-before-djangos-multipart-parser)).
The active-operation revocation matrix and the WebSocket Host rows stay in
`tests/test_routers.py`, communicator-driven, under the same genuinely-unreachable-live
exemption.

*Rationale: [rationale companion, Decision 13][rationale-d13].*

### Decision 14 — This card amends `spec-041` and supersedes three of its decisions

**Decision.** The router's contract is split between two specs, and each states only its own
half. This spec owns the `"http"` value (Decision 2), the constructor — `django_application`,
`websocket_url_pattern`, `websocket_consumer_class`, `websocket_revalidation_window`
(Decisions 3, 4, 11) — the WebSocket Host boundary (Decision 19), and the package's default
WebSocket consumer (Decisions 11 and 16). [`spec-041`][spec-041] owns the symbol name, the
[soft-`channels`][glossary-soft-dependency] guard and its install hints, the
[PEP 562 lazy export][glossary-pep-562-lazy-export], the engine-owned WebSocket consumer base,
and the Channels request contract.

**Why split rather than restate.** `spec-041` is the standing design record for a module that
still exists and is still imported; two specs that both stated the constructor would drift,
and a reader who followed a stale copy would wire the insecure shape.

*Rationale: [rationale companion, Decision 14][rationale-d14].*

### Decision 15 — The version bump is deferred to the joint cut

**Decision.** The version surfaces — `__version__` in
`django_strawberry_framework/__init__.py` (which `[tool.hatch.version]` derives the packaging
metadata from) and the [`docs/GLOSSARY.md`][glossary] package-version line — are owned by the
`0.0.14` [joint version cut][glossary-joint-version-cut], whose bump covers cards 041-044 and
is carried by 044. This card shares the `0.0.14` release with cards 041-045 and 047-049; no
slice here moves the version surfaces and no slice edits `CHANGELOG.md`. The card adds no
dependency: `channels` is already in the dev group, and the view rides the existing hard
`strawberry-graphql` requirement.

*Rationale: [rationale companion, Decision 15][rationale-d15].*

### Decision 16 — Revocation is connection-scoped and gated at the WebSocket adapter's outbound frame seam

**Decision.** Revocation is **connection-scoped** and terminates the whole socket. The
package's consumer carries **two** security checkpoints, not one:

1. **Admission** — the shallow `handle_subscribe` / `handle_start` pre-hooks
   ([Decision 11](#decision-11--a-websocket-consumer-classfactory-injection-seam-with-a-revalidating-package-default)),
   which decide whether a *new* operation may start.
2. **Outbound frame** — a shared gate that validates the actor immediately before any
   **information-bearing operation frame** is sent, which is what stops an *already-running*
   subscription.

The gated frame types are deliberately `next` (`graphql-transport-ws`), `data` (legacy
`graphql-ws`), and operation-scoped `error` frames. Runtime resolver errors ride inside
`next` / `data`, but pre-execution and other operation errors travel as `error` frames and
may still expose schema names, validation detail, extension output, or
consumer-authored messages; gating them avoids drawing a disclosure distinction the package
would then have to defend. `complete`, `connection_ack`, `connection_error`, `ping` / `pong`,
`ka` and every other connection-control frame keep upstream's own payload and protocol
semantics and take no actor validation — they carry no operation payload, and validating them
would price keep-alives as authorization events.

**Delegation is not unconditional, and the condition is the connection's state rather than the
frame's type: once revocation is DECIDED the adapter's `send_json` writes no further frame to
this socket**, delegated frames included. That arm is not tidiness. Ending a revoked operation's result
loop *normally* — which is what the stop-aware result source below does — means upstream
proceeds to its own end-of-operation frame (`run_operation`'s `complete` on
`graphql-transport-ws`, `handle_async_results`' on legacy `graphql-ws`), which is not
information-bearing and would otherwise be delegated straight through and committed **after**
the `4403`: a control frame arriving on a socket this package says it terminated, which is the
connection contract the revocation close exists to provide. It is also not merely untidy on a
real server — an ASGI send past the protocol's open state raises, and the raise surfaces inside
upstream's own operation task, which on `graphql-transport-ws` logs it and re-raises and on legacy
`graphql-ws` lets it escape uncaught, so every revoked subscription would end in a failed
task. The cut-off is keyed on the **decision**, deliberately, and not on the committed close:
between the two the socket is still physically open, so a frame written in that window is a
frame written to a connection the package has already refused — and the close is not
guaranteed to commit at all, since an attempt may raise and a connection whose attempt bound
is spent stays abandoned, so keying on the commit would leave exactly the connections that
*could not* be closed still emitting. The close itself is unaffected: the state machine
reaches the transport through the adapter's `close`, never through `send_json`. Closes are not
gated by revocation: a close the connection's message handling issues afterwards still passes
the adapter's `close`, and what the client observes then depends on the server.

**The delegated arm shares the lease, not the validation.** The revoked read and the
delegated `send_json` run as one critical section under the connection's actor lease: without
it a control frame could pass the read, suspend inside upstream's asynchronous send, and commit
after another task published the decision, breaking the connection-wide cut-off. The arm
performs no session read, so a `ping` or keep-alive costs no database work; it can wait behind
one in-flight session read or protected send, which is the deliberate head-of-line cost of the
"no JSON frame after revocation" invariant.

**The seam is `GraphQLWSConsumer.websocket_adapter_class`, and it is a class attribute, not
a patch.** Upstream instantiates it **by name**, once per connection, at
`strawberry/http/async_base_view.py::AsyncBaseHTTPView.run`
#"self.websocket_adapter_class(self, request, websocket_response)", and both protocols funnel
every frame through that one object's `send_json`: `graphql-transport-ws` as
`Operation.send_next` -> `handler.send_message` -> adapter, and legacy `graphql-ws` as
`send_data_message` -> `handler.send_message` -> adapter. So
`consumers.py::build_revalidating_consumer_class` derives one private adapter subclass from
`base_consumer_cls.websocket_adapter_class` and installs it on the generated consumer —
*exactly* as it already derives and installs the two protocol handler classes from
`graphql_transport_ws_handler_class` / `graphql_ws_handler_class`. Same factory, same
mechanism, same "read the base off the class the factory was handed so an upstream re-point
is tracked for free" property. This is **not** per-instance patching of upstream internals,
and no upstream module is imported to do it. The same factory also overrides each handler's
`handle` to contain an exception escaping upstream's message loop (a frame-shape escape closes
`4400` / `"Failed to parse message"`, anything else `1011` / `"Internal error"`). A `stop` for
an operation the connection is not running is a no-op through upstream's own
`cleanup_operation` at every supported Strawberry release.

**One failure response, at both checkpoints.** On failed validation the package publishes the
connection's revocation decision, suppresses the pending frame, closes the whole socket with
one documented connection-level code and a non-disclosing reason (`4403` / `"Forbidden"`, the
[Error shapes](#error-shapes) row), ends the revoked operation's own result loop through the
package-owned stop-aware result source below, and lets upstream's existing disconnect /
shutdown path cancel and await every remaining registered operation —
`BaseGraphQLTransportWSHandler.shutdown` and, on the legacy protocol,
`BaseGraphQLWSHandler.cleanup` /
`strawberry/subscriptions/protocols/graphql_ws/handlers.py::BaseGraphQLWSHandler.cleanup_operation`
each already collect every registered operation task, cancel it, and await it from the
`finally` of their own `handle` loop, so the package adds **no** teardown of its own beyond
settling the one close attempt it owns (`consumers.py::build_revalidating_consumer_class`'s
`GraphQLWebSocketConsumer.disconnect`, which runs *after* `super()`). `scope["user"]` is
**never** downgraded to anonymous.

**How a revoked operation stops: a package-owned result source, and deliberately not
cancellation.** A revoked operation must stop even when every value it would produce next is
*already available*, and that is the requirement that decides the mechanism. The package
substitutes one per-connection wrapper onto each protocol handler's own `self.schema`
(`consumers.py::_StopAwareSchema`, installed by
`consumers.py::_install_stop_aware_schema`); the wrapper's `subscribe` and `stream` delegate to
the real schema and return `consumers.py::_stop_aware_results`, a generator that consults the
connection's revocation state **before each pull** and simply **returns** once the connection
is revoked. Each value it yields was already masked inside the engine by the production error
policy ([`spec-048`][spec-048] Decision 11). Upstream's `async for result in result_source`
loop (`run_operation` on `graphql-transport-ws`, `handle_async_results` on legacy
`graphql-ws`) therefore ends
**normally**, at its own next iteration, with no cancellation anywhere in the mechanism, and
the wrapper `aclose()`s the inner source in its own `finally` — so the subscription
generator's own `finally` runs deterministically *at the revocation* rather than whenever the
interpreter's asyncgen finalizer reaches it. Both upstream handlers close only the source they
were handed — legacy `cleanup_operation` closes whatever it registered, and
`graphql-transport-ws` wraps its loop in `aclosing` — and that source is this wrapper, so
closing it is what closes the real generator underneath. Reading the state before the pull
rather than after it is what makes the residue bounded and deterministic: **the suppressed frame's own value is
the last one the resolver is ever asked for.** The read takes no lease, because the state is
a latch and a stale `False` costs exactly one further value — which the outbound checkpoint
then refuses under the lease like any other frame — whereas taking the lease there would
serialize a connection's result *production* behind its own sends.

**Why cancellation cannot do this job**, stated because it is the plausible alternative.
`asyncio.Task.cancel()` on the *running* task only **requests** cancellation; the request is
consumed when the task is next rescheduled, which needs an await that actually yields to the
event loop. Once the close is done the suppressed-frame path has none: an uncontended
`asyncio.Lock.acquire()` returns without suspending, the revoked short-circuit takes no
session read, a completed close returns immediately, and an immediate-yield generator hands
over its next value without suspending either. A cancellation requested from there is never
delivered, so the operation keeps producing values the gate keeps suppressing. Nothing is
disclosed — the frames stay suppressed — but nothing else on the loop runs, so on either
protocol the socket's teardown cannot begin until the values run out. Termination is
therefore the mechanism, and beyond the wait for the close the outbound checkpoint adds **no
suspension point of its own**.

**The substitution is narrow, and transparent by the only measure that matters.** Only the
two handler subclasses' `self.schema` is replaced, never the consumer's: upstream's
`AsyncBaseHTTPView.run` reads the *consumer's* `self.schema`, passes it to the handler as an
ordinary keyword, and never sees the wrapper. Across the supported range the two handler
modules read exactly two attributes off the schema they are handed — `subscribe` (legacy
`graphql-ws`) and `stream` (`graphql-transport-ws`, for **every** operation type) — and
perform no `isinstance` or `type` test on it. The wrapper defines exactly those two and
forwards nothing (`__slots__`, no `__getattr__`), so a third name upstream starts reading is
an `AttributeError` rather than an unstoppable bypass. `stream` also carries queries
and mutations, so those operations pass through the same seam; the real schema still builds
every execution context, which is why `info.schema` and every extension see the real object.
One path arrives at the outbound gate with no operation of the package's to end at all — the
protocols' subscription-limit `error` frame, which both handlers emit from the connection's
own message-loop task — and it needs no carve-out, because nothing is cancelled: the close
alone is the whole rejection there.

**The close is a state machine, not a flag** (`consumers.py::_ConnectionRevocation`, one
instance per connection on `consumer._revocation`). Three facts have to stay separable — that
revocation was **decided**, that a close is **in flight**, and that a close **completed** —
because one boolean standing for all three records a close that raised, or one that was
abandoned, as a close that was committed, after which no later checkpoint ever tries again.
Information-bearing frames stay fail-closed either way, so this is not a disclosure hole; what
it costs is the *other* half of the promise, since the documented `4403` would silently never
reach the client — leaving it holding a socket this package has stopped writing to and will
never explain, while every checkpoint that could have retried the close reads a completed one.
The five states, and everything that follows from them:

- `PERMITTED` — the **only** state in which a checkpoint may authorize an operation or a
  frame. `decide()` moves it to `DECIDED`.
- `DECIDED` — revocation is published, no attempt is in flight, and one is still permitted.
  Reached from `PERMITTED` by `decide()`, and from `CLOSING` when an attempt **raised** with
  the attempt bound not yet spent.
- `CLOSING` — a connection-owned attempt is in flight; every checkpoint that arrives here
  awaits *that* attempt rather than starting its own.
- `CLOSED` — terminal: an attempt's own `await` on the adapter's `close` returned, so a
  `4403` was committed to the transport.
- `ABANDONED` — terminal, and reached two ways: the attempt bound is spent and no close ever
  completed, **or** the attempt was cancelled. An attempt cancelled while its body runs
  records this state itself, before re-raising, and one cancelled before its body starts is
  recorded by `settle` or the next `close`, which is what keeps either from resting in `CLOSING` — a state that claims an
  attempt is still in flight.

`decide()` is **synchronous and runs before any await**, which is what lets every checkpoint —
and the stop-aware result source — refuse on the published decision **read-free**, at no
session-read cost, however many frames a client pipelines behind the close. The close attempt
is a task the **connection** owns (`asyncio.create_task`), awaited through `asyncio.shield`,
and both halves of that are required: a plain `await` on a task installs it as the awaiter's
`_fut_waiter`, so cancelling the awaiter cancels the awaited task, and both protocols let a
client cancel the operation that first observed the revocation (`complete` / `stop`) — the
close must not die with it. The connection's `disconnect` reaches settlement through `finally`,
so a task the connection owns cannot outlive the connection even when upstream's teardown
raises or is cancelled, and settling never *starts* an attempt: teardown is not a security
checkpoint.

**The outcome of an awaited close is recorded by the task that awaited it, after its own await returned** —
never before it, and never by a bystander. An ASGI `send` is asynchronous and unacknowledged,
so "a close was decided" and "a close reached the transport" are different facts, and a flag
set before the await records the first as the second. An attempt that **raised** is not a
success: the state returns to `DECIDED`, the failure is logged once naming the attempt and the
bound, and the next permitted checkpoint starts exactly one new attempt. The bound is
`consumers.py::_MAX_REVOCATION_CLOSE_ATTEMPTS` — the first attempt plus exactly **one** retry
— and it is bounded rather than open because checkpoints are client-driven, so an unbounded
retry hands a client one attempted close per frame it chooses to provoke, and because the
realistic raise set is not transient (a disconnected transport, a server state assertion, an
`OSError`), so a third attempt cannot succeed where the first two did not. Past the bound the
connection is `ABANDONED`: no further attempt, and the outbound gate stays fail-closed for
every information-bearing frame — the property that does not depend on the close reaching the
wire at all. Because exactly one attempt is ever in flight and only a *raise* reopens the
door, the ordinary path can never put two `4403` frames on the socket.

**A CANCELLED close attempt is TERMINAL, and settlement is what makes that true.** ASGI's
`send` returns `None` and offers no acknowledgement, so a cancellation delivered while the
close is suspended says nothing about whether the frame was committed: the outcome is
*unobservable*, and a retry would risk a second `4403` for a close that probably succeeded. So
no retry is attempted — but the attempt does not rest in `CLOSING` either, because a state
claiming an attempt is in flight must not outlive the attempt. A task whose body is running records
`ABANDONED` itself, before re-raising, and it is the task that records it rather than its awaiter
because the task is the only party that knows whether the cancellation arrived before or after its
own `await` returned. A task cancelled before its body starts can record nothing, so `settle`, or
the next `close`, finds it cancelled and records `ABANDONED` for it.

Only the connection's **final teardown** cancels this task. That premise is what the rest
rests on: the socket is already going away, so no later attempt could reach a client, which is
why terminal is the right answer rather than a retry. `settle` is the attempt's terminal owner
and is reached from `disconnect` through `finally`, so a cancelled or failing upstream teardown
cannot skip it and no task the connection owns outlives the connection. A cancellation
delivered to `settle` is answered rather than shielded away: shielding alone would let the
caller return while the task it was settling stayed suspended on a transport that is going
away, so `settle` cancels the attempt, awaits it to completion, and re-raises — the caller's
cancellation is honoured, and nothing retains the connection past it. Under *repeated*
cancellation the guarantee weakens by exactly one step, stated rather than left to be
discovered: the attempt is left cancel-requested and terminal rather than awaited to
completion.

The attempt's guard is `Exception` and not `BaseException` for the matching split: a
disconnected transport, a state assertion and an `OSError` are failures this connection can
still answer for, while an `asyncio.CancelledError` is the loop taking the connection away.
The failure is recorded and deliberately **not** re-raised out of the task — an awaiting
checkpoint's job is to know the attempt finished, not to inherit its exception, and an attempt
whose awaiter was cancelled must not leave an unretrieved exception behind either.

There is deliberately **no protocol-specific operation error before the close**. The actor is
connection-scoped, so the close *is* the rejection; error-then-close only adds protocol
asymmetry (two payload shapes for one event) and one more race between the error frame and
the close frame. This is also **forced rather than merely chosen**: an admission-checkpoint
denial would
have to be delivered as an operation-scoped `error` frame, which is a gated type, so
checkpoint 2 would validate it against the same revoked actor, fail, suppress it, and close —
the client would never see it. A single unified response is therefore the only coherent
reading, and the package carries no per-operation revoked-session `error` message.

**One connection-local lease, held through the send, shared with the auth layer.** A single
`asyncio.Lock` spans the whole critical section: the window / cache decision, the session
read, the revoked-state transition, **and the actual send**. Holding it through the send is
intentional and is the reason the gate is sound. Releasing after validation would admit this
interleaving: sibling task A passes validation; sibling task B then detects revocation and
begins closing; task A, already authorized, emits its payload anyway.

It lives on the **ASGI scope** (`utils/sessions.py::actor_lease`, keyed into
`ConnectionActorState`) rather than on the consumer instance, and that placement is
load-bearing rather than incidental. A lock private to the consumer is still exactly one per
connection, but it is unreachable by the one revocation the package performs *itself*: a
same-connection `logout` (`auth/mutations.py::_channels_logout`) holds only
`auth/sessions.py::scope_session_lock`, so two private locks give **no ordering at all**
between the two state machines. Since an ASGI send is asynchronous, that would leave an
interleaving no after-the-fact check can repair — a checkpoint authorizes a frame, suspends inside `send`,
the whole logout completes through that suspension, and the frame is committed to a socket
whose identity no longer exists; a generation compared after `send` returns is checked against
bytes already on the wire. `utils/sessions.py::actor_transition` therefore takes the same
lease for the duration of the native teardown, which makes the two mutually exclusive in both
directions and puts the positive-window cache hit — an authorization decision that performs no
read, and therefore leaves no trace in the read budget below — under the same lease as an
uncached validation. **Lock order: `scope_session_lock` OUTER, the actor lease INNER**, with
`_channels_logout` the only site that holds both and nothing holding the lease ever entering
the auth layer.

The accepted cost is stated rather than discovered: a per-connection serialization point on
the outbound hot path, so concurrent operations on one socket wait behind a session-store read,
a same-connection `logout` waits behind an in-flight protected frame, and that frame's
successor waits behind the `logout`, and a delegated control frame can wait behind either.
*The lease* serializes **one connection** only — never a frame on an unrelated connection —
and an idle socket never takes it at all (an anonymous socket takes it, then refuses or
proceeds without a read). What the lease scopes is not the whole blocking story, though, and the difference is
measured rather than reasoned about in the budget immediately below.

**The measured budget, and what moves it.** Measured on one machine against
local SQLite with `db` sessions, driving
`consumers.py::send_revalidated_operation_frame` directly. Treat the *shape* as the finding
and the absolute numbers as one deployment's price, not a portable guarantee:

- **A revalidated frame costs ~1-2 ms**, against ~0.55 us for a frame served inside a positive
  window and ~0.5 us for an anonymous socket. One connection sustains roughly **550-670
  protected frames/s**.
- **Both read-free paths are dominated by acquiring the lease**, which is why
  `utils/sessions.py::actor_lease` hands the lock back instead of wrapping it in an
  `asynccontextmanager`: the wrapper builds an async generator and an
  `_AsyncGeneratorContextManager` per acquisition and drives that generator once each way,
  measured at ~0.8 us per frame on the same harness - more than half of either figure above,
  on the two paths that have nothing else in them. The revalidated frame is unaffected,
  because a session read is three orders of magnitude larger.
- **Concurrency on one connection buys nothing**, as designed: eight tasks on a single socket
  measured at or below the serial rate. That is the lease, and it is the property that makes
  the gate sound.
- **Concurrency across *distinct* connections also buys almost nothing**, which is *not* the
  lease. Aggregate throughput plateaus at roughly **1.0-1.3k protected frames/s per process**
  no matter how many connections are open — sixteen concurrent authenticated sockets got
  ~60-80 frames/s each.
- **The cause is a single shared thread.** `channels.auth.get_user` is a
  `DatabaseSyncToAsync`, i.e. `thread_sensitive=True`, so every actor revalidation in the
  process — every connection's — runs on **one** asgiref executor thread. Probing thread
  identity across eight concurrent connections observed exactly one.
- **So a stalled store is a process-wide event, not a per-connection one.** Holding one
  connection's session read inside that thread blocked an *unrelated* connection's protected
  frame for the full duration of the stall. This is the one place where the per-connection
  framing of the lease does not describe the observable blast radius.
- **Changing the session backend is not the lever.** `cached_db` and a pure in-memory
  `cache` backend land in the same order of magnitude as `db` at the ceiling, because the
  revalidation still resolves the actor row across the same single thread.
- **Opening the database connection is part of every read.** `get_user` runs Django's
  `close_old_connections` before and after its body, so under the default `CONN_MAX_AGE` of
  `0` each read opens a connection and closes it again. A second harness, on another machine
  and over raw ASGI, measured one protected frame at about 1.23 ms that way and 0.43 ms with
  the connection kept and health-checked on SQLite, and at about 18.8 ms and 5.6 ms against
  Postgres in a local container. Every read is still made.

**The lever that removes reads is `websocket_revalidation_window`.** A positive window
serves the frame from the cached validation, with no sync boundary, at the sub-microsecond
cost above. Each connection still makes at most one read per window, and only that read
meets the process-wide ceiling and the cross-connection stall coupling. The `0.0` default is
therefore a **correctness** default, not a throughput one: a deployment whose authenticated
subscription fan-out exceeds a few hundred protected frames/s per process must price a kept
connection or a positive window deliberately, and `consumers.py`'s module docstring states
the per-process ceiling and names both.

**A kept database connection makes each read cheaper and removes none.** A positive
`CONN_MAX_AGE` raises the ceiling without delaying a revocation, but the ceiling stays per
process and a stalled read still stalls every connection. It needs `CONN_HEALTH_CHECKS`:
without it, the first read after the database drops the connection raises, and the checkpoint
fails closed on a valid session. It suits a process that serves only WebSockets. Django's ASGI
handler runs each HTTP request on a thread of its own, so in a process that serves HTTP too, a
connection kept there is never reused and can stay open after the request. Django's `pool`
option for PostgreSQL, not measured here, is the alternative for that process, and it needs
`CONN_HEALTH_CHECKS` for the same reason: with it on, Django has the pool check a connection
before handing it out; without it, the pool by default checks none.

Taking the actor read off the thread-sensitive executor, which would end the one-thread
ceiling itself, is a change to a security boundary's concurrency model and is **not**
attempted here ([Risks and open questions](#risks-and-open-questions)).

**No package-level timeout on the read**, deliberately. The *behavior* on a failed or slow
read is already specified — `consumers.py::_actor_is_current` fails closed, so a driver-level
timeout surfaces as denial and revocation, never as a permitted frame — and only the *bound*
is deployment-owned, through the session database's own
`DATABASES[...]["OPTIONS"]` connect / statement timeouts. An `asyncio.wait_for` inside the
lock would not reclaim anything: the executor thread and its half-open connection would be
abandoned mid-read while the next frame queues behind the same thread, which makes a stalled
store strictly worse rather than bounded.

**The window keeps its meaning, expanded consistently across both checkpoints.**
`websocket_revalidation_window` is **the maximum age of a successful actor validation that
may authorize a new operation or an information-bearing outbound operation frame**. `0.0`
revalidates at every admission and at every `next` / `data` / operation `error` frame; a
positive value permits reuse only while the last successful validation is younger than that
value. No artificial minimum interval, no second setting, no background task, and an idle
authenticated socket performs **zero** database reads. One knob, one meaning, two
checkpoints.

**The idle-socket consequence**, stated explicitly rather than left implicit: a revoked
subscription that produces no further events may stay **physically open indefinitely**,
retaining its socket, its subscription task, its session object, and its stale actor
reference. That is accepted, because it has **no authorization capability while idle** — its
next operation or information-bearing frame must pass the gate, fail, and close the
connection. Idle timeout, maximum socket lifetime, and aggregate connection limits are
transport-resource policy owned by the ASGI server, the reverse proxy, or a deliberately
injected consumer
([Decision 12](#decision-12--maximum-connection-lifetime-is-documented-and-seamed-not-silently-enforced)):
DoS-relevant, documented as such, and **not** required to make the package's authorization
boundary true. Conflating the two is exactly the error Decision 12 names.

**What revokes, per session engine.** An actor is revoked when the reloaded session no longer
resolves to a user the authentication backend accepts, so an event revokes only if that
reload can read it. The user row and the session's expiry are read under every engine, though
`signed_cookies` ignores `set_expiry()` and counts `SESSION_COOKIE_AGE` from the cookie's
signing. A logout made elsewhere is read as a missing session record, which only a
server-side engine has: under Django's `signed_cookies` engine the logout expires the browser's
cookie, the cookie the socket was opened with still verifies, and the socket stays open. The
[Connection-scoped revocation][glossary-connection-scoped-revocation] entry owns the full list
and what a signed-cookie project can do.

**The production claim, in the exact words the consumer docstring uses.** *A revoked
actor cannot admit another operation or emit another information-bearing operation frame.
Detection is event-boundary-driven, not an asynchronous promise to interrupt an idle resolver
at the instant of the revocation.* The `GraphQLWebSocketConsumer` docstring
(`consumers.py::build_revalidating_consumer_class`) carries that claim in those words: on this
contract the socket *does* end, and an already-running subscription is exactly the case a
"the session stops executing" wording gets wrong.

*Rejected alternatives: [rationale companion, Decision 16][rationale-d16].*

### Decision 17 — Multipart control fields stay Django-parsed, behind a strict loss-detection guard

**Decision.** Django's `MultiPartParser`, `request.POST`, `request.FILES` and the upload
handlers remain the **sole owners** of multipart framing, limits and file streaming. The
package adds a guard at its own boundary, and nothing else: no copy or subclass of
`MultiPartParser._parse`, no double-read-and-rewind of the body, no monkeypatching of
`force_str`, and no second multipart parser anywhere in the package.

An accepted multipart control document must satisfy **three requirements** before Strawberry
parses `operations` / `map` as JSON. They are independent requirements and emphatically **not
rungs of a fallback chain**: Django applies no such order, so no requirement may be treated as
satisfied by another one falling through to it.

1. **The encoding Django will actually decode with must canonicalize to UTF-8.** That encoding
   is `request.encoding or settings.DEFAULT_CHARSET` — verbatim the value
   `HttpRequest.parse_file_upload` and `MultiPartParser.__init__` produce between them, and the
   only value Django decodes a non-file field with. It is checked whatever the client declared,
   which is the point: `request.encoding` is Django's documented per-request override, so one
   line of consumer middleware assigning it overwrites the promotion a declared `charset=utf-8`
   performed, and the declaration must never be allowed to mask that. Validating the
   declaration *instead* would let a client choose which value was checked while Django decoded
   with the other one — and because a Latin-1 decode never fails, requirement 3 could not see
   the substitution either.
2. **A declared top-level `charset`, when present, must canonicalize to UTF-8 as well.**
   Requirement 1 does not imply this and cannot. Django consults the declaration exactly
   **once**, at `HttpRequest._set_content_type_params`, which promotes a *usable* `charset` onto
   `request.encoding` and silently drops an unusable one; at parse time `content_params` is
   never read again. So for a codec name Django cannot load, `request.encoding` stays `None`,
   requirement 1 is satisfied by a UTF-8 `DEFAULT_CHARSET`, and the request would be accepted
   with its declaration honoured by nobody. The package refuses it instead — and refuses a
   *usable* non-UTF-8 declaration too, so a client asking for an encoding this endpoint will
   not honour always gets a controlled `400` rather than a decode in some other encoding, and
   the two requirements never have to be reasoned about jointly.
3. **A decoded control value must not carry Django's replacement marker.** After
   `request.POST` is populated, the guard inspects **only** the serialized `operations` and
   `map` values and refuses a literal `U+FFFD` before `json.loads` runs.

All three apply to precisely the requests whose non-file fields Django decodes, which is a
multipart **POST** and nothing else — the same `views.py::_is_multipart_form_post`
discriminator that scopes
[Decision 7](#decision-7--the-app-level-body-cap-lives-in-the-package-django-view-counted-not-declared)'s
multipart carve-out. A stale `multipart/form-data` `Content-Type` on a `GET` therefore
describes a form nothing will parse, and refusing it would be the package inventing a
rejection for bytes nobody decodes.

Requirements 1 and 2 accept exactly the codec aliases `codecs.lookup` canonicalizes to UTF-8,
never a name comparison: every UTF-8 alias passes (`utf8`, `U8`, one the package never heard
of), the near-miss `utf-8-sig` is a *different* codec and is refused because it would swallow
the BOM [Decision 10](#decision-10--a-utf-8-bom-is-rejected) deliberately rejects, and a name
Python cannot resolve cannot be proven UTF-8 and is therefore a refusal.

A project that reconfigures `DEFAULT_CHARSET` away from UTF-8 is consequently refused when
nothing else supplies the encoding, and **accepted** when the client declares UTF-8 — because
that declaration is promoted onto `request.encoding` and is genuinely what Django decodes with.
The requirements track Django's real behavior rather than restating a rung order of the
package's own.

The guard is one shared helper on `_RequestBodyBoundaryMixin`; each view overrides upstream's
`parse_multipart` with a thin delegate that runs the helper and then calls `super()` — the
sync view synchronously in two statements, the async view as a coroutine in three, because its
request adapter's form data must be awaited before it can be handed over, which is the same
forced sync/async asymmetry the two `run` overrides carry. The two encoding requirements are
header-only, so they run earlier, inside the request boundary `run` enforces
(`_RequestBodyBoundaryMixin._enforce_multipart_form_encoding`); the delegate carries the
replacement-marker check, and answers a malformed `map`, or an `operations` document nested past
the recursion limit, that fails inside upstream's `replace_placeholders_with_files` with
Strawberry's own multipart `400`; a `map` that puts a file in place of a whole operation of a
batch gets the same answer. No new module, and the mixin is the single home of the request-body
boundary
([Decision 6](#decision-6--the-graphql-http-endpoint-is-a-package-owned-django-view-in-the-consumers-urlconf)).

**Why a loss *detector* rather than a strict decoder.** Django decodes multipart **field**
data with `force_str(..., errors="replace")` and honours a per-part `charset` only in the
**file** branch, so by the time the package sees `operations` and `map` they are `str` with
every decode failure already collapsed to `U+FFFD`. The original bytes are gone. Two live
probes confirmed the consequence: an `operations` field declared `charset=iso-8859-1` and
carrying a raw Latin-1 byte executed with `200`, and an `operations` field with no charset
and a malformed UTF-8 byte (`0x80`) was replacement-decoded and also executed with `200`. A
strict decode is therefore *unavailable* at this seam, and the honest options are to detect
the loss or to own the parser. This decision detects the loss.

**The contract, stated precisely.** An accepted multipart control document must be decoded by
Django in UTF-8, must not have *declared* any other encoding, **and** must survive that
decoding without a replacement marker. That is deliberately **slightly narrower** than "every
valid UTF-8 document": a document that
legitimately contains a literal `U+FFFD` character is refused, because the package cannot
distinguish it from a replacement Django generated. It is also deliberately **much wider**
than ASCII-only: genuine multibyte UTF-8 passes untouched, so ordinary browser
`JSON.stringify` output with non-ASCII variable values keeps working, and a client that
genuinely needs a replacement character in its document sends the ASCII escape
`\ufffd` — which is what a JSON serializer emitting `ensure_ascii` output produces anyway.
The contract is deterministic, fail-closed, and free of a private-parser maintenance fork
across Django 5.2 through current.

| multipart `operations` on the wire | Django's decode | package guard | outcome |
|---|---|---|---|
| UTF-8, ASCII only | clean | passes | **success** |
| UTF-8, genuine multibyte (`café`) | clean | passes | **success** |
| ASCII with a JSON escape (`\u00e9`, or `\ufffd`) | clean | passes | **success** |
| declared `charset=iso-8859-1` (or `utf-16`, or `utf-8-sig`) | clean, wrong codec — a usable declaration is promoted onto `request.encoding` | refused at requirement 2 | `400` |
| declared `charset=no-such-codec` | Django drops the unusable name and decodes with `DEFAULT_CHARSET` | refused at requirement 2 | `400` (a declaration nobody honoured) |
| no charset, `DEFAULT_CHARSET` reconfigured to `iso-8859-1` | clean, wrong codec | refused at requirement 1 | `400` |
| declared `charset=utf-8`, `DEFAULT_CHARSET` reconfigured to `iso-8859-1` | clean UTF-8 — the declaration is what `MultiPartParser` receives | passes | **success** |
| declared `charset=utf-8`, consumer middleware assigned a non-UTF-8 `request.encoding` | clean, wrong codec | refused at requirement 1 | `400` (the declaration cannot mask the override) |
| no charset, malformed UTF-8 byte | replaced with `U+FFFD` | refused at requirement 3 | `400` |
| UTF-8 containing a literal `U+FFFD` | clean | refused at requirement 3 | `400` (the accepted narrowing) |

*Rejected alternatives: [rationale companion, Decision 17][rationale-d17].*

### Decision 18 — The body gate runs before Django's multipart parser

**Decision.** The body gate precedes Django's multipart parser under **two** arrangements, and
the package ships both: the ordering is supplied by the **middleware chain** where
`GraphQLRequestBodyBoundaryMiddleware` is installed, and by the **view itself** where it is
not. Neither reimplements token validation, and neither adds a required `MIDDLEWARE` entry.
Both enforce the cap and CSRF. The chain checks the mount identified by the callback.
If a wrapper routes to another mount, the second view checks its limit at dispatch.

**The chain-supplied arrangement.** `GraphQLRequestBodyBoundaryMiddleware` runs the
whole boundary from `process_view`, which Django calls after URL resolution and before any
later middleware's `process_view` — hence before the CSRF middleware's. It holds no policy of
its own: it reaches the limit, the refusal statuses and the wire reasons by instantiating the
resolved view exactly as `View.as_view` does, so the limit it applies is the recognized
mount's own `max_request_body_bytes`. An `HTTPException` becomes the same `text/plain` response upstream's
`dispatch` produces, so a client cannot tell from the response which side of the CSRF check
refused it.

Install it **immediately before the project's own CSRF entry**, by the full leaf dotted path
`django_strawberry_framework.middleware.request_body.GraphQLRequestBodyBoundaryMiddleware` —
`middleware/__init__.py` deliberately re-exports nothing, so importing the leaf module is the
opt-in, exactly as
[`spec-042`][spec-042] pinned for the toolbar middleware. A chain
that lists it *after* a CSRF entry is refused at startup with `ConfigurationError` rather than
allowed to fail open,
because that order would put the parse back in front of the cap. The audit compares entries by
**resolved class**, so a subclass of either side is recognized; where a chain carries more than
one CSRF entry it is judged against the **first**, since that is the entry whose `request.POST`
read would parse the body.

**The view-local fallback.** Where the chain does not supply the ordering, the package view is
`csrf_exempt` on the **outside** and runs Django's own CSRF check on the **inside**,
after the body gate. The fixed order inside the view is:

1. the outer dispatch callback carries the exemption, so the global
   `CsrfViewMiddleware.process_view` returns before it touches `request.POST` (its earlier
   `process_request` may still run and reads no body — it only reads the cookie secret);
2. resolve and enforce the package body limit, returning the controlled `413` immediately if
   a declared multipart size exceeds it — **before** `request.POST`, `request.FILES`,
   `MultiPartParser`, or any upload handler;
3. otherwise the sync view enters a private continuation wrapped with Django's public
   `csrf_protect`, which delegates to Strawberry's inherited `run`. The async view calls the
   hooks of the class behind that decorator itself, the check in a worker (consequence (a)
   below).

The exemption is stamped by the package, once, on the callback `as_view()` returns — each
view's `as_view` hands upstream's callback to the one private `views.py::_boundary_view`, so
both views get it and a URLconf author cannot forget it. That callback is a `functools.wraps`
wrapper whose async arm is a real coroutine function, so `AsyncDjangoGraphQLView` keeps being
dispatched on the event loop (its `as_view` refuses, with a `TypeError`, an upstream callback
that is not marked a coroutine function); when the chain prepared the
mount's view instance and the wrapper is called with the URL arguments that instance was set
up with, the wrapper dispatches on it instead of building a second one.

**The switch between them is per-request, not per-deployment.** The callback's `csrf_exempt`
value is a lazily-evaluated object rather than `True`, because whether the ordering is supplied
by the chain is not known when a URLconf is imported and a deployment must not have to state
the same fact twice. It reads **false for a request whose boundary a chain entry has actually
run** — the narrow fact, and the load-bearing one, since that is the request whose body is
proven measured — and **true for every other request**. So there are three states, not two:

- the chain ran the boundary, the exemption is false, and the deployment's own configured CSRF
  class runs in full, after the cap;
- no boundary middleware is installed, the exemption is true, and the view supplies the
  ordering itself exactly as it does with this middleware absent;
- the middleware is installed but **declined this callback** (below), the exemption is true,
  and the request keeps the view-local arrangement. The CSRF **class** degrades to Django's
  stock `CsrfViewMiddleware` for that request; the **ordering** does not degrade, and the cap
  still runs.

The guarantee is scoped to the chain that handles the request. A nested handler invoked inside
another handler's response cycle is a different chain, and the arrangement each request gets is
the one its own chain supplies. The package callback clears the request's stamp on entry, after
every `process_view` has run, so a package callback a resolver calls under `csrf_protect` with a
request of its own, which travelled no chain, keeps the view-local arrangement
(`examples/fakeshop/test_query/test_transport_chain_api.py::test_a_protected_callback_called_in_a_resolver_measures_before_csrf`).

**Which callbacks the middleware runs a boundary for.** It recognizes a package view by
attribute, never by importing the view classes: the marker `views.py::_boundary_view` stamps,
a `view_class` that is a class and a `view_initkwargs` mapping. It never calls anything that
is not a class. Every other callback is declined and keeps the view-local arrangement.
When constructing the class from those kwargs or narrowing its result to a Django `View`
raises `TypeError`, the middleware declines the callback. The request stays unstamped and
retains the view-local arrangement. This includes a dynamic wrapper whose copied `as_view`
bookkeeping lacks the schema it supplies when building the actual package view per request.

**Routed wrappers.** When `functools.wraps` copies a configured mount's attributes, the
middleware prepares that mount and checks its cap before CSRF. If the wrapper dispatches
another mount, the new view checks its own cap too. A request must satisfy both limits
to proceed. On a cookie-bearing multipart POST, CSRF can parse the form before the
second check. Without the boundary middleware, only the dispatched mount's cap applies.
A wrapper that copies a bare `as_view()` without a schema retains view-local ordering
because the middleware cannot construct that view.

**Changed URL arguments.** The middleware sets the view up with the URL arguments Django
resolved. When a decorator or a later `process_view` changes them, the callback builds a
second view with the arguments it is called with, so `self.args` and `self.kwargs` read the
same as without the middleware
(`examples/fakeshop/test_query/test_transport_chain_api.py::test_a_mount_reads_the_url_arguments_its_callback_was_called_with`).
Names are compared by equality and values by identity: a value replaced by an equal one is a
change
(`examples/fakeshop/test_query/test_transport_chain_api.py::test_a_mount_reads_the_objects_passed_to_its_callback`),
and the comparison never evaluates a lazy one
(`examples/fakeshop/test_query/test_transport_chain_api.py::test_a_lazy_url_argument_is_not_evaluated_before_the_view_reads_it`).
`setup` then runs once with each set of arguments, and the second view checks its own cap at
dispatch, as a routed wrapper's does.

Forging the marker remains outside the threat model. Errors outside that narrow guard still
surface. Errors from `setup` propagate, and a recognized boundary that raises anything but
`HTTPException` surfaces that mount's own failure **exactly as it would with this middleware
uninstalled**. A guard around the boundary would sit across the body cap's own errors.

**The outer exemption is an ORDERING MECHANISM, NOT a CSRF bypass**, and this spec says so in
those words because it is the single sentence most likely to be misread. Every request that
gets past the body boundary still undergoes Django's **complete** CSRF implementation, from
Django's own code: cookie and header tokens, form tokens, `Origin` / `Referer` checks,
`CSRF_FAILURE_VIEW`, cookie rotation, and `Vary: Cookie`. The view's own CSRF step is
package-owned and non-optional; there is **no consumer bypass switch**, no setting, and no
view kwarg that disables it.

**The invariant it buys.** Because the view takes its own CSRF step whatever the chain holds,
the GraphQL POST endpoint stays CSRF-protected **even if a consumer omits `CsrfViewMiddleware` from
`MIDDLEWARE` entirely**. The reordering therefore strengthens the boundary it reorders.
Django's own `csrf_protect` docstring settles the double-processing question — "Using both, or
using the decorator multiple times, is harmless and efficient" — so a project with the global
middleware installed pays one more cookie-secret read on the sync view, two more on the async
one, and nothing else. Where a CSRF check has already run for this request, Django's own
`csrf_processing_done` makes every later `process_view` a no-op, which is what makes **exactly one complete CSRF check** the guarantee in
all three states rather than one-or-two.

**Why the declared gate needs this at all.** `CsrfViewMiddleware._check_token` reads
`request.POST.get("csrfmiddlewaretoken", "")` for every cookie-bearing POST — even one that
will ultimately authenticate through the `X-CSRFToken` header — and `_check_token` runs from
`process_view`, before the view's `run` reaches
`_enforce_request_body_limit`. On a multipart request that single access invokes Django's
multipart parser and the upload handlers. Without one of the two arrangements above, the
declared gate would therefore run **after** the parser it claims to precede
([Decision 7](#decision-7--the-app-level-body-cap-lives-in-the-package-django-view-counted-not-declared)
step 3). A plain `Client()` disables CSRF, so the global middleware exits before
`_check_token` and a row driven that way observes only the view-local branch: status `413`
alone is not evidence of ordering
([Decision 13](#decision-13--test-strategy-which-existing-tests-change-and-why)).

**What this does not change.** ASGI has already received and spooled the raw body in either
case; that half is unfixable in the application and is
[Decision 8](#decision-8--the-deployment-layer-cap-is-a-co-requirement-not-an-alternative)'s
deployment-layer co-requirement. What the reorder buys is that Django's **parser** and
**upload handlers** no longer run on a payload the package has already decided to refuse.

**Two consequences worth naming rather than discovering.** (a) `csrf_protect`'s
pre-processing is synchronous inside its async wrapper, so on the event loop
`CSRF_FAILURE_VIEW`, the upload handlers the token check's `request.POST` read drives, and the
session read under `CSRF_USE_SESSIONS` could not read the database. `AsyncDjangoGraphQLView`
therefore runs `process_request` and `process_view` of Django's stock `CsrfViewMiddleware` in the
worker hop that evaluates the actor, after it, and returns a refusal from there; a request with
no `user` makes the hop too. It then awaits Strawberry's inherited `run` and hands the answer to
the same middleware's `process_response`, which sets the cookie; for a template response that
call waits for the render, as it does under `csrf_protect`. (b) An
`HTTPException` raised inside the inherited `run` (a `400` from the wire contract, say) unwinds
without reaching `process_response` on either view, so those error responses do not
carry a rotated CSRF cookie; the `413` is raised before the check entirely.

*Rejected alternatives: [rationale companion, Decision 18][rationale-d18].*

### Decision 19 — A Django-backed WebSocket Host boundary, beside Channels' Origin check

**Decision.** The package adds a **WebSocket Host boundary**, and adds it by *calling Django*
rather than by implementing one. One small **private** ASGI middleware,
`DjangoWebSocketHostValidator`, builds Django's own ASGI request adapter, `ASGIRequest`, over a
fresh scope holding only the handshake's Host inputs, and calls the public `request.get_host()`.
The package parses and matches no hostnames itself.

The composition is:

```python
DjangoWebSocketHostValidator(
    AllowedHostsOriginValidator(
        AuthMiddlewareStack(URLRouter([re_path(websocket_url_pattern, consumer)])),
    ),
)
```

**Host and Origin stay two separate checks.** Host answers *which server authority the client
addressed*; Origin answers *which browser origin initiated the socket*. Passing one must never
substitute for passing the other, and the router's docstring names the specific check that
delivers each. Channels' validator is left untouched, and the package consumer answers
upstream's own consumer-side Origin hook in its favour
([Decision 11](#decision-11--a-websocket-consumer-classfactory-injection-seam-with-a-revalidating-package-default)).

**Where it lives, and why not in `routers.py`.** In `consumers.py`, beside the consumer
factory: that module is already the WebSocket-transport module, it is already `channels`-free
at import time with its `channels` imports made inside coroutines, and the denial reuses
`channels.security.websocket.WebsocketDenier` — imported the same way — so a denied `Host`
handshake looks byte-identical on the wire to a denied `Origin` handshake. `routers.py` stays
a composition module that *names* wrappers rather than defining them, which is the shape it
already has for `AllowedHostsOriginValidator` and `AuthMiddlewareStack`. The module
docstring's first line names the Host boundary, which matters mechanically:
`scripts/build_tree_md.py` renders that exact line.

**Django's ASGI request adapter supplies the semantics; the package supplies its inputs.**
The validator builds `django/core/handlers/asgi.py::ASGIRequest`, the request Django's ASGI
handler builds for every HTTP request, so WebSocket and HTTP answer the same question through
the same code. The package decides one thing, what the adapter is handed:

- the handshake's `Host` and `X-Forwarded-Host` headers, matched on the Latin-1-decoded,
  case-folded header **name** (never on the `META` key the adapter derives from it: Django
  6.0.0's adapter maps an underscore spelling such as `x_forwarded_host` onto the same key),
  every occurrence kept in order, so an ambiguous duplicate `Host` reaches the adapter's
  comma-join (`django/core/handlers/asgi.py::ASGIRequest.__init__` #"join(value) for name")
  and fails validation exactly as it does on HTTP rather than being silently reduced to one
  value; `X-Forwarded-Host` is included so `USE_X_FORWARDED_HOST` behaves identically to HTTP;
- `scope["server"]`, unchanged, from which the adapter installs `SERVER_NAME` /
  `SERVER_PORT`, and, when the scope carries no server at all, Django's own literals
  `SERVER_NAME = "unknown"` and `SERVER_PORT = "0"`, the pair `HttpRequest._get_raw_host`
  reconstructs the host from when no host header is present. Naming them is what makes the
  resulting **verdict** derivable rather than assumed: `"unknown"` with port `"0"`
  reconstructs to `"unknown:0"`, so a handshake carrying no host header, no
  `X-Forwarded-Host` and no `scope["server"]` is **denied** under any `ALLOWED_HOSTS` that
  does not contain `"unknown"` or `"*"`;
- a **fresh** scope, never the handshake's own: `ASGIRequest.__init__` parses
  client-controlled fields eagerly (the `Content-Type` header raises `BadRequest` or
  `ValueError`, by Django release; a non-UTF-8 `query_string` raises `UnicodeDecodeError`),
  and only `DisallowedHost` may become a denial. `method` and `path` are present only because
  the constructor reads them; `get_host()` reads neither. No `scheme` is passed: the adapter
  answers `"http"`, and `is_secure()` is false for a `ws` or `wss` scope as well;
- nothing else. `X-Forwarded-Port` and the `SECURE_PROXY_SSL_HEADER` header move only a
  hostless handshake's reconstructed port, and passing them would let a client-supplied port
  admit a handshake whose server address alone fails (a `scope["server"]` port of `None`
  under `USE_X_FORWARDED_PORT`). A hostless handshake is therefore validated against the
  server's own name and port.

`HttpRequest.get_host()` then **exclusively owns** syntax checking, port removal, IPv4 and
IPv6 handling, trailing-dot behavior, `ALLOWED_HOSTS` matching, wildcards, and the
`DEBUG`-and-empty-`ALLOWED_HOSTS` localhost defaults. The package contributes the choice of
inputs and nothing else.

**Only `DisallowedHost` becomes a denial.** The validator catches `DisallowedHost` and denies
the handshake **before authentication and before the consumer is constructed**. Any other
exception propagates: a bug in the projection must stay visible rather than being normalized
into "that host is not allowed", which would be indistinguishable from correct operation. The
denial is logged where Django logs the same refusal on HTTP
(`django/core/handlers/exception.py::response_for_exception`): on
`django.security.DisallowedHost` at `ERROR`, with the exception's message and the exception
attached, so a deployment that already routes or silences that logger covers the handshake
too. The record is server-side only; the wire stays identical to an `Origin` refusal.

**Why call Django rather than narrow the claim.**
`channels.security.websocket.OriginValidator.__call__` reads the `Origin` header and nothing
else, and `AllowedHostsOriginValidator` is a factory that configures it with
`settings.ALLOWED_HOSTS`, or — under `DEBUG` with that setting empty — with its own hardcoded
`["localhost", "127.0.0.1", "[::1]"]`; the name is not evidence of behavior. That hardcoded
list is a second reason to delegate rather than to trust a name: in the same situation
`HttpRequest.get_host()` substitutes `[".localhost", "127.0.0.1", "[::1]"]`, so the leading
dot that makes Django accept every `*.localhost` subdomain is absent from Channels' list. Two
boundaries a reader would both call "allowed hosts" therefore already disagree about what the
`DEBUG` default means, which is exactly why the package's Host answer must be Django's own
`get_host()` and never a second expression of its own. Narrowing
the package's claim to Origin-only is the least surprising correction and is rejected,
because it leaves the handshake **accepting a hostile `Host`** with nothing else in the
stack to catch it: Django never sees the WebSocket handshake at all, so unlike HTTP there is
no other owner for the question. A boundary the package documents as absent is still absent.

**What this deliberately does not do.** It keeps Channels' validator untouched, invents no
second allowed-host matching algorithm, adds **no new setting** (WebSocket follows the
same Django configuration as HTTP, `ALLOWED_HOSTS` included), and works across supported
WebSocket protocol versions because the ASGI specification requires an HTTP/2 or HTTP/3
`:authority` pseudo-header to be exposed as a `host` header in `scope["headers"]`. The
validator stays **private** and package-owned; its contract is "adapt the ASGI handshake and
invoke Django's Host boundary", never "reimplement Django Host validation". A consumer who
wants a different Host policy configures `ALLOWED_HOSTS`, exactly as they would for HTTP.

*Rejected alternatives: [rationale companion, Decision 19][rationale-d19].*

## Implementation plan

| Slice | Where | Work | Risk profile |
|---|---|---|---|
| 1 | `routers.py`, `views.py`, `examples/fakeshop/config/urls.py`, `tests/test_routers.py`, `tests/test_views.py`, live tier | protocol split; required `django_application`; `websocket_url_pattern`; the package view; live middleware / Host / CSRF / header / cache / routing proofs | **HIGH** — the breaking change; every later slice builds on the shape |
| 2 | `views.py`, `_request_body.py`, `middleware/request_body.py`, `_boundary_ordering.py`, `conf.py`, live tier, `tests/test_views.py` | cumulative cap pre-parse, measured not materialized; the one private-attribute compatibility helper and its **three** probe outcomes ([Decision 7](#decision-7--the-app-level-body-cap-lives-in-the-package-django-view-counted-not-declared)); the two CSRF arrangements that check the recognized mount before `MultiPartParser`, including the ordering limit for a wrapper that dispatches a different mount ([Decision 18](#decision-18--the-body-gate-runs-before-djangos-multipart-parser)); `MAX_REQUEST_BODY_BYTES` + view kwarg; the regression matrix incl. the py3.10 / Django 5.2.x floor | MED-HIGH — the measurement pins private Django internals whose seekability shape differs by interpreter, the CSRF re-entry reorders a security middleware, and multipart interaction with the [`Upload`][glossary-upload-scalar] path is the sharp edge |
| 3 | `views.py` (the mixin's `parse_json` and `parse_query_params`, the charset and multipart guards, `_RawBodyRequestAdapter`), `test_products_api.py`, `test_transport_api.py`, `tests/test_views.py` | strict UTF-8 decode on the view's `parse_json`, fed by the view's own `request_adapter_class`, with its `RecursionError` and envelope refusals; the declared-`charset` refusal; the multipart control-document encoding + loss guard ([Decision 17](#decision-17--multipart-control-fields-stay-django-parsed-behind-a-strict-loss-detection-guard)) and malformed-`map` refusal | LOW-MED — the JSON-body half is measured behavior with one rejection branch; the multipart half adds a second boundary on a path Django decodes first |
| 4 | `routers.py`, `consumers.py` (WS consumer + 2 handler pre-hooks + the derived outbound-frame adapter + the private Host validator), `utils/sessions.py`, `utils/introspection.py`, `auth/sessions.py`, `tests/test_routers.py` | injection seam with a validated factory contract; the shared revalidation decision function; the adapter-level outbound-frame gate, its connection-scoped actor lease and its one close code ([Decision 16](#decision-16--revocation-is-connection-scoped-and-gated-at-the-websocket-adapters-outbound-frame-seam)); `DjangoWebSocketHostValidator` ([Decision 19](#decision-19--a-django-backed-websocket-host-boundary-beside-channels-origin-check)); window kwarg and its typed domain; the shared value-describer; the multi-yield revoke-mid-subscription matrix on both protocols | **HIGH** — async, per-frame, communicator-driven, and the lease is held across a send |
| 5 | `docs/`, glossary DB, kanban DB | setup recipe; transport guidance; GLOSSARY + TREE regen; card wrap | mechanical breadth; **no version literal, no `CHANGELOG.md`** |

## Helper-reuse obligations (DRY)

- **The settings read goes through `conf.py`'s existing `Settings` reader.** No local
  `getattr(settings, ...)`; `MAX_REQUEST_BODY_BYTES` joins the existing key block with
  its own module-level key constant, exactly like `NESTED_CONNECTION_STRATEGY`. The rule is
  about **package** settings — the `DJANGO_STRAWBERRY_FRAMEWORK` keys. A **Django** setting a
  decision requires be read verbatim to mirror Django's own expression is not a package
  setting and is read where the mirroring happens: `views.py::_form_encoding_is_utf8` reads
  `DEFAULT_CHARSET` through `conf.py::django_setting`, which returns Django's
  configured value at call time with no package key or default, because
  [Decision 17](#decision-17--multipart-control-fields-stay-django-parsed-behind-a-strict-loss-detection-guard)
  requires the exact pair `MultiPartParser.__init__` resolves.
- **The construction-time failure is [`ConfigurationError`][glossary-configurationerror]**,
  the package's single typed configuration error — not a new exception class, not
  `ImproperlyConfigured`, not `ValueError`.
- **The soft-`channels` guard is [`spec-041`][spec-041]'s.** `require_channels()` over
  [`require_optional_module`][glossary-require_optional_module], the
  `_CHANNELS_INSTALL_HINT` / `_CHANNELS_BROKEN_HINT` /
  `_STRAWBERRY_CHANNELS_BROKEN_HINT` triple, and the `_router_class` cache the
  [eviction-simulated absence][glossary-eviction-simulated-absence] tests depend on; the
  package consumer class is built inside the same guarded builder and cached with it. No
  second guard and no second lazy-export mechanism.
- **The WebSocket revalidation is one decision, reached from all three seams.**
  Each protocol handler subclass's admission hook awaits
  `consumers.py::revalidate_operation_actor` and delegates with `super()`; the derived
  adapter's `send_json` routes every information-bearing frame through
  `consumers.py::send_revalidated_operation_frame`. Both await
  `consumers.py::_authorized_or_revoked` under the lease they hold. It refuses an
  already-revoked connection without a read, asks `consumers.py::_actor_is_current` (window
  expiry, session reload, actor write-back) otherwise, and answers every refusal through
  `consumers.py::_revoke_connection`
  ([Decision 16](#decision-16--revocation-is-connection-scoped-and-gated-at-the-websocket-adapters-outbound-frame-seam)).
  The two handler subclasses carry two further hooks each: a `handle` that contains a
  message-loop escape through one shared guard
  (`consumers.py::_contain_message_loop_failure`), and an `__init__` that delegates with
  `super()` and then calls **one** shared installer
  (`consumers.py::_install_stop_aware_schema`) — so the stop-aware result source, like the
  revalidation, is single-sited and serves both protocols from one mechanism rather than
  being spelled once per protocol
  ([Decision 16](#decision-16--revocation-is-connection-scoped-and-gated-at-the-websocket-adapters-outbound-frame-seam)
  "How a revoked operation stops").
  The actor lease, the revocation state machine and the last-validated timestamp are all
  **connection-scoped**, in the two homes a connection already has: the state machine on the
  one consumer instance Channels creates per connection, the timestamp and the lease on that
  connection's ASGI `scope` — never three parallel caches keyed by protocol. The lease is on
  the scope rather than the instance for the reason
  [Decision 16](#decision-16--revocation-is-connection-scoped-and-gated-at-the-websocket-adapters-outbound-frame-seam)
  gives: it is the one piece of this state the opt-in `auth` layer must also be able to
  acquire, and neither layer may import the other. The state machine is on the instance for
  the mirror reason: nothing outside this module transitions it, and the close attempt it owns
  is a connection-lifetime task rather than an operation-lifetime one.
- **The WebSocket Host boundary calls Django and matches nothing itself.**
  `DjangoWebSocketHostValidator` builds Django's own `ASGIRequest` over the handshake's Host
  headers and server address and calls the public `HttpRequest.get_host()`; `ALLOWED_HOSTS`
  matching,
  wildcards, port and IPv6 handling, trailing dots, and the `DEBUG` localhost defaults are
  Django's alone, and no second allowed-host expression exists in the package
  ([Decision 19](#decision-19--a-django-backed-websocket-host-boundary-beside-channels-origin-check)).
- **The multipart control-field guard is one helper on the existing mixin.** Both views'
  `parse_multipart` overrides are thin delegates over it, in the same shape the two `run`
  overrides already take — the sync one two statements, the async one three, because the async
  request adapter's form data must be awaited before it can be handed over — and the `400`
  the helper raises reuses the one `_JSON_PARSE_REASON` constant, while each override answers a
  malformed `map` with Strawberry's own multipart reason (`_MULTIPART_PARSE_REASON`), so neither
  reason string is the package's invention
  ([Decision 17](#decision-17--multipart-control-fields-stay-django-parsed-behind-a-strict-loss-detection-guard)).
- **Neither CSRF arrangement reimplements any part of Django's check.** The fallback uses
  Django's `csrf_exempt` mark on the callback `as_view()` returns, both views' `as_view`
  stamping through the one `_boundary_view` so the two views cannot diverge, and then
  `csrf_protect` around the sync view's private continuation or, on the async view, Django's own
  `CsrfViewMiddleware`, its check called in a worker. The chain-supplied arrangement runs the deployment's own
  configured CSRF class untouched, in its own chain position. No package-authored token
  validation, cookie rotation, or `Vary` handling exists anywhere, and the ordering audit
  resolves `MIDDLEWARE` entries by class and wraps none
  ([Decision 18](#decision-18--the-body-gate-runs-before-djangos-multipart-parser)).
- **The actor is written back to `scope["user"]` rather than plumbed to readers.** The
  existing [Channels request adapter][glossary-channels-request-adapter] and
  [`request_from_info`][glossary-request_from_info] single-siting is preserved; this card
  adds **no** new request-context decoder, per that helper's hard single-siting rule.
- **The view subclasses upstream rather than reimplementing it.** Six overridden hooks, and,
  the malformed-`map` refusal named below aside, **every decision body sits once: on the one
  private `_RequestBodyBoundaryMixin` the two views share, on the module-level `_boundary_view`,
  or, for the digit-limit refusal, in `_json_decode.py::decode_json`** — that single-siting, not
  the placement of the override itself, is what stops the sync and async colours diverging. Three
  of the six are hosted on the mixin directly, because upstream spells them identically on both
  views: `parse_query_params`, which keeps `parse_json`'s envelope check off the GET parses,
  `decode_json`, which answers an integer literal past the digit limit, and `parse_json` for the
  wire contract
  ([Decision 9](#decision-9--the-strict-utf-8-wire-contract-is-enforced-by-the-package-view-its-own-body-source-one-strict-decode)).
  The other three are declared on each concrete view, because upstream itself splits them by
  colour and a mixin cannot be both: `as_view` for the CSRF ordering, whose callback is a
  coroutine function on the async view and whose stamping body is `_boundary_view`
  ([Decision 18](#decision-18--the-body-gate-runs-before-djangos-multipart-parser)), `run` for
  the cap
  ([Decision 7](#decision-7--the-app-level-body-cap-lives-in-the-package-django-view-counted-not-declared)) and
  `parse_multipart` for the control-field guard
  ([Decision 17](#decision-17--multipart-control-fields-stay-django-parsed-behind-a-strict-loss-detection-guard)).
  Each of those three per-view pairs delegates thinly onto the shared bodies and carries no body
  policy of its own beyond the malformed-`map` refusal: the `except` clause in which each
  `parse_multipart` catches the shared `_MULTIPART_TRAVERSAL_ERRORS` and raises the shared
  `_MULTIPART_PARSE_REASON`; what the parse returned goes through the mixin's one check for a
  replaced operation. The async `run` alone also evaluates the
  request actor ([Decision 6](#decision-6--the-graphql-http-endpoint-is-a-package-owned-django-view-in-the-consumers-urlconf)) and runs the CSRF check in one asgiref `sync_to_async` worker; that step has no sync counterpart and so no mixin home. The view also sets `request_adapter_class` to the
  package's own `_RawBodyRequestAdapter`, which is a class-attribute substitution rather than
  a method override. Every other behavior is inherited from
  `strawberry.django.views.GraphQLView` / `AsyncGraphQLView`.
- **The UTF-8 decode is one `parse_json` override that delegates with `super()`**, so
  upstream stays the only JSON parser in the path; no patch module, no patched method, and
  no reimplemented parser anywhere. The `400` reason string reproduces *upstream's own*
  literal, which a test asserts against what upstream really raises.
- **The private-Django request-body interaction is single-sited in `_request_body.py`.** It
  is the only file in the package that names `HttpRequest._stream`, `_body`, or
  `_read_started`, it never raises `HTTPException` and never reads settings, and it hands the
  view one boolean; policy — which limit, what the `413` says — stays in `views.py`.
- **The `got {type} {value!r}` tail is rendered by `django_strawberry_framework/utils/introspection.py::describe`**, the one
  owner of that fragment. On this transport it renders the received value in the refusals of the
  revalidation window, `websocket_url_pattern`, `websocket_consumer_class` (the class and factory
  refusals alike), and the view's cap resolution.
- **The session-store resolution is single-sited in `utils/sessions.py::session_store_class`**,
  imported by both `auth/sessions.py::logout_supported` and
  `consumers.py::_refreshed_actor`. One `SESSION_ENGINE` expression, hosted outside the
  opt-in `auth` package so neither caller drags the other in.
- **Live tests start with [`seed_data`][glossary-seed_data]** and route the schema through
  [`Schema reload discipline`][glossary-schema-reload-discipline]'s
  `reload_all_project_schemas()`; the body-cap and header tests use
  [`TestClient`][glossary-testclient] or a raw `django.test.Client` where CSRF
  enforcement (`Client(enforce_csrf_checks=True)`) or a custom `Host` header is required.
  A view configured differently from fakeshop's mounted one (e.g. `graphql_ide=None`)
  uses the existing [Probe URLconf][glossary-probe-urlconf] pattern rather than a new
  harness.

## Edge cases and constraints

- **`APPEND_SLASH` and `POST /graphql`.** With `path("graphql/", ...)`,
  `CommonMiddleware` answers `GET /graphql` with a `301`; under `DEBUG=False` a `POST` to
  `/graphql` also gets a `301`, which most HTTP clients will not re-`POST`. Under
  `DEBUG=True` it is not a redirect at all:
  `CommonMiddleware.get_full_path_with_slash` raises `RuntimeError` for `DELETE` / `POST` /
  `PUT` / `PATCH` rather than lose the body, so the same request is a `500` on the stack a
  reader is most likely to test it on. The two deliberate resolutions are to post to the
  trailing slash or to declare both patterns.
- **Django's cap may fire before the package's, and it answers `400` on both transports.**
  If `DATA_UPLOAD_MAX_MEMORY_SIZE` < `MAX_REQUEST_BODY_BYTES`, Django raises
  `RequestDataTooBig` first — but lazily, out of `HttpRequest.body` inside the view, so
  `response_for_exception` maps the `SuspiciousOperation` to a **`400`** on ASGI exactly as
  on WSGI. `ASGIHandler.create_request`'s `413` branch guards only request *construction*,
  which never reads the body, so it never fires for this flow (see
  [Current state](#current-state)). The package's own ceiling is the `413`. Both are correct
  outcomes; the tests assert which fired so the two ceilings are never confused.
- **Never lower `DATA_UPLOAD_MAX_MEMORY_SIZE` in a test row that drives the ASGI handler.**
  The supported Django range diverges there on a body with no declared length: on the
  5.2.x series and from 6.0.4 Django's actual-size check rejects the spooled body, on
  6.0.0 through 6.0.3 no such check exists and the request succeeds. Django's ceiling is
  therefore exercised **only** through the declared-`CONTENT_LENGTH` path, which is identical
  on every release, and every
  ASGI-driven row leaves Django's knob at its default — which is what makes the floor-parity
  row (Test plan row 18) bit-identical rather than merely green.
- **A garbage `Content-Length` is Django's to answer, not the package's.** The package never
  *trusts* such a declaration — its declared-length reader returns `None` for both the absent
  and the unparsable shape, the fail-safe direction — so the counted check runs and can
  refuse an over-limit body with the package's own `413` on its own evidence. A body within
  the cap then reaches `HttpRequest.body`, whose answer depends on the Django release. One that
  evaluates `int(self.META.get("CONTENT_LENGTH") or 0)` unguarded, which it does while
  `DATA_UPLOAD_MAX_MEMORY_SIZE` is set, raises `ValueError` where the request adapter reads the
  body, before any JSON parse or schema execution. One that guards the conversion reads the
  declaration as `0` and returns what the request's stream holds: the received bytes on ASGI,
  and nothing on WSGI, where `WSGIRequest` sizes the stream from the same declaration. No
  over-limit body is parsed or executed in any of these cases, and Django's answer to a body
  within the cap is the same on a mount with the cap disabled.
  No test asserts a status code for this shape, deliberately: doing so would pin Django's
  answer as a package contract, and the two ways to avoid it — counting `request.body` or
  rewriting `META` so the declaration parses — are both rejected by name for
  [Decision 7 in the rationale companion][rationale-d7].
  A conforming server rejects such a header before Django sees it.
- **`request.body` is single-shot, and the cap must leave it usable.** Reading it caches
  `_body` and rebinds `_stream`; reading the *stream* first sets `_read_started` and makes a
  later `request.body` raise `RawPostDataException`. The cap therefore never reads through
  `request.body` and never writes `_body`: it size-probes where the stream allows it, and
  where it must read it reads through `request.read` in bounded chunks and then restores the
  request to an unread shape — old stream closed, a rewound `BytesIO` over the same bytes
  installed, `_read_started` back to `False` — which is a shape Django itself both produces
  and accepts, so Strawberry's later `request.body` returns the original bytes byte-for-byte
  with Django's own ceiling still applied. A request whose stream another component already
  consumed without caching `_body` cannot be measured at all; the cap defers there rather
  than translating that component's `RawPostDataException` into a misleading `413`
  ([Decision 7](#decision-7--the-app-level-body-cap-lives-in-the-package-django-view-counted-not-declared)).
- **`SpooledTemporaryFile` does not declare `seekable()` at the Python 3.10 floor.** It
  became an `io.IOBase` subclass only in 3.11, so ASGI's body file is seekable *in fact* on
  every supported Python but advertises nothing at the floor this card protects; WSGI's
  `LimitedStream`, by contrast, does declare `seekable()` and returns `False`, with `tell()`
  raising `io.UnsupportedOperation`. The measurement therefore believes `seekable()` when the
  method exists — poking a stream that says no is undefined, and a misbehaving one would
  corrupt the read position — and lets `tell()` decide when it does not. Anything narrower
  drops the ASGI spool onto the read branch at exactly the interpreter the floor gate exists
  for: green on the dev stack, guarantee lost where it matters.
- **A size probe that answers zero or less is a measurement failure.** A queue- or
  iterator-backed stream that can report a position but not take one returns the offset it
  was handed, under-reporting the end, and zero taken at face value would read as "within the
  limit" with no byte read anywhere, the one answer a size probe must never be believed on.
  A probe answering zero or less therefore yields no measurement at all and the bounded read
  supplies the bound
  ([Decision 7](#decision-7--the-app-level-body-cap-lives-in-the-package-django-view-counted-not-declared)
  "An unmeasurable stream goes to the bounded read"). What no probe can catch is stated rather than implied away: a *plausible*
  lie — an end that is wrong but still ahead of the position — is indistinguishable from a
  measurement without reading the bytes it describes, which is the work the probe exists to
  avoid.
- **Multipart must not be materialized.** Reading `request.body` on a multipart request
  forces the whole payload into memory and defeats Django's streaming upload handlers,
  breaking the [`Upload` scalar][glossary-upload-scalar] /
  [`DjangoMutation`][glossary-djangomutation] file path. The cap branches on
  `views.py::_is_multipart_form_post` (a `multipart/form-data` **POST**) and applies the
  declared-size gate only.
- **The declared multipart gate is an ordering property, not just a cap property.** It runs
  before `MultiPartParser` only because something supplies the ordering — the boundary
  middleware from its chain position, or the view being `csrf_exempt` outside and
  running Django's check inside
  ([Decision 18](#decision-18--the-body-gate-runs-before-djangos-multipart-parser)).
  A regression that proves the gate with a plain `Client()` proves nothing about ordering,
  because that client disables CSRF and the global middleware exits before it reads
  `request.POST`. `Client(enforce_csrf_checks=True)` with a real cookie and header, plus a
  parser or upload-handler sentinel, is the only shape that observes it.
- **A consumer middleware that reads `request.POST` before the view still defeats the
  ordering.** The package can only guarantee that *its own* CSRF check does not parse
  first; a project middleware that touches `request.POST` on the way in has already invoked
  Django's parser, and the cap then refuses a request whose parse already happened. That is
  stated rather than silently assumed away, and it is the same honesty the
  already-materialized-body case gets in
  [Decision 7](#decision-7--the-app-level-body-cap-lives-in-the-package-django-view-counted-not-declared).
- **The multipart control-field guard runs on the values, never on the wire bytes.** Django
  has already decoded them; the guard checks the *declared* encoding, the encoding Django
  actually decodes with, and the presence of `U+FFFD`, and it **refuses** a document that
  legitimately contains a literal `U+FFFD` — the one deliberate false positive of the contract
  ([Decision 17](#decision-17--multipart-control-fields-stay-django-parsed-behind-a-strict-loss-detection-guard)).
  It must not be written as a `bytes` decode, because there are no bytes left to decode.
- **An over-long integer literal is valid JSON the interpreter refuses.** RFC 8259 sets no
  bound on a number's digits; CPython's integer string conversion limit does, and raises a
  plain `ValueError` that neither upstream caller catches. The decode seam translates
  any exact `ValueError` from the cooperating decode chain, including this refusal and a
  consumer decoder's own plain `ValueError`, so upstream answers it as unparsable JSON.
  The original error is `__cause__`, and subclasses pass through as raised. A float literal
  parses independently of this limit. GraphQL-document literals use graphql-core's coercion
  ([Decision 9](#decision-9--the-strict-utf-8-wire-contract-is-enforced-by-the-package-view-its-own-body-source-one-strict-decode)).
- **GET requests carry no body.** The cap is a no-op on GET; the `variables` /
  `extensions` query-param size is a `DONE-047-0.0.14` concern, and
  `_RequestBodyBoundaryMixin.parse_query_params` keeps the body-envelope check off those parses.
  Every GET query-string parameter, `query` and `operationName` included, is decoded by Django,
  not by the strict decode: under WSGI a usable declared `charset` selects the codec, and an
  undecodable percent-escape becomes `U+FFFD`
  ([Decision 9](#decision-9--the-strict-utf-8-wire-contract-is-enforced-by-the-package-view-its-own-body-source-one-strict-decode)).
- **`ALLOWED_HOSTS = []` with `DEBUG=True`** (fakeshop's shape) makes Django substitute
  `[".localhost", "127.0.0.1", "[::1]"]` — so every `*.localhost` subdomain is accepted, by
  virtue of the leading dot, and so is the IPv6 loopback. The hostile-`Host` live test must
  therefore assert a
  `400` from Django's own host validation, and must not depend on fakeshop's `DEBUG`
  value; it sets `ALLOWED_HOSTS` explicitly with `override_settings`. The **WebSocket**
  hostile-`Host` row inherits the same constraint for the same reason and through the same
  `HttpRequest.get_host()` code path
  ([Decision 19](#decision-19--a-django-backed-websocket-host-boundary-beside-channels-origin-check)),
  which is the point of delegating: one configuration, one matcher, two transports. The row
  that matters is an **allowed `Origin`** paired with a **hostile `Host`**, because either
  check passing alone is not the contract.
- **The router's `"http"` value is an opaque callable.** The composition test asserts
  object identity with the supplied application rather than structural equality — there is
  nothing left to introspect, which is the point.
- **`lifespan` scope is unmapped.** Channels' `ProtocolTypeRouter` raises `ValueError` for
  unmapped scope types; uvicorn's startup probe logs its benign
  "ASGI 'lifespan' protocol appears unsupported".
- **A revalidation database error must fail closed.** A session-store or user-load failure
  during revalidation revokes and closes the connection and is logged; it never falls back to
  the stale cached actor, and it never lets the pending frame out. This mirrors the
  fail-closed posture the [auth mutations][glossary-auth-mutations] take after
  authentication. The guard catches `Exception`, so a cancellation raised while a task
  is being torn down propagates instead of being reported to the client as a revocation. Closing on a
  transient store failure is the accepted cost of fail-closed at a connection-scoped
  boundary: an actor the package cannot validate is an actor it cannot authorize a frame for,
  and a reconnect re-reads the session honestly
  ([Decision 16](#decision-16--revocation-is-connection-scoped-and-gated-at-the-websocket-adapters-outbound-frame-seam)).
- **The outbound gate must not deadlock or re-enter.** The connection's actor lease is held
  across the protected send, so nothing reached from inside that critical section may send
  another protected frame: the revoke-and-close path writes no operation `error` frame (which
  is why there is none —
  [Decision 16](#decision-16--revocation-is-connection-scoped-and-gated-at-the-websocket-adapters-outbound-frame-seam)),
  and `close` goes out through the adapter's own `close`, which does not pass through
  `send_json` at all. The one control frame a revoked operation reliably produces is
  `complete`, which both protocols emit when a result loop **ends normally** — which is how a
  revoked operation ends — and it is **not** delivered: the adapter's `send_json` writes
  nothing at all once the revocation is decided, so `complete` is dropped in the same arm as
  every other delegated frame rather than landing after the `4403`
  ([Decision 16](#decision-16--revocation-is-connection-scoped-and-gated-at-the-websocket-adapters-outbound-frame-seam)
  "Delegation is not unconditional").
- **Once revocation is decided no further JSON frame reaches the socket.** The
  suppression covers frames the adapter otherwise delegates untouched, because an end-of-operation
  `complete` committed after the `4403` would contradict the close, and because an ASGI send past
  the protocol's open state raises inside upstream's own operation task — which on
  `graphql-transport-ws` logs and re-raises it and on legacy `graphql-ws` lets it escape uncaught,
  so every revoked subscription would end in a failed task. The delegated arm reads
  the latch and writes under the connection's actor lease, so a control frame cannot commit
  after a concurrently published decision; it performs no session read. Closes are not gated
  by revocation: a close the connection's message handling issues afterwards still passes the
  adapter's `close`, and what the client observes then depends on the server
  ([Decision 16](#decision-16--revocation-is-connection-scoped-and-gated-at-the-websocket-adapters-outbound-frame-seam)
  "Delegation is not unconditional").
- **A revoked operation ends itself, and the ending is bounded.** The outbound checkpoint
  suppresses and revokes; it does not unwind the operation, and beyond the wait for the
  close it adds no suspension point of its own. The operation's own result loop ends at its
  next iteration through the stop-aware result source, the package closes the inner
  generator so the subscription's `finally` runs at the revocation, and the resolver is
  asked for no value after the suppressed one
  ([Decision 16](#decision-16--revocation-is-connection-scoped-and-gated-at-the-websocket-adapters-outbound-frame-seam)
  "How a revoked operation stops"). Cancellation is deliberately not the mechanism: a
  cancellation requested from a path that never yields to the event loop is never delivered,
  and while the operation runs on, no disconnect can begin on either protocol.
- **A close that the transport refuses must not be recorded as a close that happened.** The
  revocation state machine keeps "decided", "in flight" and "completed" separate, and the
  outcome is written by the attempt itself after its own `await` returned. A raised attempt
  returns the connection to `DECIDED` and the next permitted checkpoint retries, once; past
  `consumers.py::_MAX_REVOCATION_CLOSE_ATTEMPTS` the connection is abandoned and no further
  attempt is made. Information-bearing frames stay refused in every one of those states, which
  is the property that does not depend on the close reaching the wire
  ([Decision 16](#decision-16--revocation-is-connection-scoped-and-gated-at-the-websocket-adapters-outbound-frame-seam)
  "The close is a state machine").
- **A cancelled close attempt is never retried, and that is a ruling.** ASGI's `send` is
  unacknowledged, so a cancellation delivered mid-close leaves the outcome unobservable and a
  retry would risk a second `4403` for a close that probably succeeded. The attempt is the
  connection's own task, awaited through `asyncio.shield` so cancelling whichever
  client-cancellable operation started it cannot abandon it, and settled by the consumer's
  `disconnect` so it never outlives the connection
  ([Decision 16](#decision-16--revocation-is-connection-scoped-and-gated-at-the-websocket-adapters-outbound-frame-seam)).
- **The Host projection must not swallow its own bugs.** Only `DisallowedHost` becomes a
  denial, logged on `django.security.DisallowedHost` as Django logs it for HTTP; every other
  exception propagates
  ([Decision 19](#decision-19--a-django-backed-websocket-host-boundary-beside-channels-origin-check)).
  A projection bug that silently denied every handshake would be indistinguishable from
  correct `ALLOWED_HOSTS` enforcement, which is the worst possible failure mode for a check
  whose whole value is that it rejects.
- **The revalidation read is router-decided, not alias-pinned.** Per
  [Multi-database cooperation][glossary-multi-database-cooperation] the session and user
  reads honor their models' normal **Django database-router** decisions — the session engine
  and `channels.auth.get_user` each select their connection the way any Django read does, and
  the package captures no alias to force on them. (The word *router* is overloaded in this
  card: here it means Django's `DATABASE_ROUTERS`, never the ASGI
  [`DjangoGraphQLProtocolRouter`][glossary-djangographqlprotocolrouter].) A divergent-router
  deployment therefore gets exactly the routing it configured for those models, which is the
  cooperation the rule asks for; a stronger same-operation-alias guarantee is deliberately
  **not** claimed, because reaching it would mean reimplementing `get_user`.
- **A subscription over HTTP is never revalidated.** A `graphql-sse` or
  `multipart-subscription` stream of `AsyncDjangoGraphQLView` is one request, and it keeps
  that request's actor until it ends: a logout or a deactivated account neither closes it nor
  changes what its events resolve as. Revalidation is a property of the package's WebSocket
  consumer alone. A deployment bounds a stream's life at its server or proxy, or serves
  subscriptions over WebSocket where revocation matters.
- **An injected consumer class opts out of revalidation, not out of the wrappers.** All
  **three** wrappers — the package's `DjangoWebSocketHostValidator`, Channels'
  `AllowedHostsOriginValidator`, and `AuthMiddlewareStack` — are applied by the router around
  whatever is injected; a test asserts the full nesting order for an injected class as well
  as for the default. An injected class also opts out of the outbound-frame gate, because the
  gate is installed on the *package's* consumer through its `websocket_adapter_class`; that is
  the same explicit trade the admission hooks already carry, and the docs say so rather than
  implying the gate is structural like the wrappers are
  ([Decision 16](#decision-16--revocation-is-connection-scoped-and-gated-at-the-websocket-adapters-outbound-frame-seam)).
- **A positive `websocket_revalidation_window` is meaningless when a custom class is
  injected.** The constructor rejects that combination rather than silently ignoring the
  window — a knob that does nothing is worse than an error. An explicit `0.0` is accepted
  alongside an injected class, because it configures nothing either way and is already the
  public default: the rule keys on the window's effect, not on its presence in the call, and
  the alternative would be a private omitted-value sentinel in a public signature.
- **The async view's actor evaluation is eager.** Every admitted request
  pays one thread hop, which also runs the CSRF check, and
  a request that has a `user` and carries a session cookie pays the session and user
  lookup even when nothing reads the actor — a lazy read on the event loop cannot await, so
  evaluating up front is the only way a plain sync resolver, or an `async def get_queryset`
  before its first `await`, can read `request.user` there at all.
  A request with no session cookie loads nothing, and a body the boundary refuses is rejected
  before the evaluation runs ([Decision 6](#decision-6--the-graphql-http-endpoint-is-a-package-owned-django-view-in-the-consumers-urlconf)).
- **ASCII-only in `.py`**; trailing-comma layout via `scripts/check_trailing_commas.py`
  with explicit paths (never the repo-wide auto-fix, which would touch untracked
  concurrent work); `ruff format` + `ruff check --fix` after every edit;
  `path::QualifiedName` doc references swept when `routers.py`'s symbols change.
- **Coverage.** `fail_under = 100` holds over `views.py`, `_request_body.py`,
  `_boundary_ordering.py`, `middleware/request_body.py`, `consumers.py` and
  `utils/sessions.py`: the outbound-frame adapter and the Host validator both live in
  `consumers.py`, and the multipart guard and the CSRF re-entry both live in `views.py`. The
  cap's
  settings-precedence and
  validation branches, the measurement's per-stream-shape branches, and the window's domain
  arms are package-tier; every request-shaped row is live-tier. No branch of the measurement
  needs a `pragma: no cover`: each stream shape it distinguishes is reachable from a real
  request or from a stand-in that subclasses the production stream class. The adapter
  gate's delegated path needs a row per ungated frame type it must not validate **and** its
  post-decision twin, where the same types are dropped instead.
  The revocation state machine and the stop-aware result source add arms of their own that no
  happy-path row reaches: the raised-attempt arm in both of its outcomes (a retry permitted,
  and the bound spent), the second checkpoint that awaits an attempt already in flight rather
  than starting one, the connection teardown that settles an attempt whose starting checkpoint
  is gone, and the wrapper's revoked exit and its `StopAsyncIteration` exit. Each is reachable
  from a real
  communicator-driven connection with a controlled adapter or a controlled subscription, so
  none of them wants a `pragma: no cover`.

## Test plan

Maintainer-invoked gates only, per [`AGENTS.md`][agents].

**The HTTP boundary** (live, `examples/fakeshop/test_query/`):

1. A project middleware sentinel executes on the GraphQL HTTP route.
2. `SecurityMiddleware`'s configured headers appear on a GraphQL HTTP response
   (`X-Content-Type-Options`, referrer policy, and the HSTS header under
   `SECURE_HSTS_SECONDS`).
3. A hostile `Host` is rejected on GraphQL **HTTP** (`400`), under explicit
   `override_settings(ALLOWED_HOSTS=[...])`.
4. Cookie-authenticated mutations under `Client(enforce_csrf_checks=True)`: missing token
   → rejected, wrong token → rejected, correct token → succeeds.
5. An authenticated GET response is non-cacheable or varies on `Cookie`.
6. Routing policy: `/graphql/` matches; `/graphql` follows the documented `APPEND_SLASH`
   policy; `/graphql-admin` and `/graphqlanything` reach the rest of the URLconf or `404`.
7. `graphql_ide=None` and `allow_queries_via_get=False` are supported and proven on the
   package view (via a [Probe URLconf][glossary-probe-urlconf]).

**The router composition** (package, `tests/test_routers.py`):

8. `"http"` is the supplied Django application object, by identity.
9. `GraphQLHTTPConsumer` is not imported or referenced anywhere in `routers.py`.
10. Omitting `django_application` → `TypeError`; explicit `None` and a non-callable →
    [`ConfigurationError`][glossary-configurationerror] whose message names the
    requirement and its two-place setup.
11. `websocket_url_pattern` exact-match matrix: `/graphql`, `/graphql/` connect;
    `/graphql-admin`, `/graphqlanything`, `/graphql/extra` do not.
12. The WebSocket Origin / auth / schema-passthrough /
    [eviction-simulated absence][glossary-eviction-simulated-absence] tests named in
    [Decision 13](#decision-13--test-strategy-which-existing-tests-change-and-why) pass.

**The body cap** (live, plus package-tier for the knob):

13. No `Content-Length`; declared below, at, and above the limit; a declared-small body
    whose streamed content exceeds it; a body arriving in multiple ASGI fragments that
    crosses the boundary.
14. JSON, malformed JSON, and multipart bodies each hit the documented outcome.
15. An early `413` with **proof that neither JSON parsing nor schema execution ran** — a
    resolver / parse sentinel that must not fire — **and proof that the refusal itself is
    bounded**: a seekable ASGI body file far larger than the cap whose `read` raises if the
    cap ever calls it is still refused (in-memory and rolled-to-disk, absent and understated
    `Content-Length`); a non-seekable over-limit stream delivers at most `limit + 1` bytes
    and no single requested size exceeds it; a body an earlier middleware already cached is
    refused from that cache with the stream unreadable; and an under-limit control reaches
    Strawberry byte-for-byte, `_body` absent and `_read_started` `False`, through the
    rewound stream the cap installed. A full body whose probe answers zero — an
    **under-reported end** — is refused a *measurement* only and the bounded read supplies the
    bound: `413` after one bounded read, with bytes demonstrably left unread. Its control is a
    **genuinely empty** body on an honest stream, allowed after one bounded read of that same
    `limit + 1` size, so the probe's zero is never taken on trust. A stream whose `tell()`
    raises `io.UnsupportedOperation` is bounded by the read too
    ([Decision 7](#decision-7--the-app-level-body-cap-lives-in-the-package-django-view-counted-not-declared)
    "An unmeasurable stream goes to the bounded read"). The **bounded read's own** failure
    gets two rows on both views, backed by a non-seekable stream whose `read` raises after zero
    bytes and after a partial prefix: the package's own controlled rejection with its exact
    reason (never `UnreadablePostError` escaping as a `500`), a read count showing the loop
    stopped at the failure rather than retrying, `_body` absent, the consumed stream neither
    closed nor replaced, `request.body` raising Django's `RawPostDataException` so no partial
    body can reach Strawberry, and exactly one `WARNING` naming the stream's class and
    carrying the `UnreadablePostError` traceback; a third row covers a consumed stream whose
    `close` raises
    ([Decision 7](#decision-7--the-app-level-body-cap-lives-in-the-package-django-view-counted-not-declared)
    "The bounded read is guarded against a broken client"). Live on both views, a WSGI client
    that hangs up mid-body gets that `413` with one `WARNING`, and an undeclared ASGI body a
    project middleware already read is served at the cap and refused one byte past it. A
    bounded read asks for at most 1 MiB at a time, so a body at the default cap takes one
    data read.
16. Which ceiling fired: package cap vs. Django's `DATA_UPLOAD_MAX_MEMORY_SIZE`, both
    directions.
17. `max_request_body_bytes=` view kwarg beats `MAX_REQUEST_BODY_BYTES`; the setting beats
    the default; `None` disables the package cap.
18. Parity across the supported **py3.10 / Django 5.2.x floor** and the current stack
    (isolated venvs; never the shared `.venv`).

**The wire contract** (live, plus package-tier):

19. UTF-16 and UTF-32, BOM and BOM-less → `400`.
20. Ordinary UTF-8 → unchanged success.
21. Malformed UTF-8 → `400`.
22. UTF-8 BOM → `400`.
23. Sync and async transports behave identically.
24. The rejection is attributable to the strict
    decode on the package view's `parse_json` — reached through the view's own body source,
    which is pinned structurally as well as behaviorally:
    `DjangoGraphQLView.request_adapter_class` **is** `_RawBodyRequestAdapter`, that adapter
    hands over the identical bytes upstream's own adapter raises on, and
    `AsyncDjangoGraphQLView` stays on upstream's async adapter so a "symmetrization"
    cannot take those bytes away. An integer literal one digit past the interpreter's default limit, in each
    of these positions (an unused variable, `extensions`, `operationName`, a
    nested negative, a batch element, a bare scalar body, a GET parameter, a multipart
    control document), gets upstream's own `400` and text on both views, live, against a
    control one digit shorter that executes;
    over WebSocket the package consumer closes `4400` / `"WebSocket message must be valid
    JSON"` on `graphql-transport-ws` and drops the frame on legacy `graphql-ws`, with no
    server-side failure logged. Package rows pin the translated error's `__cause__`, the
    untouched `UnicodeDecodeError` subclass, and that a delegating consumer `decode_json`
    still gets the translation.

**Actor revalidation** (package, communicator-driven):

25. Establish a socket, then revoke / flush / disable the session through a **separate**
    request; the next operation is refused **without reconnecting**, as a connection close
    (`4403` / `"Forbidden"`) with **no** preceding operation `error` frame
    ([Decision 16](#decision-16--revocation-is-connection-scoped-and-gated-at-the-websocket-adapters-outbound-frame-seam)).
    Both tiers of "separate"
    are owed and neither subsumes the other: a **real second HTTP request** — an
    `AsyncClient` carrying the socket's own session cookie to a logout view on a
    [Probe URLconf][glossary-probe-urlconf], while the communicator stays open, asserting it
    resolved the same session key and actor *before* asserting the denial, so the real
    cookie / middleware / session-backend lifecycle is what invalidates the socket — plus the
    direct mutators (session flush, user disabled, user deleted, password rotated) as precise
    unit controls, one revocation shape each. The running-subscription row repeats the real
    logout under every server-side engine; the user-row shapes and an age past
    `SESSION_COOKIE_AGE` repeat under `signed_cookies`, where two rows pin the limit instead: a
    logout elsewhere leaves the socket open on both protocols, and a shorter `set_expiry()` does
    not end it.
26. A valid session keeps executing, and the refreshed actor — not the connect-time one —
    is what the next operation observes at
    [`request_from_info`][glossary-request_from_info], the single read the
    [`get_queryset` visibility hook][glossary-get_queryset-visibility-hook] and
    [`DjangoModelPermission`][glossary-djangomodelpermission] both resolve their actor
    through, so proving freshness there proves both layers. Driving those two layers over
    a socket would need the async live tier fakeshop does not have (see Risks) and would
    put sync ORM on the event loop inside a deliberately ORM-free test module; the proof is
    an out-of-band change to the user row that the next operation reads back.
27. `websocket_revalidation_window` > 0: a revoked session still executes inside the
    window and is refused after it — asserted at **both** checkpoints, since the window's
    meaning is "the maximum age of a successful validation that may authorize a new
    operation **or** an information-bearing outbound frame". Plus the property the window
    exists to buy: an **idle** authenticated socket performs zero session reads however long
    it sits.
28. An injected `websocket_consumer_class` is still wrapped by **all three** router-applied
    wrappers, in order: `DjangoWebSocketHostValidator`, `AllowedHostsOriginValidator`, and
    `AuthMiddlewareStack`.
29. Injecting a class **and** passing a **positive** window is a construction error; an
    explicit `0.0` alongside an injected class is accepted, since it configures nothing
    either way.
30. A revalidation store failure revokes and closes the connection (fail-closed) and never
    falls back to the cached actor, at either checkpoint. The rows fail the session store and the
    auth backend at the admission checkpoint; the outbound checkpoint asks the same
    `consumers.py::_actor_is_current`.
31. The window's construction-time domain: `bool`, a non-numeric value, a negative number,
    `nan` / `inf`, and an integer with no `float` image are each a
    [`ConfigurationError`][glossary-configurationerror] — with the conversion's
    `OverflowError` chained as `__cause__` and the message rendering rather than raising on
    the value it is rejecting; accepted numbers arrive at the consumer coerced to `float`.
32. The injected-factory contract, at construction: a factory that cannot accept `schema=`
    (with the binding `TypeError` as `__cause__`), an `as_asgi()` application passed where the
    factory goes (whose `__wrapped__` signature accepts `schema=`), one returning a non-callable (`None`, a
    scalar, a mapping, an integer too long for CPython to print, a lazy proxy that stays unevaluated), and an `async def`
    factory (whose refused coroutine is closed, so no "never awaited" warning escapes into the
    consumer's process) are each a [`ConfigurationError`][glossary-configurationerror], and so
    is a factory returning a consumer class or a consumer instance, and a subscripted consumer
    class passed as the option; a sync factory returning an async ASGI callable, or what
    `as_asgi()` returned, is mounted **by identity** inside all three wrappers; a
    `TypeError` raised from a correct factory's own body is not normalized; a factory whose
    signature cannot be introspected, or whose annotation names an import only a type checker
    makes, is judged by the call; and a decorated factory is judged by its own signature, not
    the one it wraps.
33. The revalidation resolves its session store **without** the opt-in `auth` package: under
    strict eviction of the whole `django_strawberry_framework.auth` prefix, a real
    authenticated operation over the package's own mount still returns the actor, with
    `utils.sessions` in `sys.modules` and nothing under the `auth` prefix in it. Strict
    eviction is what makes the row a proof rather than a coincidence — a worker that already
    ran the auth suite has those modules cached, so a bare absence assertion would pass
    whatever production imports.

**Active-operation revocation**
([Decision 16](#decision-16--revocation-is-connection-scoped-and-gated-at-the-websocket-adapters-outbound-frame-seam);
package, communicator-driven, **once per protocol**):

34. The active-operation gate, in full: a controlled **multi-yield**
    async subscription; receive result 1; revoke through the existing **real second HTTP
    request** while the operation is still open; release result 2's event; prove result 2 is
    **never delivered**, that the operation has ended and its subscription generator has been
    finalized, and that the connection is closed with `4403` / `"Forbidden"` and no operation
    `error` frame; plus a
    **valid-session control** on the same fixture that receives both results. Both `next`
    (`graphql-transport-ws`) and `data` (legacy `graphql-ws`) are owed; neither protocol's row
    substitutes for the other's, because the two payload sends reach the adapter by different
    call chains.
35. Frame-type discrimination, positively and negatively: an operation-scoped `error` frame is
    gated (a revoked connection does not deliver it), while `complete`, `connection_ack`,
    `ping` / `pong` and `ka` never reach the outbound checkpoint — the fixture is a **valid**
    connection with a session-read counter, proving the ungated types cost zero reads. Its
    counterpart is the *revoked* fixture, which proves the other half of the same arm: once
    revocation is decided **none** of those delegated types reaches the wire either —
    `complete` included, and specifically the `complete` upstream emits when the revoked
    operation's result loop ends normally — and the suppression still costs **zero** session
    reads. A control-frame send racing a concurrent revocation is serialized with it under the
    actor lease, so it never commits after the decision.
36. The seam is structural, not incidental: the generated consumer's
    `websocket_adapter_class` **is** the package's derived adapter, that adapter's base **is**
    the one read off `base_consumer_cls.websocket_adapter_class`, and an injected consumer
    class keeps its own adapter untouched.
37. Serialization: two concurrent operations on one socket cannot interleave a passed
    validation with a sibling's revocation — the losing task's payload is never emitted. And
    the lease's blast radius is bounded: a second connection is unaffected while the first is
    inside the critical section (two distinct scopes, asserted to hold two distinct leases by
    identity). The **same-connection `logout`** is the case a second HTTP request cannot
    reach, and it needs both directions of the exclusion, each driven deterministically with
    no wall-clock waits:
    - the subscription composition on **both** protocols — authenticate, admit a multi-yield
      subscription, receive result 1, run the package's own `logout` on this socket, release
      result 2, and prove the socket closes `4403` with result 2 suppressed and the generator
      finalized, at **no additional session read**: the refusal is the connection's
      authenticated provenance, which is what an implementation reading the live (now
      anonymous) scope actor would get wrong by taking the read-free carve-out and sending;
    - the frame-driven twin, on the protocol that can carry a mutation, proving the `logout`'s
      own `{ok: true}` reply is suppressed like any other post-revocation frame while the
      deleted session row proves the teardown completed durably;
    - the **anonymous control**, with the session-store resolver poisoned so zero reads is a
      positive proof: a socket that was never authenticated logs out, keeps the carve-out, and
      stays fully usable;
    - **logout cannot complete across an authorized send** — park the checkpoint's real send
      delegate (authorization granted, bytes uncommitted), start the `logout`, and prove it
      reaches the scope session lock and stops: session row intact, scope actor untouched, task
      not done. Releasing the park lets the pre-transition frame out, the `logout` linearizes
      behind it, and every later protected frame is refused;
    - **a transition in flight denies both checkpoints, inside a positive window** — park the
      `logout` inside `actor_transition` before Channels replaces the scope actor, with the
      three preconditions asserted (transition open, scope actor still authenticated, window
      timestamp still fresh), then drive a NEW operation into admission and a running
      subscription's next result into the outbound gate. Neither proceeds, asserted positively
      rather than as wire silence: the new operation's resolver never starts and the read count
      never moves — the shape a cache hit outside the lease would satisfy invisibly, since a
      cache hit performs no read to count.
38. The window at the frame checkpoint: with a positive window a revoked subscription keeps
    emitting until the window elapses and is then closed at the next frame, with exactly one
    session read per window rather than per frame.
39. **Termination, not cancellation**, and the residue it bounds — the row that fails if the
    mechanism regresses to a cancellation request. On a subscription whose **next value is
    already available** (an immediate-yield generator, so nothing on the suppressed-frame path
    suspends), a revocation must still stop it: the resolver is asked for **no** value after
    the suppressed one, the subscription's own `finally` runs *at the revocation* rather than
    at interpreter finalization, the operation's result loop ends **normally** — reaching
    upstream's own end-of-operation `complete`, which the adapter then drops rather than
    committing after the `4403`, and which no worker-task error accompanies — and the
    connection's disconnect completes rather than hanging. Both protocols. The `complete` a
    valid session receives is asserted on both protocols by
    `tests/test_routers.py::_ws_operation`, over single-result operations rather than this
    fixture.
40. The substitution is structural and narrow: the set of `self.schema.<name>` reads in the
    **installed** upstream handler modules is derived from their source and must be contained in
    the names the wrapper defines; every name the wrapper defines really intercepts; every other
    public schema name is an `AttributeError` on the wrapper rather than a delegation; and
    upstream performs no `isinstance` / `type` test on the schema it was handed.
41. The close is a state machine, not a boolean, proven on the failure arms a boolean hid: an
    adapter `close` that raises **once** leaves the connection revoked with the socket still up
    and information-bearing frames still refused, and the **next** checkpoint retries the close
    and completes it; a `close` that raises on **every** permitted attempt spends
    `_MAX_REVOCATION_CLOSE_ATTEMPTS`, attempts no third close however many frames the client
    pipelines, and still refuses every information-bearing frame — with one log record per
    failed attempt naming the attempt and the bound. The success control asserts the converse:
    exactly **one** `4403` reaches the wire no matter how many checkpoints observe the
    revocation.
42. The close attempt is the connection's and survives its starter: park the adapter's `close`,
    then cancel the operation that first observed the revocation (`complete` / `stop`) and
    prove the attempt is neither cancelled nor abandoned — it is still awaited and recorded,
    settled by the consumer's own `disconnect` if nothing else awaits it. And the cancelled-
    attempt ruling, asserted positively: an attempt cancelled mid-flight is terminal, recording
    `ABANDONED` itself rather than resting in `CLOSING`; no second close is attempted and no
    second `4403` reaches the wire; settlement is reached through `finally`, so a teardown that
    raises **and** a cancellation delivered inside that teardown both still settle the close;
    and a cancelled settlement cancels the attempt, awaits it, and re-raises.

**Multipart control fields**
([Decision 17](#decision-17--multipart-control-fields-stay-django-parsed-behind-a-strict-loss-detection-guard);
live, real multipart requests, **both** package views):

43. The full matrix, as real `multipart/form-data` requests rather than a direct
    `parse_json(str)` call — which cannot prove a wire boundary at all: malformed UTF-8 with
    no charset → `400`; explicit `charset=iso-8859-1` → `400`; a JSON `\uXXXX` escape →
    success; genuine multibyte UTF-8 (the ordinary `JSON.stringify` shape) → success; a
    literal `U+FFFD` in an otherwise-clean document → `400`, the contract's one deliberate
    narrowing. The `map` field carries its own row, so the guard is proven not to inspect
    `operations` alone. **Each of the three requirements fails on its own row**, so removing
    any one of them costs the suite a distinct failure: alongside the usable non-UTF-8
    declarations (`iso-8859-1`, `utf-16`, and the near-miss `utf-8-sig`), a declared
    `charset` naming a codec Django **cannot load** → `400` even though the encoding Django
    would decode with is UTF-8; a `DEFAULT_CHARSET` reconfigured away from UTF-8 with no
    declaration → `400`; the same reconfiguration **with** a declared `charset=utf-8` →
    success, because Django genuinely decodes that form as UTF-8; and a consumer-middleware
    `request.encoding` assignment that a declared `charset=utf-8` must not mask → `400`.
    Each refusal is paired with the otherwise-identical request that executes normally, so no
    row can pass on a boundary that refuses everything. Both package views, since the guard's
    sync and async delegates are different code paths, except the `DEFAULT_CHARSET` pair and the
    `\uXXXX`-escape success, which run on the sync view. A `map` that puts a file in place of
    a whole operation of a batch → `400` on both views, also when its other targets are good,
    beside the batch whose `map` fills a variable of each operation and executes.
44. The upload path still works: an accepted multipart request with a real file reaches the
    [`Upload` scalar][glossary-upload-scalar] mutation unchanged, so the guard is shown to
    have added a boundary without taking Django's streaming upload handling away.

**Cap ordering against CSRF**
([Decision 18](#decision-18--the-body-gate-runs-before-djangos-multipart-parser);
live):

45. `Client(enforce_csrf_checks=True)`, a valid CSRF cookie **and** header, an
    over-package-limit multipart body, and an upload-handler or parser sentinel that must not
    fire: `413` with the sentinel silent. Status `413` alone is explicitly **not** evidence of
    ordering, which is why the sentinel is the assertion and the status is the control.
46. The exemption is not a bypass: with the global `CsrfViewMiddleware` installed, an
    under-limit POST with a missing token → rejected, a wrong token → rejected, a correct
    token → succeeds (the row 4 matrix, re-earned behind the body boundary); and
    **with the global middleware removed entirely**, the same three outcomes still hold —
    which is the invariant the re-entry buys and the single most important row of this block.
    Both package views, since the async one makes the check in its own worker hop. On the
    async view a `CSRF_FAILURE_VIEW` and an upload handler that read the database answer as on
    any other view, with and without the boundary middleware and the CSRF entry, and a token
    kept in the session (`CSRF_USE_SESSIONS`) is checked with and without
    `AuthenticationMiddleware`. On both views the cookie the response sets carries the secret
    of the token `get_token` gave the operation.

**The WebSocket Host boundary**
([Decision 19](#decision-19--a-django-backed-websocket-host-boundary-beside-channels-origin-check);
package, communicator-driven):

47. An **allowed `Origin`** with a **hostile
    `Host`** is denied. Plus the converse control (allowed `Host`, hostile `Origin` → denied
    by Channels' validator) and the both-allowed control, so neither check is shown to be
    doing the other's work. The Host denial writes exactly one `ERROR` record carrying the
    `DisallowedHost` on `django.security.DisallowedHost`, and both controls write none there.
48. Django owns the matching, proven by delegation rather than by re-assertion: under
    `override_settings(ALLOWED_HOSTS=[...])` a wildcard entry, a leading-dot subdomain entry,
    a `Host` carrying an explicit port, an IPv6 literal, and a trailing-dot form each behave
    exactly as `HttpRequest.get_host()` behaves for the same value on HTTP.
49. Ambiguity fails closed: duplicate `Host` headers are comma-joined the way Django's ASGI
    request adapter joins them, so the resulting value fails validation instead of one of the
    two being silently chosen. Header-name casing does not change the outcome.
50. `X-Forwarded-Host` is honoured **only** under `USE_X_FORWARDED_HOST`, identically to HTTP;
    with no host header at all, `scope["server"]` supplies `SERVER_NAME` / `SERVER_PORT`. A
    handshake carrying **no** host header, **no** `X-Forwarded-Host` and **no**
    `scope["server"]` — which is what `channels.testing.WebsocketCommunicator` synthesizes by
    default and what a non-conformant ASGI server can produce — falls back to Django's
    `"unknown"` / `"0"` literals and is **denied**, because `"unknown:0"` is a host no
    `ALLOWED_HOSTS` in this project allows. That fallback arm gets its **own** row: every other
    WebSocket row supplies an allowed `Host` and so executes the arm without consulting it,
    which is statement coverage without behavioral coverage. The row asserts the denial against
    Django's own projection of the same scope rather than a typed-out expectation, with an
    allowed-`Host` control so it cannot pass on a router that denies everything.
51. Only `DisallowedHost` becomes a denial: an unexpected exception raised inside the
    projection propagates rather than being reported as a rejected host, and the row asserts
    the exception type rather than a denial. A handshake whose client-controlled fields
    Django's adapter parses eagerly (a crafted `Content-Type`, a non-UTF-8 query string) still
    gets its Host verdict, because those fields never reach the adapter.

**The async view's request actor** (live, plus package-tier for where the lookup runs):

52. Over an async mount, a plain sync resolver that reads `request.user` on the event loop
    answers per actor: anonymous reads as anonymous, a non-staff and a staff session each read
    their own user, and none raises `SynchronousOnlyOperation` (`test_transport_api.py`). At
    the package tier (`tests/test_views.py`) the lazy actor is evaluated exactly once, in a
    worker thread rather than on the event loop, and `request.auser` is never awaited; a
    request with no `user` still has its CSRF check made in a worker thread.

**The GET query string** (live, `test_transport_encoding_api.py`, [Decision 9](#decision-9--the-strict-utf-8-wire-contract-is-enforced-by-the-package-view-its-own-body-source-one-strict-decode)):

53. A WSGI `GET` reaches the schema with Django's decode of its `variables`, on both package
    views: undeclared UTF-8 percent-escapes execute as UTF-8, a declared
    `charset=iso-8859-1` executes them decoded as Latin-1, and an undecodable escape executes
    as `U+FFFD`, each with `200`, so the GET exclusion of the declaration refusal is pinned.

**Gates.** Full suite green under `fail_under = 100`; `ruff format` / `ruff check` clean;
`scripts/check_trailing_commas.py --check` clean on the touched paths; `manage.py check`
and `makemigrations --check` clean; pre-commit run before any commit.

## Doc updates

Every generated doc is regenerated from its source, never hand-edited.

- **[`docs/README.md`][docs-readme]** "Transport" — the setup recipe
  (the required `urlpatterns` entry with the view chosen by resolver shape, and the `asgi.py`
  router with its `websocket_url_pattern`) and the deployment guidance: CSRF on the Django view; the
  boundary middleware for a project whose CSRF class is a `CsrfViewMiddleware` subclass
  (where it goes, and that a chain listing it after a CSRF entry is refused at startup); the
  two-layer body cap with the nginx `client_max_body_size` directive and the multipart
  carve-out; the one UTF-8 wire; cache / `Vary` and security headers; the WebSocket `Host`
  **and** `Origin` checks following the project's `ALLOWED_HOSTS` / `USE_X_FORWARDED_HOST`;
  freshness and revocation (the two checkpoints, the `4403` close, the window, and the
  idle-socket residue as a resource concern rather than an authorization hole); and
  connection lifetime as deployment-owned, with upstream's consumer knobs reached through
  `websocket_consumer_class=`.
- **[`docs/GLOSSARY.md`][glossary]** via the glossary DB + `scripts/build_glossary_md.py` —
  the [`DjangoGraphQLProtocolRouter`][glossary-djangographqlprotocolrouter] entry's
  composition and constructor, the [Channels request adapter][glossary-channels-request-adapter]
  entry's WebSocket scope, the [auth-mutation][glossary-auth-mutations] transport matrix,
  and the new terms this card authors:
  [`DjangoGraphQLView`][glossary-djangographqlview],
  [Request-body cap][glossary-request-body-cap],
  [UTF-8 wire contract][glossary-utf-8-wire-contract],
  [WebSocket consumer-injection seam][glossary-websocket-consumer-injection-seam],
  [WebSocket revalidation window][glossary-websocket-revalidation-window],
  [Connection-scoped revocation][glossary-connection-scoped-revocation],
  [WebSocket Host boundary][glossary-websocket-host-boundary], and
  [`GraphQLRequestBodyBoundaryMiddleware`][glossary-graphqlrequestbodyboundarymiddleware].
- **[`docs/TREE.md`][tree]** via `scripts/build_tree_md.py` — the `views.py`,
  `_request_body.py`, `consumers.py`, `utils/sessions.py` and `middleware/request_body.py`
  rows, plus the test modules. The render reads each module docstring's first line, and a
  missing docstring fails the regenerate rather than silently dropping a row.
- **[`README.md`][readme]** and **[`TODAY.md`][today]** — the transport wording.
- **`examples/fakeshop/test_query/README.md`** — the `test_transport_api.py` index entry and
  the raw-envelope exemption its rows need.
- **`KANBAN.md` / `KANBAN.html`** via the kanban DB + the two render scripts.
- **Untouched:** `CHANGELOG.md` (this card holds no grant to edit it), `GOAL.md` (no north-star change — the transport
  correction serves the existing migration axis), and `uv.lock` (no dependency change).

## Risks and open questions

- **No package-provided `include()`.** A `path("graphql/", include("django_strawberry_framework.urls"))`
  would shorten the migration but would have to source the schema from a settings key — a new
  global and a second way to wire a schema. The explicit
  `DjangoGraphQLView.as_view(schema=schema)` line stays the documented primary; the schema is a
  Python object the consumer passes, matching every other package surface.
- **Async view adoption.** Both views ship because the choice follows the consumer's
  resolvers, not the transport: each fails the other's resolver shape (the sync view an
  `async def` resolver, the async view a plain `def` resolver that reads the database). Both
  [`docs/README.md`][docs-readme] and the router's `ConfigurationError` name the two views by
  resolver shape; the package's own samples mount the sync view because its live
  tier is WSGI and its mutation pipeline is sync-first.
- **The revalidation's per-authorized-event cost is per process.** At the default window an
  authenticated subscription pays one session read **per emitted result**, and the ceiling is
  the single `thread_sensitive` executor thread every connection's actor read shares, not the
  connection-local lease; a faster session store does not lift it
  ([Decision 16](#decision-16--revocation-is-connection-scoped-and-gated-at-the-websocket-adapters-outbound-frame-seam)).
  The default stays `0.0` because a default that serves a revoked session is the hazard being closed. The
  window removes reads, and a kept database connection makes each one cheaper. **Open for
  the maintainer:** ending the one-thread ceiling itself means taking the actor read off the
  thread-sensitive executor, which trades a shared thread for concurrent database connections
  and changes the concurrency model of an authorization boundary — a design change for a card
  that can carry the connection-pool and transaction-context analysis, not a tuning knob.
- **The multipart contract's one deliberate false positive.** A control document containing a
  literal `U+FFFD` is refused, because Django's replacement-decoding makes it
  indistinguishable from a decode failure
  ([Decision 17](#decision-17--multipart-control-fields-stay-django-parsed-behind-a-strict-loss-detection-guard)).
  The `\uXXXX` escape is the documented workaround; the root fix is an upstream Django public
  hook for strict non-file field decoding, never a package parser fork.
- **`websocket_url_pattern` and the URLconf entry are two independent declarations** a
  consumer keeps in sync by hand: Django owns HTTP matching, Channels owns WebSocket matching,
  and a shared-pattern convenience would reintroduce the conflation the protocol split
  removes.
- **Fakeshop has no `asgi.py`, so the router half stays package-tier-only.** The HTTP half is
  fully live-tested; the WebSocket revalidation matrix keeps the documented
  genuinely-unreachable-live exemption ([`spec-041`][spec-041] Decision 8) until a
  fakeshop-activation card exists.
- **A consumer who adopts the view without the router gets no WebSocket at all.** That is
  intended: the HTTP half is `channels`-free, and a WSGI project takes the body cap and the
  UTF-8 contract without installing the soft dependency.

## Out of scope (explicitly tracked elsewhere)

- **The request resource policy.** Query depth / complexity / cost budgets, variable
  cardinality, collection bounds, per-file and aggregate upload limits, and bounded Relay
  many-side defaults: [`DONE-047-0.0.14`][kanban], which resolves its policy on
  `DjangoSchema`, not on the view.
- **`DjangoFileType.path` in the safe generated output.**
  [`DONE-048-0.0.14`][kanban]; the [`DjangoFileType`][glossary-djangofiletype] /
  [`DjangoImageType`][glossary-djangoimagetype] output shape is untouched here.
- **Debug and unexpected-error disclosure failing closed under `DEBUG=False`.**
  [`DONE-048-0.0.14`][kanban]. The
  [developer-only debug posture][glossary-developer-only-debug-posture] and the
  [debug-toolbar middleware][glossary-debug-toolbar-middleware] gating are not
  changed by this card.
- **Dependency resolution floors and CI authority / supply-chain pins.**
  [`DONE-049-0.0.14`][kanban].
- **The full deployment contract** — the production-security profile, the mechanical
  `check --deploy`-style checklist, the GlobalID-is-not-a-capability statement, upload-safety
  guidance beyond body size, and the "fakeshop must never be deployed" notice: the later
  cards' doc slices. This card ships the setup recipe plus transport deployment guidance.
- **Secure-default changes to `graphql_ide` / `allow_queries_via_get` / introspection.**
  Not carded: the package keeps Strawberry's defaults, and
  [`docs/README.md`][docs-readme]'s production GraphQL mount shows the closed configuration.
  This card proves the two view knobs work on the package view.
- **A fakeshop ASGI surface and live Channels acceptance tier.** A fakeshop-activation card,
  if the maintainer wants one.
- **The version surfaces and the `CHANGELOG.md` entry.** The joint cut owns the first, and no
  slice here edits the second
  ([Decision 15](#decision-15--the-version-bump-is-deferred-to-the-joint-cut)).

## Definition of done

- [ ] `routers.py`'s HTTP branch is the supplied Django ASGI application directly;
      `GraphQLHTTPConsumer` is neither imported nor referenced anywhere in the module.
- [ ] `django_application` is required; omission is a `TypeError` and explicit `None` /
      a non-callable is a [`ConfigurationError`][glossary-configurationerror] naming the
      requirement and its two-place setup. No compatibility flag exists.
- [ ] `websocket_url_pattern` is keyword-only, WebSocket-only, validated at construction, and
      exact-matches by default; `/graphql-admin` and `/graphqlanything` match on neither
      protocol, and no `url_pattern` alias exists.
- [ ] `django_strawberry_framework/views.py` ships `DjangoGraphQLView` /
      `AsyncDjangoGraphQLView`; the documented `urlpatterns` entry mounts one of them by the
      consumer's resolver shape.
- [ ] `AsyncDjangoGraphQLView` evaluates the lazy `request.user` in one sync boundary
      before execution, so a plain sync resolver or an `async def get_queryset` reading the
      actor on the event loop never raises `SynchronousOnlyOperation`, and `request.auser`'s
      cache stays unprimed. The view's own CSRF check runs in that boundary, with or without a
      `user`, so the project code Django calls from it may read the database.
- [ ] A cumulative request-body cap is enforced pre-parse and pre-execution on the
      GraphQL HTTP path, counting received bytes rather than trusting `Content-Length`,
      with an early `413` proving neither JSON parsing nor schema execution ran; the
      reverse-proxy / ASGI-server cap is documented as a co-requirement.
- [ ] The cap **measures** the body instead of materializing it: never `len(request.body)`,
      never more than `limit + 1` bytes allocated or read for an over-limit request, an
      allowed body handed back as a rewound stream so Django's own
      `DATA_UPLOAD_MAX_MEMORY_SIZE` still applies, and every `_stream` / `_body` /
      `_read_started` reference confined to `_request_body.py` and pinned on both the
      py3.10 / Django 5.2.x floor and the current stack.
- [ ] The measurement's size probe answers a count or sends the request to the bounded read,
      a probed count of zero or less counted as a measurement *failure*.
- [ ] The declared multipart ceiling runs **before** `request.POST`, `request.FILES`,
      `MultiPartParser` and every upload handler, proven under
      `Client(enforce_csrf_checks=True)` with a parser / upload-handler sentinel that must not
      fire — and the ordering is shown to be an ordering mechanism and not a bypass, including
      with the global `CsrfViewMiddleware` removed. Proven in **both** arrangements: with
      `GraphQLRequestBodyBoundaryMiddleware` in the chain, and with the chain supplying nothing
      so the view-local re-entry is what holds. Three shapes can lose the order
      and still get the `413` ([Consumer-visible behavior](#consumer-visible-behavior)).
- [ ] `GraphQLRequestBodyBoundaryMiddleware` runs a package view's boundary only for a callback
      carrying the package marker over a `view_class` that is a class and a `view_initkwargs`
      mapping; a callback it declines keeps the view-local arrangement with the cap still
      enforced; and a chain that lists it after a CSRF entry is refused at startup.
- [ ] `MAX_REQUEST_BODY_BYTES` exists in `conf.py` with a per-mount view-kwarg override
      and the documented precedence; it is the only settings key this card adds.
- [ ] An `application/json` request body is UTF-8-only: UTF-16 / UTF-32 (BOM and BOM-less)
      and a UTF-8 BOM all return `400`; a declared `charset` this endpoint will not honour
      returns `400`; ordinary UTF-8 is unchanged; sync and async behave identically.
- [ ] A multipart `operations` / `map` control document must be decoded by Django in UTF-8,
      must not have declared any other encoding — including a codec name Django cannot load —
      and must survive that decoding without a `U+FFFD` replacement marker, enforced
      before either value is parsed as JSON, with genuine multibyte UTF-8 and ordinary
      `JSON.stringify` output still accepted — and with Django's `MultiPartParser`,
      `request.POST` / `request.FILES` and the upload handlers still the sole owners of
      multipart parsing (no copy, no subclass, no monkeypatch, no second parser).
- [ ] The wire contract is enforced by the package view itself — its own body source
      (`_RawBodyRequestAdapter`, installed as `request_adapter_class`) feeding one strict
      decode — and no part of it is gated by `APPLY_UPSTREAM_PATCHES`.
- [ ] An integer literal past the interpreter's digit limit, in any JSON document a package
      view parses or any text message the package consumer decodes, gets upstream's own
      refusal (`400` and its literal, `4400` non-JSON close, or the legacy drop). An exception
      of exactly `ValueError` from the decode chain is that refusal. A subclass passes
      through as raised.
- [ ] A WebSocket consumer-class/factory injection seam exists; an injected factory's calling
      convention and returned application are validated at construction; the injected class
      still sits inside all three router-applied wrappers —
      `DjangoWebSocketHostValidator(AllowedHostsOriginValidator(AuthMiddlewareStack(...)))`;
      the package default revalidates the session actor at **both** checkpoints — resolving its
      session store outside the opt-in `auth` package — so a revoked actor can neither admit
      another operation nor emit another `next` / `data` / operation `error` frame, and the
      connection is closed (`4403` / `"Forbidden"`, no preceding operation error) at whichever
      checkpoint notices first, **without a reconnect**;
      `websocket_revalidation_window` makes any accepted delay explicit, means the same thing
      at both checkpoints, and rejects every unusable value as a
      [`ConfigurationError`][glossary-configurationerror].
- [ ] A multi-yield subscription revoked mid-flight delivers **no** further result, on both
      protocols, with a valid-session control that receives both results; no per-operation
      revoked-session error message exists.
- [ ] A revoked operation is stopped by **termination**, not cancellation: the package owns the
      generator upstream's `schema.subscribe` / `schema.stream` returns
      (`consumers.py::_StopAwareSchema` / `consumers.py::_stop_aware_results`, installed on
      both protocol handlers by `consumers.py::_install_stop_aware_schema`), consults the
      revocation state before each pull, ends the result loop normally, and closes the inner
      source in its own `finally` — proven on a subscription whose next value is already
      available, where a cancellation request could never be delivered, and with the resolver
      asked for no value after the suppressed one. The consumer's own `schema` is not
      wrapped, and the wrapper covers every schema read the installed handler modules make
      while refusing every other name.
- [ ] The revocation close is a **state machine**, not a boolean
      (`consumers.py::_ConnectionRevocation`): "decided", "in flight" and "completed" stay
      separable; the decision is published synchronously so every checkpoint denies read-free;
      the attempt is a connection-owned task awaited through `asyncio.shield` and settled by
      the consumer's `disconnect` through `finally`, so a raising or cancelled upstream teardown
      cannot skip settlement; the outcome is recorded by the attempt after its own await
      returns; a raised attempt is retried within
      `consumers.py::_MAX_REVOCATION_CLOSE_ATTEMPTS` and then abandoned; a cancelled attempt is
      never retried and is terminal, ending `ABANDONED` rather than resting in
      `CLOSING`; a cancelled settlement cancels the attempt, awaits it and re-raises so the
      caller's cancellation is honoured; exactly one `4403` ever reaches the wire; and
      information-bearing frames stay refused in every state, so the refusal never depends on
      the close having been committed.
- [ ] Once revocation is **decided** the adapter's `send_json` puts no further frame on the
      socket, including the connection-control frames it otherwise delegates — proven on the
      end-of-operation `complete` upstream emits when a revoked operation's result loop ends,
      which must not be committed after the `4403` and must not surface as a worker-task error —
      with the cut-off keyed on the decision rather than on the committed close, and the
      delegated read and write held under the connection's actor lease with no session read.
- [ ] A WebSocket handshake carrying an **allowed `Origin`** and a **hostile `Host`** is
      denied, before authentication and before the consumer is constructed, by a private
      package validator that delegates `ALLOWED_HOSTS` matching to Django's public
      `HttpRequest.get_host()`; Channels' validator is untouched, no second host matcher or
      settings key exists, and only `DisallowedHost` becomes a denial.
- [ ] `routers.py::_STRAWBERRY_CHANNELS_BROKEN_HINT` interpolates the package's own
      `STRAWBERRY_FLOOR` / `CHANNELS_FLOOR`, and its pinning test names the same Strawberry
      floor as the hard dependency.
- [ ] The router composition and HTTP-branch tests named in
      [Decision 13](#decision-13--test-strategy-which-existing-tests-change-and-why) pass.
- [ ] Setup recipe (the `asgi.py` router composition **plus** the `urlpatterns` entry) and
      transport deployment guidance in [`docs/README.md`][docs-readme].
- [ ] [`docs/GLOSSARY.md`][glossary] updated via the glossary DB + re-render (never
      hand-edited); [`docs/TREE.md`][tree] regenerated; [`README.md`][readme] /
      [`TODAY.md`][today] transport wording correct.
- [ ] Full suite green at 100% coverage; `ruff` + trailing-comma clean; `manage.py check`
      and `makemigrations --check` clean.
- [ ] Card flipped Done and `KANBAN.md` / `KANBAN.html` regenerated from the DB.
- [ ] No version-literal movement, which belongs to the joint `0.0.14` cut, and no
      `CHANGELOG.md` edit.

<!-- LINK DEFINITIONS -->

<!-- Root -->
[agents]: ../../AGENTS.md
[goal]: ../../GOAL.md
[kanban]: ../../KANBAN.md
[readme]: ../../README.md
[today]: ../../TODAY.md

<!-- docs/ -->
[docs-readme]: ../README.md
[glossary]: ../GLOSSARY.md
[glossary-auth-mutations]: ../GLOSSARY.md#auth-mutations
[glossary-channels-request-adapter]: ../GLOSSARY.md#channels-request-adapter
[glossary-configurationerror]: ../GLOSSARY.md#configurationerror
[glossary-connection-scoped-revocation]: ../GLOSSARY.md#connection-scoped-revocation
[glossary-cookbook-parity]: ../GLOSSARY.md#cookbook-parity
[glossary-debug-toolbar-middleware]: ../GLOSSARY.md#debug-toolbar-middleware
[glossary-developer-only-debug-posture]: ../GLOSSARY.md#developer-only-debug-posture
[glossary-django-appconfig]: ../GLOSSARY.md#django-appconfig
[glossary-djangodebugextension]: ../GLOSSARY.md#djangodebugextension
[glossary-djangofiletype]: ../GLOSSARY.md#djangofiletype
[glossary-djangographqlprotocolrouter]: ../GLOSSARY.md#djangographqlprotocolrouter
[glossary-djangographqlview]: ../GLOSSARY.md#djangographqlview
[glossary-djangoimagetype]: ../GLOSSARY.md#djangoimagetype
[glossary-djangomodelpermission]: ../GLOSSARY.md#djangomodelpermission
[glossary-djangomutation]: ../GLOSSARY.md#djangomutation
[glossary-djangonodesfield]: ../GLOSSARY.md#djangonodesfield
[glossary-djangooptimizerextension]: ../GLOSSARY.md#djangooptimizerextension
[glossary-djangotype]: ../GLOSSARY.md#djangotype
[glossary-eviction-simulated-absence]: ../GLOSSARY.md#eviction-simulated-absence
[glossary-fielderror-envelope]: ../GLOSSARY.md#fielderror-envelope
[glossary-filterset]: ../GLOSSARY.md#filterset
[glossary-get_queryset-visibility-hook]: ../GLOSSARY.md#get_queryset-visibility-hook
[glossary-graphqlrequestbodyboundarymiddleware]: ../GLOSSARY.md#graphqlrequestbodyboundarymiddleware
[glossary-graphqltestcase]: ../GLOSSARY.md#graphqltestcase
[glossary-hard-dependency]: ../GLOSSARY.md#hard-dependency
[glossary-joint-version-cut]: ../GLOSSARY.md#joint-version-cut
[glossary-live-first-coverage-mandate]: ../GLOSSARY.md#live-first-coverage-mandate
[glossary-multi-database-cooperation]: ../GLOSSARY.md#multi-database-cooperation
[glossary-orderset]: ../GLOSSARY.md#orderset
[glossary-pep-562-lazy-export]: ../GLOSSARY.md#pep-562-lazy-export
[glossary-probe-urlconf]: ../GLOSSARY.md#probe-urlconf
[glossary-request-body-cap]: ../GLOSSARY.md#request-body-cap
[glossary-request_from_info]: ../GLOSSARY.md#request_from_info
[glossary-require_optional_module]: ../GLOSSARY.md#require_optional_module
[glossary-schema-reload-discipline]: ../GLOSSARY.md#schema-reload-discipline
[glossary-seed_data]: ../GLOSSARY.md#seed_data
[glossary-single-upstream-parity]: ../GLOSSARY.md#single-upstream-parity
[glossary-soft-dependency]: ../GLOSSARY.md#soft-dependency
[glossary-strawberry_config]: ../GLOSSARY.md#strawberry_config
[glossary-testclient]: ../GLOSSARY.md#testclient
[glossary-upload-scalar]: ../GLOSSARY.md#upload-scalar
[glossary-utf-8-wire-contract]: ../GLOSSARY.md#utf-8-wire-contract
[glossary-websocket-consumer-injection-seam]: ../GLOSSARY.md#websocket-consumer-injection-seam
[glossary-websocket-host-boundary]: ../GLOSSARY.md#websocket-host-boundary
[glossary-websocket-revalidation-window]: ../GLOSSARY.md#websocket-revalidation-window
[tree]: ../TREE.md

<!-- docs/SPECS/ -->
[next]: NEXT.md
[rationale]: appx/spec-046-transport_security-0_0_14-rationale.md
[rationale-d1]: appx/spec-046-transport_security-0_0_14-rationale.md#decision-1--spec-filename-and-canonical-naming
[rationale-d10]: appx/spec-046-transport_security-0_0_14-rationale.md#decision-10--a-utf-8-bom-is-rejected
[rationale-d11]: appx/spec-046-transport_security-0_0_14-rationale.md#decision-11--a-websocket-consumer-classfactory-injection-seam-with-a-revalidating-package-default
[rationale-d12]: appx/spec-046-transport_security-0_0_14-rationale.md#decision-12--maximum-connection-lifetime-is-documented-and-seamed-not-silently-enforced
[rationale-d13]: appx/spec-046-transport_security-0_0_14-rationale.md#decision-13--test-strategy-which-existing-tests-change-and-why
[rationale-d14]: appx/spec-046-transport_security-0_0_14-rationale.md#decision-14--this-card-amends-spec-041-and-supersedes-three-of-its-decisions
[rationale-d15]: appx/spec-046-transport_security-0_0_14-rationale.md#decision-15--the-version-bump-is-deferred-to-the-joint-cut
[rationale-d16]: appx/spec-046-transport_security-0_0_14-rationale.md#decision-16--revocation-is-connection-scoped-and-gated-at-the-websocket-adapters-outbound-frame-seam
[rationale-d17]: appx/spec-046-transport_security-0_0_14-rationale.md#decision-17--multipart-control-fields-stay-django-parsed-behind-a-strict-loss-detection-guard
[rationale-d18]: appx/spec-046-transport_security-0_0_14-rationale.md#decision-18--the-body-gate-runs-before-djangos-multipart-parser
[rationale-d19]: appx/spec-046-transport_security-0_0_14-rationale.md#decision-19--a-django-backed-websocket-host-boundary-beside-channels-origin-check
[rationale-d2]: appx/spec-046-transport_security-0_0_14-rationale.md#decision-2--http-dispatches-directly-to-a-required-consumer-supplied-django-asgi-application
[rationale-d3]: appx/spec-046-transport_security-0_0_14-rationale.md#decision-3--django_application-is-required-omission-fails-at-construction-with-no-compatibility-fallback
[rationale-d4]: appx/spec-046-transport_security-0_0_14-rationale.md#decision-4--url_pattern-becomes-websocket_url_pattern-with-exact-matching-as-the-secure-default
[rationale-d5]: appx/spec-046-transport_security-0_0_14-rationale.md#decision-5--compatibility-policy-an-intentional-alpha-breaking-change-to-a-security-boundary
[rationale-d6]: appx/spec-046-transport_security-0_0_14-rationale.md#decision-6--the-graphql-http-endpoint-is-a-package-owned-django-view-in-the-consumers-urlconf
[rationale-d7]: appx/spec-046-transport_security-0_0_14-rationale.md#decision-7--the-app-level-body-cap-lives-in-the-package-django-view-counted-not-declared
[rationale-d8]: appx/spec-046-transport_security-0_0_14-rationale.md#decision-8--the-deployment-layer-cap-is-a-co-requirement-not-an-alternative
[rationale-d9]: appx/spec-046-transport_security-0_0_14-rationale.md#decision-9--the-strict-utf-8-wire-contract-is-enforced-by-the-package-view-its-own-body-source-one-strict-decode
[spec-040]: spec-040-auth_mutations-0_0_13.md
[spec-041]: spec-041-channels_router-0_0_14.md
[spec-042]: spec-042-debug_toolbar-0_0_14.md
[spec-048]: spec-048-secure_output_defaults-0_0_14.md

<!-- docs/builder/ -->

<!-- django_strawberry_framework/ -->

<!-- tests/ -->

<!-- examples/ -->

<!-- scripts/ -->

<!-- .venv/ -->

<!-- External -->
