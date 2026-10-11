from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from dataroute.api.deps import current_user, get_session
from dataroute.api.schemas import LoginRequest, UserOut
from dataroute.api.security import verify_password
from dataroute.db.models.user import User

router = APIRouter()


@router.post("/auth/login", response_model=UserOut)
def login(body: LoginRequest, request: Request, db: Session = Depends(get_session)):
    user = db.scalar(select(User).where(User.email == body.email))
    if user is None or not verify_password(user.password_hash, body.password):
        raise HTTPException(status_code=401, detail="Invalid email or password")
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
