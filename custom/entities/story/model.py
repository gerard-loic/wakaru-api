from app.crud.model import EntityModel, register_model


@register_model
class StoryModel(EntityModel):
    name = "story"
    table_name = "stories"
    url_prefix = "/stories"
    relationships = [
    ]
