from app.crud.model import EntityModel, register_model
from app.crud.relationships import ManyToOne


@register_model
class FavoriteModel(EntityModel):
    name = "favorite"
    table_name = "favorites"
    url_prefix = "/favorites"
    relationships = [
        ManyToOne(attribute="user", target="user", foreign_key="user_id"),
    ]
