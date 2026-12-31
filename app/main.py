import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.middleware.sessions import SessionMiddleware

from app import models  # noqa: F401 - registers User model with Base.metadata
from app.auth import router as auth_router
from app.database import Base, engine, get_db

SESSION_SECRET_KEY = os.getenv("SESSION_SECRET_KEY")
if not SESSION_SECRET_KEY:
    raise RuntimeError(
        "SESSION_SECRET_KEY is not set. Add it to .env (or your host environment variables)."
    )

GITHUB_REDIRECT_URI = os.getenv(
    "GITHUB_REDIRECT_URI", "http://127.0.0.1:8000/auth/callback"
)

templates = Jinja2Templates(directory=str(Path(__file__).resolve().parent / "templates"))


@asynccontextmanager
async def lifespan(app: FastAPI):
    Base.metadata.create_all(bind=engine)
    yield


app = FastAPI(title="DailyHabit", lifespan=lifespan)
app.add_middleware(
    SessionMiddleware,
    secret_key=SESSION_SECRET_KEY,
    same_site="lax",
    https_only=GITHUB_REDIRECT_URI.startswith("https://"),
)
app.include_router(auth_router)


@app.get("/", response_class=HTMLResponse)
def home(request: Request, db: Session = Depends(get_db)):
    user = None
    user_id = request.session.get("user_id")
    if user_id is not None:
        user = db.get(models.User, user_id)
        if user is None:
            request.session.clear()
    return templates.TemplateResponse(
        request=request,
        name="home.html",
        context={"user": user},
    )


@app.get("/health")
def health_check(db: Session = Depends(get_db)):
    try:
        db.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=503,
            detail="Database connection failed",
        ) from exc

    return {"status": "ok", "database": "connected"}
