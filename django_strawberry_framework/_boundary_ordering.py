"""The marks and the method name the request-body boundary's ordering rests on.

``views.py`` owns the boundary itself - the cumulative body cap (spec-046
Decision 7) and the header-only wire-encoding refusals (Decision 9) - while
``middleware/request_body.py`` owns *where in the request lifecycle* it runs
(Decision 18). Neither module imports the other, so the marks they exchange, the
method name they share and what each one means live here, and this module imports
neither of them.

The protocol
------------

:data:`_BOUNDARY_MARKER` is stamped on the view callback by
``views.py::_boundary_view`` and read by the boundary middleware. It says: *this
callback claims to mount a package view whose body boundary a chain entry can
run* - a claim ``middleware/request_body.py::_package_view_instance`` still checks
against the callback's ``view_class`` bookkeeping. An attribute rather than a class
check, so recognizing a package callback needs no import of the view classes.

:data:`_BOUNDARY_ENFORCED` is stamped on the request by the middleware once the
recognized mount's boundary has passed. A later middleware entry then runs nothing,
and :class:`_CsrfOrderingExemption` is withdrawn for that request. Nothing else
writes it, so a request without it is one whose ordering the view still owns: the
exemption is keyed on the stamp, a property of the request, rather than on the
middleware being installed, a property of the chain. The stamp never lets a view
skip its own check: a wrapper can dispatch a mount other than the one the chain
measured, so each view instance records the request it has checked. The callback
clears it on entry, once every ``process_view`` has run, so it never answers for
another request the operation dispatches in-process.

:data:`_BOUNDARY_MOUNT` is the token ``views.py::_boundary_view`` mints for each
callback it returns. The middleware sets the mount's view instance up through
Django's normal ``setup`` lifecycle, runs its boundary, and leaves the token and the
instance on the request under :data:`_BOUNDARY_PREPARED_VIEW`. A callback dispatches
the prepared instance only when it carries that callback's own token, and otherwise
builds a fresh one, which checks its own limit.

:data:`_BOUNDARY_METHOD` names the method the middleware invokes on the instance it
prepares, so the middleware reaches the boundary without importing the views.
"""

from __future__ import annotations

from contextvars import ContextVar
from typing import TYPE_CHECKING

from .utils._narrowing import is_exact_pair, read_attr

if TYPE_CHECKING:
    from django.http import HttpRequest


#: ``True``, on the callback. Spelled at its one writer and its one reader: a drifted
#: value is declined, which leaves the view to supply the ordering rather than skipping
#: a boundary. A second reader, or a value richer than ``True``, earns it a writer /
#: reader pair here.
_BOUNDARY_MARKER = "graphql_request_body_boundary"

#: ``True`` until a package callback takes the request. Written and read only through
#: :func:`stamp_boundary_enforced`, :func:`clear_boundary_enforced` and
#: :func:`boundary_enforced`.
_BOUNDARY_ENFORCED = "graphql_request_body_boundary_enforced"

#: An opaque token, on the callback; Django decorators copy it with the callback's other
#: attributes. It keys only the prepared-view handoff: recognition stays on
#: :data:`_BOUNDARY_MARKER`, so a marked callback without a token is still recognized and
#: dispatches a fresh instance. Reconsider folding the two once that shape is ruled
#: outside the protocol.
_BOUNDARY_MOUNT = "graphql_request_body_boundary_mount"

#: ``(mount token, prepared view instance)``, on the request. Written and read only
#: through :func:`stamp_prepared_view` and :func:`consume_prepared_view`.
_BOUNDARY_PREPARED_VIEW = "graphql_request_body_boundary_prepared_view"

#: ``views.py::_RequestBodyBoundaryMixin._enforce_request_boundary``, by name.
_BOUNDARY_METHOD = "_enforce_request_boundary"


def stamp_boundary_enforced(request: HttpRequest) -> None:
    """Record that a chain participant ran a boundary for this request and it passed."""
    setattr(request, _BOUNDARY_ENFORCED, True)


def clear_boundary_enforced(request: HttpRequest) -> None:
    """End the chain's claim on this request as a package callback takes it.

    The exemption cannot see which request a CSRF check is about. A callback the
    operation calls under ``csrf_protect`` with a request of its own travelled no
    chain, so an outer stamp still standing would let CSRF parse that body unmeasured.
    """
    setattr(request, _BOUNDARY_ENFORCED, False)


def boundary_enforced(request: HttpRequest) -> bool:
    """Whether a chain participant has already run a boundary for this request.

    Not proof that the dispatched mount's own limit was checked.
    """
    return bool(read_attr(request, _BOUNDARY_ENFORCED, False))


def stamp_prepared_view(request: HttpRequest, mount: object, view: object) -> None:
    """Stamp ``(mount token, prepared view instance)`` on the request.

    The pack half of the prepared-view handoff; :func:`consume_prepared_view` is the
    unpack half. The caller holds the ``mount is not None`` gate, so a callback
    carrying no token gets no prepared instance.
    """
    setattr(request, _BOUNDARY_PREPARED_VIEW, (mount, view))


def consume_prepared_view(request: HttpRequest, mount: object) -> object | None:
    """Consume the prepared view stamped for this mount, if it carries it.

    The stamp is honored only when it is an exact 2-tuple whose first slot is this
    mount's own token, and it is deleted as it is read so no second callback can
    inherit it. Anything else - no stamp, a malformed one, another mount's - answers
    ``None``, and the caller dispatches a fresh instance.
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

        True when no boundary middleware is handling this request, or one is and has
        not run a boundary for it.
        """
        request = _boundary_middleware_request.get()
        return request is None or not boundary_enforced(request)


#: One instance, shared by every package view callback - it carries no per-view
#: state, and its answer is a property of the request rather than of the mount.
_CSRF_ORDERING_EXEMPTION = _CsrfOrderingExemption()
