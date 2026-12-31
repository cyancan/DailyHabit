import os
import secrets
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import User

GITHUB_AUTHORIZE_URL = "https://github.com/login/oauth/authorize"
GITHUB_TOKEN_URL = "https://github.com/login/oauth/access_token"
GITHUB_USER_URL = "https://api.github.com/user"
GITHUB_USER_EMAILS_URL = "https://api.github.com/user/emails"
GITHUB_SCOPES = "read:user user:email"

router = APIRouter(prefix="/auth", tags=["auth"])


def _get_github_config() -> tuple[str, str, str]:
    client_id = os.getenv("GITHUB_CLIENT_ID")
    client_secret = os.getenv("GITHUB_CLIENT_SECRET")
    redirect_uri = os.getenv(
        "GITHUB_REDIRECT_URI", "http://127.0.0.1:8000/auth/callback"
    )
    if not client_id or not client_secret:
        raise HTTPException(
            status_code=500,
            detail="GitHub OAuth is not configured on the server.",
        )
    return client_id, client_secret, redirect_uri


def _pick_verified_email(emails: object) -> str | None:
    if not isinstance(emails, list):
        return None
    primary_verified = next(
        (
            item.get("email")
            for item in emails
            if isinstance(item, dict)
            and item.get("primary") is True
            and item.get("verified") is True
            and item.get("email")
        ),
        None,
    )
    if primary_verified:
        return primary_verified
    return next(
        (
            item.get("email")
            for item in emails
            if isinstance(item, dict)
            and item.get("verified") is True
            and item.get("email")
        ),
        None,
    )


@router.get("/login")
def login(request: Request):
    client_id, _, redirect_uri = _get_github_config()
    state = secrets.token_urlsafe(32)
    request.session["oauth_state"] = state

    params = urlencode(
        {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "scope": GITHUB_SCOPES,
            "state": state,
        }
    )
    return RedirectResponse(f"{GITHUB_AUTHORIZE_URL}?{params}", status_code=302)


@router.get("/callback")
async def callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    db: Session = Depends(get_db),
):
    expected_state = request.session.pop("oauth_state", None)
    if not expected_state or not state or not secrets.compare_digest(state, expected_state):
        raise HTTPException(status_code=400, detail="Invalid OAuth state")

    if error:
        return RedirectResponse("/", status_code=303)

    if not code:
        raise HTTPException(status_code=400, detail="Missing authorization code")

    client_id, client_secret, redirect_uri = _get_github_config()

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            token_resp = await client.post(
                GITHUB_TOKEN_URL,
                data={
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "code": code,
                    "redirect_uri": redirect_uri,
                },
                headers={"Accept": "application/json"},
            )
            token_resp.raise_for_status()
            token_data = token_resp.json()
            access_token = token_data.get("access_token")
            if not access_token:
                raise HTTPException(
                    status_code=502,
                    detail="GitHub did not return an access token.",
                )

            auth_headers = {
                "Authorization": f"Bearer {access_token}",
                "Accept": "application/vnd.github+json",
            }
            user_resp = await client.get(GITHUB_USER_URL, headers=auth_headers)
            user_resp.raise_for_status()
            profile = user_resp.json()

            # Use only a verified email from /user/emails (never trust unverified /user.email).
            verified_email = None
            emails_resp = await client.get(
                GITHUB_USER_EMAILS_URL, headers=auth_headers
            )
            if emails_resp.status_code == 200:
                verified_email = _pick_verified_email(emails_resp.json())
    except HTTPException:
        raise
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(
            status_code=502,
            detail="Failed to communicate with GitHub.",
        ) from exc

    github_id = profile.get("id")
    username = profile.get("login")
    if github_id is None or not username:
        raise HTTPException(
            status_code=502,
            detail="GitHub returned an incomplete user profile.",
        )

    user = db.execute(
        select(User).where(User.github_id == int(github_id))
    ).scalar_one_or_none()
    if user is None:
        user = User(
            github_id=int(github_id),
            username=username,
            email=verified_email,
        )
        db.add(user)
    else:
        user.username = username
        if verified_email is not None:
            user.email = verified_email

    db.commit()
    db.refresh(user)

    request.session["user_id"] = user.id
    return RedirectResponse("/", status_code=303)


@router.post("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/", status_code=303)
