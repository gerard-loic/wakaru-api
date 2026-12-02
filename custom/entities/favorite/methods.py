from typing import Any

from sqlalchemy.orm import Session

from app.auth import user_has_permission
from app.crud.methods import BaseCRUDMethods
from app.crud.model import get_model
from app.exceptions import NotFoundError
from app.responses import serialize
from custom.libs.knowledge_gating import KNOWLEDGE_UNLIMITED_UID, _known_entity_ids_clause

# Entités qui peuvent être mises en favori : `entity_name` reprend le `name` du
# modèle, comme dans `user_knowledges` (le vocabulaire est l'entité `word`, les phrases `sentence`).
FAVORITE_ENTITIES = ("word", "kanji", "hiragana", "katakana", "sentence")


class FavoriteMethods(BaseCRUDMethods):

    def list_mine(
        self,
        db: Session,
        user_id: int,
        *,
        entity_name: str | None,
        limit: int,
        offset: int,
    ) -> tuple[list[dict], int]:
        """Favoris de `user_id`, du plus récent au plus ancien, filtrés sur
        `entity_name` si fourni. Chaque favori porte l'élément ciblé dans `item`
        (`None` si celui-ci a été supprimé depuis)."""
        fav = self.model.python_class
        query = db.query(fav).filter(fav.user_id == user_id, self._not_deleted())
        if entity_name is not None:
            query = query.filter(fav.entity_name == entity_name)
        total = query.count()
        favorites = (
            query.order_by(fav.created_at.desc(), self.model.pk_column.desc())
            .offset(offset)
            .limit(limit)
            .all()
        )
        return self._attach_items(db, favorites), total

    def add(self, db: Session, user_id: int, entity_name: str, entity_id: int) -> Any:
        """Met l'élément en favori pour `user_id`. Idempotent : renvoie le favori
        existant s'il y en a déjà un. 404 si l'élément n'existe pas ou si
        l'utilisateur n'y a pas encore accès (même règle que `knowledge_gating`)."""
        target = get_model(entity_name)
        visible = db.query(target.pk_column).filter(
            target.pk_column == entity_id, target.python_class.deleted_at.is_(None)
        )
        if not user_has_permission(db, user_id, KNOWLEDGE_UNLIMITED_UID):
            visible = visible.filter(_known_entity_ids_clause(target, user_id))
        if visible.first() is None:
            raise NotFoundError(entity_name, entity_id)

        # Verrou sur la ligne de l'utilisateur : sérialise ses ajouts pour éviter
        # qu'un double clic ne crée deux fois le même favori.
        user = get_model("user")
        db.query(user.python_class).filter(user.pk_column == user_id).with_for_update().first()

        existing = self._find(db, user_id, entity_name, entity_id)
        if existing is not None:
            db.commit()
            return existing
        return self.create(db, {"user_id": user_id, "entity_name": entity_name, "entity_id": entity_id})

    def remove(self, db: Session, user_id: int, entity_name: str, entity_id: int) -> None:
        """Retire l'élément des favoris de `user_id` (suppression logique). 404 s'il
        n'y était pas."""
        obj = self._find(db, user_id, entity_name, entity_id)
        if obj is None:
            raise NotFoundError(self.model.name, f"{entity_name}/{entity_id}")
        self.delete(db, obj.id)

    def _find(self, db: Session, user_id: int, entity_name: str, entity_id: int) -> Any | None:
        fav = self.model.python_class
        return (
            db.query(fav)
            .filter(
                fav.user_id == user_id,
                fav.entity_name == entity_name,
                fav.entity_id == entity_id,
                self._not_deleted(),
            )
            .first()
        )

    def _attach_items(self, db: Session, favorites: list) -> list[dict]:
        """Sérialise les favoris en y ajoutant l'élément ciblé (une requête par type
        d'entité présent dans la page)."""
        ids_by_entity: dict[str, set[int]] = {}
        for favorite in favorites:
            ids_by_entity.setdefault(favorite.entity_name, set()).add(favorite.entity_id)

        items: dict[tuple[str, int], Any] = {}
        for entity_name, ids in ids_by_entity.items():
            if entity_name not in FAVORITE_ENTITIES:
                continue
            target = get_model(entity_name)
            rows = (
                db.query(target.python_class)
                .filter(target.pk_column.in_(ids), target.python_class.deleted_at.is_(None))
                .all()
            )
            for row in rows:
                items[(entity_name, getattr(row, target.pk_name()))] = row

        return [
            {**serialize(favorite), "item": serialize(items.get((favorite.entity_name, favorite.entity_id)))}
            for favorite in favorites
        ]
