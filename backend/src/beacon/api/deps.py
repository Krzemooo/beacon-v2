"""FastAPI dependencies shared by the routes.

A dependency is a function FastAPI calls before the route, passing its
result in as an argument. ``Annotated[AsyncSession, Depends(get_db)]`` reads
"an AsyncSession, obtained by calling get_db", and the aliases below (``Db``,
``CurrentUser``) let each route say that in one word.
"""

import time
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.auth import cookies
from beacon.auth.principals import OWNER, Principal
from beacon.config import Settings
from beacon.github.client import GitHubClient
from beacon.hub import Hub


def get_settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def get_hub(request: Request) -> Hub:
    hub: Hub = request.app.state.hub
    return hub


def get_github(request: Request) -> GitHubClient:
    """The GitHub App's client (tests override this dependency with one
    that talks to the fake GitHub)."""
    github: GitHubClient = request.app.state.github
    return github


async def get_db(request: Request) -> AsyncIterator[AsyncSession]:
    # A generator dependency: FastAPI runs it up to `yield`, hands the
    # session to the route, and finishes the `async with` (closing the
    # session) after the response is built.
    async with request.app.state.session_factory() as session:
        yield session


def login_key(settings: Settings) -> bytes | None:
    """The cookie signing key, or None when login is not configured."""
    if settings.panel_password_hash is None or settings.secret_key is None:
        return None
    return cookies.signing_key(
        settings.secret_key.get_secret_value(), settings.panel_password_hash.get_secret_value()
    )


def require_human(request: Request) -> Principal:
    """The panel user's principal, from a valid login cookie.

    503, not 401, when login is not configured at all: the fix is on the
    server, and the panel shows a different message for it.
    """
    key = login_key(get_settings(request))
    if key is None:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "panel login is not configured (BEACON_PANEL_PASSWORD_HASH, BEACON_SECRET_KEY)",
        )
    value = request.cookies.get(cookies.COOKIE_NAME)
    if value is None or not cookies.is_valid(key, value, int(time.time())):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "not logged in")
    return OWNER


def require_user(request: Request) -> None:
    """``require_human`` for routes that need the check but not the value."""
    require_human(request)


Db = Annotated[AsyncSession, Depends(get_db)]
SettingsDep = Annotated[Settings, Depends(get_settings)]
HubDep = Annotated[Hub, Depends(get_hub)]
GitHubDep = Annotated[GitHubClient, Depends(get_github)]
# For routes that need the check but no value: `dependencies=[Depends(require_user)]`.
CurrentUser = Depends(require_user)
# For routes that record who did something: `actor: HumanPrincipal`.
HumanPrincipal = Annotated[Principal, Depends(require_human)]
