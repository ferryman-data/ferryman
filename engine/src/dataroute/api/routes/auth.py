from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from dataroute.api.deps import current_user, get_session
from dataroute.api.schemas import LoginRequest, UserOut
from dataroute.api.security import DUMMY_HASH, verify_password
from dataroute.db.models.user import User

router = APIRouter()


@router.post("/auth/login", response_model=UserOut)
def login(body: LoginRequest, request: Request, db: Session = Depends(get_session)):
    throttle = request.app.state.login_throttle
    key = (request.client.host if request.client else "", body.email.lower())
    retry_after = throttle.retry_after(key)
    if retry_after is not None:
        raise HTTPException(
            status_code=429,
            detail="Too many failed sign-in attempts. Try again later.",
            headers={"Retry-After": str(retry_after)},
        )
    user = db.scalar(select(User).where(User.email == body.email))
    valid = verify_password(user.password_hash if user else DUMMY_HASH, body.password)
    if user is None or not valid:
        throttle.record_failure(key)
        raise HTTPException(status_code=401, detail="Invalid email or password")
    throttle.reset(key)
    request.session.clear()
    request.session["user_id"] = str(user.id)
    request.session["session_version"] = user.session_version
    return user


@router.post("/auth/logout", status_code=204)
def logout(request: Request, db: Session = Depends(get_session)) -> Response:
    # Clearing this cookie alone would leave any copy of it valid until it expires.
    try:
        user = current_user(request, db)
    except HTTPException:
        user = None
    if user is not None:
        user.session_version += 1
        db.commit()
    request.session.clear()
    return Response(status_code=204)


@router.get("/me", response_model=UserOut)
def me(user: User = Depends(current_user)):
    return user
