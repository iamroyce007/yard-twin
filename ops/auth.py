"""Role-based permissions for the operations API.

Roles (each includes the ones before it):
  viewer   read everything
  operator vehicles: add / remove / modify, manual slot assignment and moves, driver status, truck events
  planner  layout overlay: closures, construction zones, lane rules, diversions, zone capacities, loading plans
  admin    publish layout edits (rebuild), import, switch demo / live mode, users

Identity: with `ops.auth.tokens` configured (token -> {user, role}) every request must send
`Authorization: Bearer <token>`. Without tokens (local prototyping) the X-User / X-Role headers are
trusted and a missing role is `ops.auth.default_role`. Configure tokens before any real deployment.
"""
from __future__ import annotations

import contextvars
from dataclasses import dataclass

from fastapi import HTTPException, Request

from twin.geo import config

ROLES = ("viewer", "operator", "planner", "admin")

PERMISSIONS = {
    "view": "viewer",
    "vehicle.write": "operator",
    "vehicle.override": "operator",
    "driver.write": "operator",
    "truck.event": "operator",
    "layout.overlay": "planner",
    "loading.plan": "planner",
    "orders.write": "planner",
    "layout.publish": "admin",
    "layout.import": "admin",
    "mode.switch": "admin",
}


@dataclass
class Identity:
    user: str
    role: str

    def can(self, perm: str) -> bool:
        need = PERMISSIONS.get(perm, "admin")
        return ROLES.index(self.role) >= ROLES.index(need)


def _cfg() -> dict:
    return (config().get("ops") or {}).get("auth") or {}


def identify(request: Request) -> Identity:
    c = _cfg()
    tokens = c.get("tokens") or {}
    if tokens:
        h = request.headers.get("authorization", "")
        tok = h[7:] if h.lower().startswith("bearer ") else request.query_params.get("token")
        t = tokens.get(tok or "")
        if not t:
            raise HTTPException(401, "missing or unknown token")
        return Identity(t.get("user", "?"), t.get("role", "viewer"))
    role = (request.headers.get("x-role") or c.get("default_role") or "viewer").lower()
    if role not in ROLES:
        raise HTTPException(400, f"unknown role {role!r}; roles: {', '.join(ROLES)}")
    return Identity(request.headers.get("x-user") or "anonymous", role)


_ROLE: contextvars.ContextVar[str | None] = contextvars.ContextVar("ops_role", default=None)


def current_role() -> str | None:
    """Role of the request being served (set by require), for audit rows written deep in helpers."""
    return _ROLE.get()


def require(request: Request, perm: str) -> Identity:
    ident = identify(request)
    _ROLE.set(ident.role)
    if not ident.can(perm):
        raise HTTPException(403, f"role {ident.role!r} may not {perm} (needs {PERMISSIONS.get(perm, 'admin')})")
    return ident
