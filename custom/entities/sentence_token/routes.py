from custom.libs.knowledge_gating import build_knowledge_gated_router


def build_router(model, methods, *, create_validator, update_validator):
    # Lecture CRUD classique pour un utilisateur connecté (pas de filtrage par la
    # connaissance) ; sans compte, limitée à la leçon gratuite (visitor_access).
    return build_knowledge_gated_router(
        model,
        methods,
        create_validator=create_validator,
        update_validator=update_validator,
        public_read=True,
        knowledge_gated=False,
    )
