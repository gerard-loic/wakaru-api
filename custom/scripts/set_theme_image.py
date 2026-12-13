"""Remplace l'image du dernier thème créé (ou du thème `--id`), avec son crédit et sa
licence.

L'image suit le traitement de l'import (`LLMHelper._importTheme`) : téléchargée,
stockée dans `media/themes/` sous un nom aléatoire et servie publiquement. Une image
Wikimedia (miniature de n'importe quelle largeur, fichier original ou page
`File:`/`Fichier:`) est demandée en miniature de 1280 px de large, comme les images
proposées à l'import ; si l'original est plus étroit, il est pris tel quel. Les autres
URLs sont téléchargées sans redimensionnement.

L'ancien fichier est conservé : les mails d'annonce déjà envoyés pointent vers lui.

Usage:
    ./cmd.sh set_theme_image --url URL --author "Auteur" --licence "CC BY-SA 4.0" --dry-run
    ./cmd.sh set_theme_image --url URL --author "Auteur" --licence "CC BY-SA 4.0"
    ./cmd.sh set_theme_image --id 12 --url URL --author "Auteur" --licence "CC BY-SA 4.0"
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Remplace l'image du dernier thème créé, avec son auteur et sa licence."
    )
    parser.add_argument("--url", required=True, help="URL de l'image (Wikimedia ou autre).")
    parser.add_argument(
        "--author", required=True, help="Auteur de l'image, enregistré dans `image_credit`."
    )
    parser.add_argument(
        "--licence", "--license", dest="licence", required=True, help="Licence de l'image, ex: 'CC BY-SA 4.0'."
    )
    parser.add_argument("--id", type=int, help="Id du thème. Par défaut : le dernier thème créé.")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Ne télécharge rien et ne modifie rien : affiche le thème et les URLs qui seraient essayées.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    url, author, licence = args.url.strip(), args.author.strip(), args.licence.strip()
    if not url or not author or not licence:
        raise SystemExit("--url, --author et --licence ne peuvent pas être vides.")

    from sqlalchemy import select, update

    from app.crud.model import get_model
    from app.database import SessionLocal
    from app.main import app  # noqa: F401  (déclenche le mapping ORM et `custom.setup`)
    from custom.libs.mediahelper import THEME_IMAGE_WIDTH, MediaHelper

    media = MediaHelper()
    db = SessionLocal()
    try:
        themes = get_model("theme").table
        query = select(themes).where(themes.c.deleted_at.is_(None))
        if args.id is not None:
            query = query.where(themes.c.id == args.id)
        else:
            # Même sélection que `activate_new_theme`
            query = query.order_by(themes.c.created_at.desc(), themes.c.id.desc()).limit(1)
        theme = db.execute(query).first()
        if theme is None:
            raise SystemExit(f"Aucun thème avec l'id {args.id}." if args.id is not None else "Aucun thème.")

        print(f"Thème        : {theme.name} (id={theme.id})")
        print(f"Publication  : {theme.publicated_at or 'non publié'}")
        print(f"Image        : {theme.image or 'aucune'}")
        print(f"  crédit     : {theme.image_credit or '-'}")
        print(f"  licence    : {theme.image_licence or '-'}")
        print("Remplacée par :")
        print(f"  crédit     : {author}")
        print(f"  licence    : {licence}")
        print("  URLs essayées dans l'ordre :")
        for candidate in media._getCandidateUrls(url, THEME_IMAGE_WIDTH):
            print(f"    - {candidate}")
        if theme.publicated_at:
            print("\n! Thème déjà publié : les mails d'annonce envoyés gardent l'ancienne image.")

        if args.dry_run:
            print("\n--dry-run : rien n'a été téléchargé ni modifié.")
            return

        try:
            image = media.downloadImage(url, subdir="themes", width=THEME_IMAGE_WIDTH)
        except Exception as e:
            raise SystemExit(f"\nImage non téléchargée, thème inchangé : {e!r}")

        try:
            db.execute(
                update(themes)
                .where(themes.c.id == theme.id)
                .values(image=image, image_credit=author, image_licence=licence)
            )
            db.commit()
        except Exception:
            db.rollback()
            new_file = media.getLocalPath(image)
            if new_file is not None:
                new_file.unlink(missing_ok=True)
            raise

        print(f"\nNouvelle image : {image}")
        old_file = media.getLocalPath(theme.image)
        if old_file is not None:
            print(f"Ancien fichier conservé : {old_file}")
    finally:
        db.close()


if __name__ == "__main__":
    main()
