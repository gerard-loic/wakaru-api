"""Accès visiteur (sans compte) au contenu de la leçon gratuite.

Les routes de lecture (`GET ""`, `QUERY ""`, `POST /query`, `GET /{item_id}`) des
entités construites avec `build_knowledge_gated_router(..., public_read=True)` sont
marquées publiques :

- avec un Bearer token, l'authentification et la permission sont vérifiées comme
  avant (`authenticate`), et le filtrage habituel s'applique ;
- sans token, la requête est servie en mode visiteur : seules les lignes rattachées
  à la leçon gratuite (`free_theme_id`) sont visibles (voir `visitor_clause`).

Exceptions, entièrement visibles d'un visiteur (`FULLY_VISIBLE`) : les kana, base
de l'écriture, et les listes de référence qui servent de filtres au front.

La leçon gratuite est `WAKARU_FREE_THEME_ID` si défini, sinon le plus ancien thème
publié (`publicated_at` renseigné). Aucun thème publié = rien de visible.
"""

from fastapi import Request
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import false, select, true
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from app.auth import _extract_token, authenticate, mark_public
from app.crud.mapper import get_association_table
from app.crud.model import EntityModel, get_model


class _VisitorSettings(BaseSettings):
    # Id du thème accessible sans compte. Vide = le plus ancien thème publié.
    free_theme_id: int | None = None

    model_config = SettingsConfigDict(env_file=".env", env_prefix="WAKARU_", extra="ignore")


visitor_settings = _VisitorSettings()


def mark_public_read(model: type[EntityModel]) -> None:
    """Marque publiques les routes de lecture de `model` (auth alors faite par
    `resolve_optional_user`)."""
    prefix = model.prefix()
    mark_public(prefix, "GET")
    mark_public(prefix, "QUERY")
    mark_public(f"{prefix}/query", "POST")
    mark_public(f"{prefix}/{{item_id}}", "GET")


def resolve_optional_user(request: Request, db: Session) -> int | None:
    """Sur une route marquée publique : authentifie si un Bearer est fourni (token
    invalide = 401, comme ailleurs), sinon renvoie `None` (visiteur)."""
    if _extract_token(request) is None:
        request.state.user_id = None
        return None
    request.state.user_id = authenticate(request, db)
    return request.state.user_id


def free_theme_id(db: Session) -> int | None:
    themes = get_model("theme").table
    query = select(themes.c.id).where(themes.c.deleted_at.is_(None))
    if visitor_settings.free_theme_id is not None:
        query = query.where(themes.c.id == visitor_settings.free_theme_id)
    else:
        query = query.where(themes.c.publicated_at.is_not(None)).order_by(
            themes.c.created_at.asc(), themes.c.id.asc()
        )
    return db.scalar(query.limit(1))


def _theme_word_ids(theme_id: int):
    tw = get_model("theme_word").table.c
    return select(tw.word_id).where(tw.theme_id == theme_id, tw.deleted_at.is_(None))


def _theme_ids_of(entity: str, theme_id: int):
    """Ids des lignes de `entity` (colonne `theme_id`) rattachées au thème."""
    table = get_model(entity).table.c
    return select(table.id).where(table.theme_id == theme_id, table.deleted_at.is_(None))


# Entités dont toutes les lignes sont visibles sans compte.
FULLY_VISIBLE = frozenset(
    {"hiragana", "katakana", "partofspeeche", "grammar_category", "exercise_category"}
)


def visitor_clause(db: Session, model: type[EntityModel]) -> ColumnElement:
    """Clause ne gardant, pour un visiteur, que les lignes de `model` rattachées à la
    leçon gratuite (sauf `FULLY_VISIBLE`). Entité non prévue ici = rien de visible."""
    if model.name in FULLY_VISIBLE:
        return true()
    theme_id = free_theme_id(db)
    if theme_id is None:
        return false()
    columns = model.table.c
    name = model.name
    if name == "theme":
        return model.pk_column == theme_id
    if name in ("grammar_rule", "sentence", "exercise", "theme_word"):
        return columns.theme_id == theme_id
    if name == "word":
        return model.pk_column.in_(_theme_word_ids(theme_id))
    if name == "kanji":
        theme_kanji = get_association_table("theme_kanji")
        return model.pk_column.in_(
            select(theme_kanji.c.kanji_id).where(theme_kanji.c.theme_id == theme_id)
        )
    if name == "composition":
        return columns.word_id.in_(_theme_word_ids(theme_id))
    if name == "sentence_token":
        return columns.sentence_id.in_(_theme_ids_of("sentence", theme_id))
    if name == "exercise_item":
        return columns.exercise_id.in_(_theme_ids_of("exercise", theme_id))
    return false()
