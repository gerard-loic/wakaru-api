from custom.libs.knowledge_gating import build_knowledge_gated_router


def build_router(model, methods, *, create_validator, update_validator):
    # Liste de référence (filtres du front) : lecture CRUD classique, aussi
    # ouverte sans compte (voir visitor_access).
    return build_knowledge_gated_router(
        model,
        methods,
        create_validator=create_validator,
        update_validator=update_validator,
        public_read=True,
        knowledge_gated=False,
    )
