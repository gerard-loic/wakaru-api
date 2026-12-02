from typing import Literal

from fastapi import Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.config import get_settings
from app.crud.routes import build_crud_router
from app.database import get_db
from app.exceptions import UnauthorizedError
from app.responses import success_response

_settings = get_settings()

# Doit rester aligné sur FAVORITE_ENTITIES (methods.py).
FavoriteEntity = Literal["word", "kanji", "hiragana", "katakana", "sentence"]


class AddFavoriteValidator(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entity_name: FavoriteEntity
    entity_id: int = Field(ge=1)


def _current_user_id(request: Request) -> int:
    user_id = getattr(request.state, "user_id", None)
    if user_id is None:
        raise UnauthorizedError("Utilisateur non authentifié.")
    return user_id


def build_router(model, methods, *, create_validator, update_validator):
    # CRUD standard : réservé à l'administration (aucune permission USER dessus).
    router = build_crud_router(
        model, methods, create_validator=create_validator, update_validator=update_validator
    )

    @router.get("/me")
    def list_mine(
        request: Request,
        entity_name: FavoriteEntity | None = Query(None, description="Ne garder qu'un type d'élément"),
        limit: int = Query(_settings.default_page_size, ge=1, le=_settings.max_page_size),
        offset: int = Query(0, ge=0),
        page: int | None = Query(None, ge=1, description="Page affichée (1-indexée, prime sur offset)"),
        db: Session = Depends(get_db),
    ):
        """Favoris de l'utilisateur connecté, du plus récent au plus ancien, avec
        l'élément ciblé dans `item`."""
        user_id = _current_user_id(request)
        resolved_offset = (page - 1) * limit if page is not None else offset
        items, total = methods.list_mine(
            db, user_id, entity_name=entity_name, limit=limit, offset=resolved_offset
        )
        return success_response(
            items,
            meta={
                "total": total,
                "limit": limit,
                "offset": resolved_offset,
                "page": resolved_offset // limit + 1,
            },
        )

    @router.post("/me")
    def add_mine(payload: AddFavoriteValidator, request: Request, db: Session = Depends(get_db)):
        """Ajoute un élément aux favoris de l'utilisateur connecté (idempotent)."""
        user_id = _current_user_id(request)
        obj = methods.add(db, user_id, payload.entity_name, payload.entity_id)
        return success_response(obj)

    @router.delete("/me/{entity_name}/{entity_id}")
    def remove_mine(
        entity_name: FavoriteEntity, entity_id: int, request: Request, db: Session = Depends(get_db)
    ):
        """Retire un élément des favoris de l'utilisateur connecté."""
        user_id = _current_user_id(request)
        methods.remove(db, user_id, entity_name, entity_id)
        return success_response(None)

    # GET /{item_id} est déclaré par le core avant nous et capturerait "/me" : on
    # remonte les routes /me en tête pour qu'elles soient évaluées en premier.
    me_prefix = f"{model.prefix()}/me"
    router.routes.sort(key=lambda route: not route.path.startswith(me_prefix))

    return router
