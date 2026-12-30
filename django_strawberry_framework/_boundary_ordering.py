"""The marks the request-body boundary's ordering rests on.

``views.py`` owns the boundary itself - the cumulative body cap (spec-046
Decision 7) and the header-only wire-encoding refusals (Decision 9) - while
``middleware/request_body.py`` owns *where in the request lifecycle* it runs
(Decision 18). Neither module imports the other, so the marks they exchange and what
each one means live here, and this module imports neither of them.

The protocol
------------

:data:`_BOUNDARY_MARKER` holds the token each ``as_view`` in ``views.py`` mints for the
callback it returns, and is read by the boundary middleware. It says: *this
callback claims to mount a package view whose body boundary a chain entry can
run* - a claim ``middleware/request_body.py::_package_view_instance`` still checks
against the callback's ``view_class`` bookkeeping. An attribute rather than a class
check, so recognizing a package callback needs no import of the view classes.

:data:`_BOUNDARY_ENFORCED` is stamped on the request by the middleware once the
recognized mount's boundary has passed, and cleared by the package callback that
takes the request, whichever mount was measured. While it stands, a later middleware
entry runs nothing and :class:`_CsrfOrderingExemption` is withdrawn. Without it the
view owns the ordering: the exemption is keyed on the stamp, a property of the
request, rather than on the middleware being installed, a property of the chain. The
stamp never lets a view skip its own check: a wrapper can dispatch a mount other than
the one the chain measured, so each view instance records the request it has checked.
The clear comes once every ``process_view`` has run, so the stamp never answers for
another request the operation dispatches in-process.

:data:`_BOUNDARY_PREPARED_VIEW` hands the measured view to its callback. The
middleware sets the mount's view instance up through Django's normal ``setup``
lifecycle, runs its boundary, and leaves the instance on the request, keyed by the
mount's token and the URL arguments ``setup`` was given. A callback dispatches the
prepared instance only when that token is its own and those are the arguments it was
called with: a decorator or a later ``process_view`` can change what the URL resolver
matched. Otherwise it builds a fresh one, which checks its own limit.
"""

from __future__ import annotations

from contextvars import ContextVar
from typing import TYPE_CHECKING

from .utils._narrowing import is_dict, is_exact_pair, read_attr, require

if TYPE_CHECKING:
    from django.http import HttpRequest


#: An opaque token, on the callback, one per mount; Django decorators copy it with the
#: callback's other attributes. Carrying it is what recognition reads, and its identity
#: keys the prepared-view handoff. Spelled at its one writer and its one reader; a
#: second reader earns it a writer / reader pair here.
_BOUNDARY_MARKER = "graphql_request_body_boundary"

#: ``True``, on the request, from a passed boundary until a package callback takes the
#: request: absent before, ``False`` after. Set by :func:`stamp_prepared_view`, cleared by
#: :func:`consume_prepared_view`, read by :func:`boundary_enforced`.
_BOUNDARY_ENFORCED = "graphql_request_body_boundary_enforced"

#: ``(what _handoff_objects returns, prepared view instance)``, on the request. Written
#: and read only through :func:`stamp_prepared_view` and :func:`consume_prepared_view`.
_BOUNDARY_PREPARED_VIEW = "graphql_request_body_boundary_prepared_view"


def boundary_enforced(request: HttpRequest) -> bool:
    """Return whether the chain's boundary stamp stands on this request.

    False again once a package callback has taken the request. Not proof that the
    dispatched mount's own limit was checked.
    """
    return bool(read_attr(request, _BOUNDARY_ENFORCED, False))


def _handoff_objects(
    mount: object,
    args: tuple[object, ...],
    kwargs: dict[str, object],
) -> dict[int | str, object]:
    """Return the mount token and every URL argument in a new dict, by position or name."""
    return dict(enumerate((mount, *args))) | kwargs


def stamp_prepared_view(
    request: HttpRequest,
    view: object,
    mount: object,
    args: tuple[object, ...],
    kwargs: dict[str, object],
) -> None:
    """Record on the request that its boundary passed, and the view it passed on.

    The pack half of the prepared-view handoff; :func:`consume_prepared_view` is the
    unpack half. The view is keyed by its mount token and URL arguments, in a dict of its
    own because Django hands every ``process_view`` the one ``kwargs`` it then calls the
    callback with, and a later one may edit it.
    """
    setattr(request, _BOUNDARY_ENFORCED, True)
    setattr(request, _BOUNDARY_PREPARED_VIEW, (_handoff_objects(mount, args, kwargs), view))


def consume_prepared_view(
    request: HttpRequest,
    mount: object,
    args: tuple[object, ...],
    kwargs: dict[str, object],
) -> object | None:
    """Take the request for a package callback; return the view prepared for this call, or ``None``.

    Taking it ends the chain's claim, whichever mount was measured. The exemption cannot see
    which request a CSRF check is about: a callback the operation calls under
    ``csrf_protect`` with a request of its own travelled no chain, so an outer stamp still
    standing would let CSRF parse that body unmeasured.

    A stamp is honored only when it holds this mount's own token and the very objects
    the callback was called with, at the same positions and under the same names. A
    value replaced by an equal one is a change: the view would hold the other object,
    and comparing them would run the argument's own ``__eq__``, which evaluates a lazy
    one. Anything else - no stamp, another mount's, other arguments - answers ``None``,
    and the caller dispatches a fresh instance.

    An honored stamp is deleted, so a second call of the same callback dispatches a
    fresh instance; a declined one stays on the request.
    """
    setattr(request, _BOUNDARY_ENFORCED, False)
    prepared = read_attr(request, _BOUNDARY_PREPARED_VIEW, None)
    if not is_exact_pair(prepared):
        return None
    stamped = require(prepared[0], is_dict)
    called = _handoff_objects(mount, args, kwargs)
    if stamped.keys() != called.keys() or any(
        stamped[key] is not value for key, value in called.items()
    ):
        return None
    delattr(request, _BOUNDARY_PREPARED_VIEW)
    return prepared[1]


#: The request the boundary middleware is currently handling, or ``None`` outside
#: any such request - the one fact :class:`_CsrfOrderingExemption` needs that the
#: view callback cannot carry, since a callback attribute is process-wide while
#: the chain a request travels through is not. A ``ContextVar`` rather than a
#: thread local so the async chain sees it too, set and reset around the downstream
#: call. A request the operation dispatches in-process without a chain of its own
#: still reads the enclosing one, which is why :func:`consume_prepared_view` ends
#: that request's stamp.
_boundary_middleware_request: ContextVar[HttpRequest | None] = ContextVar(
    "django_strawberry_framework_boundary_middleware_request",
    default=None,
)


class _CsrfOrderingExemption:
    """The package view callback's ``csrf_exempt`` value: true only when needed.

    ``CsrfViewMiddleware.process_view`` consults the mark as
    ``if getattr(callback, "csrf_exempt", False)``, so the value is read for its
    truthiness at request time. It is handed no request, so whichever request is
    being checked, it answers for the one the boundary middleware is handling:
    *does the :data:`_BOUNDARY_ENFORCED` stamp stand on that request?*

    Only a standing stamp withdraws the exemption. The deployment's own
    ``CsrfViewMiddleware`` (or subclass) then runs normally, after the boundary.

    In every other state the view supplies the ordering: the exemption is true, the
    CSRF middleware skips the callback, and the view runs the boundary and re-enters
    CSRF from inside. That covers a request no boundary middleware is handling; one
    whose callback the middleware did not recognize, which degrades the CSRF *class*
    to Django's stock implementation rather than the *ordering* the body refusal
    depends on; and every check made after a package callback has taken the request
    (:func:`consume_prepared_view`).

    It is never a bypass in either state: a package view runs no operation before the
    request has passed one complete CSRF check.
    """

    def __bool__(self) -> bool:
        """Return whether the view still has to supply the ordering itself.

        True when no boundary middleware is handling a request, or the stamp does not
        stand on the one it is handling.
        """
        request = _boundary_middleware_request.get()
        return request is None or not boundary_enforced(request)


#: One instance, shared by every package view callback - it carries no per-view
#: state, and its answer is a property of the request rather than of the mount.
_CSRF_ORDERING_EXEMPTION = _CsrfOrderingExemption()
