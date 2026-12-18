"""The marks and the method name the request-body boundary's ordering rests on.

``views.py`` owns the boundary itself - the cumulative body cap (spec-046
Decision 7) and the header-only wire-encoding refusals (Decision 9) - while
``middleware/request_body.py`` owns *where in the request lifecycle* it runs
(Decision 18). Those two modules have to agree about the boundary's completion
and prepared view per request, the identity of the mounted callback, and one
static fact concerning the view class itself. The per-request agreement runs in
both directions, so the marks, names, and their meanings live here rather than
in either of them: neither of the two imports the other, and this module imports
neither of them.

The protocol
------------

:data:`_BOUNDARY_MARKER` is stamped on the view callback by
``views.py::_boundary_view`` and read by the boundary
middleware. It says: *this callback claims to mount a package view whose body
boundary a chain entry can run* - a claim the middleware still checks against the
callback's ``view_class`` bookkeeping before it runs anything. An attribute rather
than a class check, so recognizing a package callback needs no import of the view
classes.

The middleware sets :data:`_BOUNDARY_ENFORCED` through :func:`stamp_boundary_enforced`
after checking the recognized mount. A later middleware entry and
:class:`_CsrfOrderingExemption` read it through :func:`boundary_enforced`.
A wrapper can dispatch another mount, so each view remembers its own check.

:data:`_BOUNDARY_MOUNT` identifies one callback returned by
``views.py::_boundary_view``. When the middleware prepares
that mount's view instance through Django's normal ``setup`` lifecycle, it puts
the token and instance on the request under :data:`_BOUNDARY_PREPARED_VIEW`.
The callback consumes only an instance carrying its own token. A callback for
another mount builds a fresh instance and checks its own limit.

:data:`_BOUNDARY_METHOD` names the method the middleware invokes on the prepared
instance. The marker and Django's callback metadata identify the view. Keeping
the method name here lets the middleware call it without importing the views.

The invariant :class:`_CsrfOrderingExemption` rests on is that the stamp has one
writer: it is written only by a chain participant that has already run the
boundary for that request, so an absent stamp means the view still owns the
ordering. That is why the exemption is keyed off the stamp rather than off the
middleware being installed - "installed" is a property of the chain, "ordered" is
a property of the request, and only the second one licenses handing the CSRF
check over to the chain.
"""

from __future__ import annotations

from contextvars import ContextVar
from typing import TYPE_CHECKING

from .utils._narrowing import is_exact_pair, read_attr

if TYPE_CHECKING:
    from django.http import HttpRequest


#: Stamped ``True`` on the callback ``_boundary_view`` returns. Necessary, not
#: sufficient: a callback that does not carry it is not one whose boundary the
#: middleware can run, whatever else it carries, and a callback that does still has
#: to yield a view ``middleware/request_body.py::_package_view_instance`` builds. The
#: value stays spelled at its one writer and its one reader, with no named pair as
#: the enforced stamp has: a drifted value is declined, which leaves the view-local
#: arrangement in force rather than skipping a boundary. A second reader, or a value
#: richer than ``True``, earns it a writer / reader pair here.
_BOUNDARY_MARKER = "graphql_request_body_boundary"

#: Records successful middleware enforcement for later middleware entries and
#: the CSRF exemption. Access through :func:`stamp_boundary_enforced` and
#: :func:`boundary_enforced`.
_BOUNDARY_ENFORCED = "graphql_request_body_boundary_enforced"

#: Stamped on one package callback with an opaque per-mount token, then copied by
#: ordinary Django decorators along with the callback's other attributes. A second
#: mark beside :data:`_BOUNDARY_MARKER` rather than the marker itself: the marker
#: decides recognition and the token only keys the prepared-view handoff, so a
#: callback carrying the marker alone is still recognized and merely dispatches a
#: fresh instance. Folding recognition onto the token would decline that callback
#: instead; reconsider once that shape is ruled outside the protocol. "No handoff"
#: (absent or ``None``) stays spelled at the minting site and the middleware's one
#: gate until a second reader exists.
_BOUNDARY_MOUNT = "graphql_request_body_boundary_mount"

#: Stamped on a request with ``(mount token, prepared view instance)`` after the
#: middleware has set that instance up and successfully run its boundary. The
#: matching package callback consumes it before dispatch.
_BOUNDARY_PREPARED_VIEW = "graphql_request_body_boundary_prepared_view"

#: The middleware invokes ``views.py::_RequestBodyBoundaryMixin._enforce_request_boundary``
#: by this name on the instance it prepares.
_BOUNDARY_METHOD = "_enforce_request_boundary"


def stamp_boundary_enforced(request: HttpRequest) -> None:
    """Record on the request that a chain participant has run its boundary.

    The write half of the enforced stamp; :func:`boundary_enforced` is the read
    half. Called by the boundary middleware only after the boundary passed, which
    is the one-writer invariant :class:`_CsrfOrderingExemption` rests on.
    """
    setattr(request, _BOUNDARY_ENFORCED, True)


def boundary_enforced(request: HttpRequest) -> bool:
    """Whether a chain participant has already run the boundary for this request.

    A successful check suppresses duplicate middleware work and withdraws
    the CSRF exemption. The dispatched view tracks its own check separately.
    """
    return bool(read_attr(request, _BOUNDARY_ENFORCED, False))


def stamp_prepared_view(request: HttpRequest, mount: object, view: object) -> None:
    """Stamp ``(mount token, prepared view instance)`` on the request.

    The pack half of the prepared-view handoff. The caller holds the
    ``mount is not None`` gate and calls this only past it: a callback
    carrying no mount receives no prepared instance. The token itself is minted per mount by
    ``views.py::_boundary_view``, never here.
    :func:`consume_prepared_view` is the matching unpack half: exact
    2-tuple, own-token match, consumed exactly once.
    """
    setattr(request, _BOUNDARY_PREPARED_VIEW, (mount, view))


def consume_prepared_view(request: HttpRequest, mount: object) -> object | None:
    """Consume the prepared view stamped for this mount, if it carries it.

    The unpack half of the prepared-view handoff. The stamp is honored
    only when it is an exact 2-tuple whose first slot is this mount's
    own token, and it is deleted as it is read so no second callback
    can inherit it. Anything else - no stamp, a malformed stamp, a
    stamp for another mount - answers ``None``, and the caller
    dispatches a fresh instance. The fresh instance checks its own limit.
    """
    prepared = read_attr(request, _BOUNDARY_PREPARED_VIEW, None)
    if not is_exact_pair(prepared) or prepared[0] is not mount:
        return None
    delattr(request, _BOUNDARY_PREPARED_VIEW)
    return prepared[1]


#: The request the boundary middleware is currently handling, or ``None`` outside
#: any such request - the one fact :class:`_CsrfOrderingExemption` needs that the
#: view callback cannot carry, since a callback attribute is process-wide while
#: the chain a request travels through is not. A ``ContextVar`` rather than a
#: thread local so the async chain sees it too, and it is set and reset around the
#: downstream call so it can never leak into an unrelated request.
_boundary_middleware_request: ContextVar[HttpRequest | None] = ContextVar(
    "django_strawberry_framework_boundary_middleware_request",
    default=None,
)


class _CsrfOrderingExemption:
    """The package view callback's ``csrf_exempt`` value: true only when needed.

    ``CsrfViewMiddleware.process_view`` consults the mark as
    ``if getattr(callback, "csrf_exempt", False)``, so the value is read for its
    truthiness at request time - which is what lets one object answer the
    question the package actually has to answer: *has something else already run
    the body boundary for THIS request, ahead of the CSRF check?*

    Only an established yes withdraws the exemption, and establishing it takes
    both marks: the request is the one the boundary middleware is handling, and
    it carries the :data:`_BOUNDARY_ENFORCED` stamp that middleware writes after
    running the boundary. The deployment's own ``CsrfViewMiddleware`` (or
    subclass) then runs normally, after the boundary.

    Every other state answers yes to "does the view still have to supply the
    ordering itself?", which is the arrangement without the boundary
    middleware: the exemption is true, the chain's CSRF middleware skips the
    callback, and the view runs the boundary and re-enters CSRF from inside the
    view. A request that travelled no such chain lands there, and so does one
    whose callback the middleware did not recognize - which degrades the CSRF
    *class* to Django's stock implementation rather than degrading the
    *ordering* the body refusal depends on.

    It is never a bypass in either state: exactly one complete CSRF check runs on
    every request that gets past the boundary.
    """

    def __bool__(self) -> bool:
        """Whether the view still has to supply the ordering itself.

        Two clauses rather than one stamp read on a possibly-``None`` receiver:
        "no boundary middleware is handling this request" and "one is, and it has
        not run the boundary for this request" are different facts that happen to
        want the same answer here, and folding an absence into an attribute-read
        default is how the answer stops being readable once a third case exists.
        """
        request = _boundary_middleware_request.get()
        return request is None or not boundary_enforced(request)


#: One instance, shared by every package view callback - it carries no per-view
#: state, and its answer is a property of the request rather than of the mount.
_CSRF_ORDERING_EXEMPTION = _CsrfOrderingExemption()
