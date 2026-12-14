"""
Requêtes d'agrégation des dégâts agricoles (restitution : graphiques et carte).

Toutes les données concernent la zone OEASC (communes de `ref_geo.communes_aoa`).
Le périmètre se restreint par le filtre sur les communes.
"""

import json

from sqlalchemy import and_, case, distinct, func, select, text, true

from .models import (
    TSaisonAgricole,
    TCulture,
    TTypeCulture,
    TDeclarationAgricole,
    TUgAgricole,
)

from oeasc.utils.env import db as DB
from oeasc.ref_geo_oeasc.models import TCommunesArea
from ..commons.models import TEspeces

ZONE = "OEASC"

# tolérance (en mètres, les géométries sont en Lambert-93) de simplification des
# contours de communes envoyés à la carte
TOLERANCE_SIMPLIFICATION = 50

# part minimale de la surface d'une commune dans le périmètre OEASC pour qu'elle
# figure sur la carte (écarte les communes qui ne font que toucher la limite)
PART_MIN_DANS_OEASC = 0.05

# secteur géographique de l'OEASC (`ref_geo`) -> unité de gestion agricole correspondante
UG_PAR_SECTEUR_GEO = {
    "Aigoual": "10 / AIGOUAL",
    "Causses et Gorges": "08 / MEJEAN",
    "Mont Lozère": "09 / MONT LOZERE",
    "Vallées cévenoles": "11 / CEVENNES",
}


def _surface_ha(colonne):
    """Somme d'une surface limitée aux lignes exprimées en hectares.

    Quelques déclarations (arbres fruitiers, plants maraîchers, récoltes au kg)
    portent dans la colonne « surface » un nombre de plants ou un poids, signalé
    par `unit_quantite_detruite` : elles ne sont pas des hectares.
    """
    return func.coalesce(
        func.sum(
            case(
                (
                    func.lower(TDeclarationAgricole.unit_quantite_detruite) == "ha",
                    colonne,
                ),
                else_=0,
            )
        ),
        0,
    )


def _filtre_declarations(communes=None, types_culture=None, especes=None):
    """Conditions optionnelles sur les déclarations. Pour chaque critère :
    `None` = pas de filtre ; liste = ne garder que ces valeurs (liste vide = rien).
    - communes : ids de `ref_geo.communes_aoa` ;
    - types_culture : ids de `t_type_culture` (via la culture de la déclaration) ;
    - especes : ids de `t_especes`."""
    conditions = []
    if communes is not None:
        conditions.append(TDeclarationAgricole.id_commune.in_(communes))
    if types_culture is not None:
        conditions.append(
            TDeclarationAgricole.id_culture.in_(
                select(TCulture.id_culture).where(
                    TCulture.id_type_culture.in_(types_culture)
                )
            )
        )
    if especes is not None:
        conditions.append(TDeclarationAgricole.id_espece.in_(especes))
    return and_(true(), *conditions)


def get_options_filtres():
    """Valeurs proposées dans les filtres des graphiques : communes (triées par
    département puis nom), types de culture et espèces présentes dans les déclarations,
    et secteurs (unités de gestion de l'OEASC) avec les communes de chacun."""
    communes = DB.session.execute(
        select(TCommunesArea.id, TCommunesArea.nom, TCommunesArea.insee_dep)
        .order_by(TCommunesArea.insee_dep, TCommunesArea.nom)
    ).all()
    types_culture = DB.session.execute(
        select(TTypeCulture.id_type_culture, TTypeCulture.nom_type_culture).order_by(
            TTypeCulture.nom_type_culture
        )
    ).all()
    especes = DB.session.execute(
        select(TEspeces.id_espece, TEspeces.nom_espece)
        .where(
            TEspeces.id_espece.in_(
                select(TDeclarationAgricole.id_espece).where(
                    TDeclarationAgricole.id_espece.isnot(None)
                )
            )
        )
        .order_by(TEspeces.nom_espece)
    ).all()
    # une commune appartient aux unités de gestion dans lesquelles elle a des
    # déclarations (comme les contours de la carte) ; sans déclaration, elle est
    # rattachée d'après le périmètre géographique des secteurs
    rattachements = DB.session.execute(
        select(TUgAgricole.nom_ug_agricole, TDeclarationAgricole.id_commune)
        .join(
            TDeclarationAgricole,
            TDeclarationAgricole.id_ug_agricole == TUgAgricole.id_ug_agricole,
        )
        .where(TUgAgricole.in_oeasc, TDeclarationAgricole.id_commune.isnot(None))
        .distinct()
    ).all()
    secteurs = {}
    for nom_ug, id_commune in rattachements:
        secteurs.setdefault(nom_ug, []).append(id_commune)
    for nom_secteur, id_commune in _communes_sans_declaration_par_secteur():
        nom_ug = UG_PAR_SECTEUR_GEO.get(nom_secteur)
        if nom_ug:
            secteurs.setdefault(nom_ug, []).append(id_commune)
    return {
        "secteurs": [{"nom": nom, "communes": ids} for nom, ids in secteurs.items()],
        "communes": [{"id": r[0], "nom": r[1], "departement": r[2]} for r in communes],
        "types_culture": [{"id": r[0], "nom": r[1]} for r in types_culture],
        "especes": [{"id": r[0], "nom": r[1]} for r in especes],
    }


def _communes_sans_declaration_par_secteur():
    """(secteur géographique, id de commune) pour les communes sans aucune
    déclaration rattachée à une unité de gestion. Un point intérieur de la commune
    suffit : ces communes sont entièrement dans un secteur ou entièrement dehors."""
    return DB.session.execute(text("""
            SELECT s.area_name, c.id
            FROM ref_geo.communes_aoa c
            JOIN ref_geo.l_areas s
              ON s.enable AND ST_Intersects(s.geom, ST_PointOnSurface(c.geom))
            JOIN ref_geo.bib_areas_types t ON t.id_type = s.id_type
            WHERE t.type_code = 'OEASC_SECTEUR'
              AND NOT EXISTS (
                SELECT 1
                FROM oeasc_agricole.t_declaration_agricole d
                WHERE d.id_commune = c.id AND d.id_ug_agricole IS NOT NULL
              )
            """)).all()


def get_saison(id_saison):
    return DB.session.get(TSaisonAgricole, id_saison)


def get_bilan_saisons(communes=None, types_culture=None, especes=None):
    """Indicateurs par saison, de la plus ancienne à la plus récente.
    Toutes les saisons sont renvoyées, à 0 si aucune déclaration ne passe le filtre
    (la liste sert aussi aux sélecteurs de saison de la page).
    `communes`, `types_culture`, `especes` : filtres optionnels (voir `_filtre_declarations`)."""
    D = TDeclarationAgricole
    rows = DB.session.execute(
        select(
            TSaisonAgricole.id_saison,
            TSaisonAgricole.nom_saison,
            TSaisonAgricole.date_debut,
            TSaisonAgricole.current,
            func.count(D.id_declaration),
            func.count(distinct(D.numero_dossier)),
            func.coalesce(func.sum(D.montant_total_paye), 0),
            _surface_ha(D.surface_detruite),
            _surface_ha(D.surface_ressemis),
            func.coalesce(func.sum(D.volume_detruit), 0),
        )
        .outerjoin(
            D,
            and_(
                D.id_saison == TSaisonAgricole.id_saison,
                _filtre_declarations(communes, types_culture, especes),
            ),
        )
        .group_by(TSaisonAgricole.id_saison)
        .order_by(TSaisonAgricole.date_debut, TSaisonAgricole.nom_saison)
    ).all()
    return [
        {
            "id_saison": r[0],
            "nom_saison": r[1],
            "annee_debut": r[2].year if r[2] else None,
            "current": bool(r[3]),
            "nb_declarations": r[4],
            "nb_dossiers": r[5],
            "montant_total": float(r[6]),
            "surface_detruite": float(r[7]),
            "surface_ressemis": float(r[8]),
            "volume_detruit": float(r[9]),
        }
        for r in rows
    ]


def get_bilan_cultures(
    id_saison=None,
    communes=None,
    types_culture=None,
    especes=None,
):
    """Indicateurs par culture pour une saison, avec le type de culture de
    chacune (le regroupement par type est fait par l'appelant).
    Sans `id_saison`, les indicateurs sont cumulés sur toutes les saisons."""
    D = TDeclarationAgricole
    nom_culture = func.coalesce(TCulture.nom_culture, "Non renseignée")
    nom_type_culture = func.coalesce(TTypeCulture.nom_type_culture, "Non renseigné")
    query = (
        select(
            nom_culture,
            func.count(D.id_declaration),
            func.coalesce(func.sum(D.montant_total_paye), 0),
            _surface_ha(D.surface_detruite),
            nom_type_culture,
        )
        .outerjoin(TCulture, TCulture.id_culture == D.id_culture)
        .outerjoin(
            TTypeCulture, TTypeCulture.id_type_culture == TCulture.id_type_culture
        )
        .where(_filtre_declarations(communes, types_culture, especes))
        .group_by(nom_culture, nom_type_culture)
        .order_by(func.count(D.id_declaration).desc(), nom_culture)
    )
    if id_saison is not None:
        query = query.where(D.id_saison == id_saison)
    rows = DB.session.execute(query).all()
    return [
        {
            "nom_culture": r[0],
            "nom_type_culture": r[4],
            "nb_declarations": r[1],
            "montant_total": float(r[2]),
            "surface_detruite": float(r[3]),
        }
        for r in rows
    ]


def get_contours_ug_geojson(uniquement_oeasc=True):
    """FeatureCollection des contours des unités de gestion agricoles (« secteurs »).
    Une unité n'a pas de géométrie propre : son contour est l'union des communes
    où elle a des déclarations (géométries Lambert-93, simplifiées puis en WGS84)."""
    rows = DB.session.execute(
        text("""
            SELECT
                u.id_ug_agricole,
                u.nom_ug_agricole,
                ST_AsGeoJSON(
                    ST_Transform(
                        ST_SimplifyPreserveTopology(ST_Union(c.geom), :tolerance), 4326
                    ),
                    5
                )
            FROM oeasc_agricole.t_ug_agricole u
            JOIN (
                SELECT DISTINCT id_ug_agricole, id_commune
                FROM oeasc_agricole.t_declaration_agricole
            ) d ON d.id_ug_agricole = u.id_ug_agricole
            JOIN ref_geo.communes_aoa c ON c.id = d.id_commune
            WHERE NOT :uniquement_oeasc OR u.in_oeasc
            GROUP BY u.id_ug_agricole, u.nom_ug_agricole
            ORDER BY u.nom_ug_agricole
            """),
        {
            "uniquement_oeasc": bool(uniquement_oeasc),
            "tolerance": TOLERANCE_SIMPLIFICATION,
        },
    ).all()
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "id": r[0],
                "properties": {"nom": r[1]},
                "geometry": json.loads(r[2]),
            }
            for r in rows
        ],
    }


def get_bilan_communes_geojson(id_saison=None, types_culture=None, especes=None):
    """FeatureCollection des communes de la zone OEASC avec, pour la saison :
    surface détruite (ha), montant total indemnisé et nombre de dossiers.
    Sans `id_saison`, les indicateurs sont cumulés sur toutes les saisons.
    Les communes sans déclaration sont présentes avec des valeurs à 0.

    `communes_aoa` déborde du périmètre OEASC : les communes hors périmètre ne
    sont pas renvoyées. Faute de données, elles apparaîtraient à tort comme sans
    dégât.

    Les géométries de `communes_aoa` sont en Lambert-93 (EPSG:2154) : elles sont
    simplifiées puis transformées en WGS84 pour Leaflet.
    """
    rows = DB.session.execute(
        text("""
            SELECT
                c.id,
                c.insee_com,
                c.nom,
                COALESCE(b.surface_detruite, 0),
                COALESCE(b.montant_total, 0),
                COALESCE(b.nb_dossiers, 0),
                COALESCE(b.nb_declarations, 0),
                COALESCE(b.surface_ressemis, 0),
                COALESCE(b.volume_detruit, 0),
                ST_AsGeoJSON(
                    ST_Transform(
                        ST_SimplifyPreserveTopology(c.geom, :tolerance), 4326
                    ),
                    5
                )
            FROM ref_geo.communes_aoa c
            LEFT JOIN (
                SELECT
                    id_commune,
                    SUM(surface_detruite) FILTER (
                        WHERE lower(unit_quantite_detruite) = 'ha'
                    ) AS surface_detruite,
                    SUM(surface_ressemis) FILTER (
                        WHERE lower(unit_quantite_detruite) = 'ha'
                    ) AS surface_ressemis,
                    SUM(volume_detruit) AS volume_detruit,
                    SUM(montant_total_paye) AS montant_total,
                    COUNT(DISTINCT numero_dossier) AS nb_dossiers,
                    COUNT(*) AS nb_declarations
                FROM oeasc_agricole.t_declaration_agricole
                WHERE (CAST(:id_saison AS integer) IS NULL OR id_saison = :id_saison)
                  AND (
                    CAST(:types_culture AS integer[]) IS NULL
                    OR id_culture IN (
                        SELECT id_culture
                        FROM oeasc_agricole.t_cultures
                        WHERE id_type_culture = ANY(CAST(:types_culture AS integer[]))
                    )
                  )
                  AND (
                    CAST(:especes AS integer[]) IS NULL
                    OR id_espece = ANY(CAST(:especes AS integer[]))
                  )
                GROUP BY id_commune
            ) b ON b.id_commune = c.id
            WHERE EXISTS (
                SELECT 1
                FROM ref_geo.l_areas p
                JOIN ref_geo.bib_areas_types t ON t.id_type = p.id_type
                WHERE t.type_code = 'OEASC_PERIMETRE'
                  AND p.enable
                  AND ST_Area(ST_Intersection(c.geom, p.geom))
                      > :part_min * ST_Area(c.geom)
              )
            ORDER BY c.nom
            """),
        {
            "id_saison": id_saison,
            "types_culture": types_culture,
            "especes": especes,
            "tolerance": TOLERANCE_SIMPLIFICATION,
            "part_min": PART_MIN_DANS_OEASC,
        },
    ).all()
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "id": r[0],
                "properties": {
                    "insee_com": r[1],
                    "nom": r[2],
                    "surface_detruite": float(r[3]),
                    "montant_total": float(r[4]),
                    "nb_dossiers": r[5],
                    "nb_declarations": r[6],
                    "surface_ressemis": float(r[7]),
                    "volume_detruit": float(r[8]),
                },
                "geometry": json.loads(r[9]) if r[9] else None,
            }
            for r in rows
        ],
    }
