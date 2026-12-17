"""
liste des api pour les declarations
"""

from datetime import date, datetime, timedelta
import time
from flask import Blueprint, request, current_app, session, Response, abort
from oeasc.utils.current_user import get_current_user
from flask.helpers import send_from_directory
import json
import requests  # proxy des tuiles cartographiques (voir route tiles)
from pathlib import Path
import geopandas as gpd  # pour l'export en gpkg
from shapely import wkb, wkt  # pour l'export en gpkg (verification de la géométrie)
import pandas as pd  # pour l'export en csv
from utils_flask_sqla.response import json_resp
from sqlalchemy import delete
from oeasc.utils.apiResponse import ApiResponse

from ..declaration.mail import (
    send_mail_validation_declaration,
    send_mail_alerte_renouvellement_declaration,
    send_mail_echec_renouvellement_declaration,
    send_mail_actualisation_declaration,
    send_mail_alerte_cloture_declaration,
)


from ..nomenclature import get_nomenclature_from_id
from .repository import (
    get_user,
    get_fiche_declaration,
    get_liste_declarations,
    create_or_update_declaration,
    get_foret_from_code,
    hide_proprietaire,
    get_form_declaration,
    check_token_renouvellement_declaration,
    get_variables_declaration,
    get_label_statut_declaration,
    statut_selon_validation,
)
from ..user.utils import check_auth_redirect_login
from oeasc.modules.oeasc.user.droits import ADMIN, ANIMATEUR, CONNECTE
from .relances import (
    get_liste_relances,
    get_relances_auto_actives,
    set_relances_auto_actives,
)

from .all_stmt import (
    get_stmt_for_declarations_export,
    stmt_one_declaration_a_renouveler,
    stmt_change_statut_declaration,
    get_stmt_all_areas_declaration,
    get_stmt_for_resultats_degats,
)
from .models import TDeclaration
from ..declaration.schema import TForetSchema
from oeasc.ref_geo_oeasc.schema import LAreasSchema, VMAreasSimplesSchema

from oeasc.utils.env import db as DB

bp = Blueprint("declaration_api", __name__)


def get_config():
    return current_app.config


######################################################################################
#################   RECUPÉRATION DE DONNÉES (GET)     ################################
######################################################################################


# Cette route permet de récupérer les informations de la forêt à partir de son code.
# Elle est utilisée lorsqu'on souhaite afficher ou utiliser les données d'une forêt spécifique,
# ainsi que celles de son propriétaire. Elle cache le nom du propriétaire si celui-ci est privé.
@bp.route("foret_from_code/<string:code_foret>", methods=["GET"])
@check_auth_redirect_login(CONNECTE)
def api_get_foret_from_code(code_foret):
    foret, _ = get_foret_from_code(code_foret)

    if foret is None:
        return {"error": f"Forêt '{code_foret}' introuvable"}, 404

    foret_dict = TForetSchema().dump(foret)

    # Renommage des champs propriétaire vers les noms attendus par le frontend
    foret_dict["telephone"] = foret_dict.pop("tel_proprietaire", None)
    foret_dict["email"] = foret_dict.pop("email_proprietaire", None)
    foret_dict["adresse"] = foret_dict.pop("adresse_proprietaire", None)
    foret_dict["s_commune_proprietaire"] = foret_dict.pop("commune_proprietaire", None)
    foret_dict["s_code_postal"] = foret_dict.pop("cp_proprietaire", None)

    if foret.id_nomenclature_proprietaire_type:
        nomenclature = get_nomenclature_from_id(foret.id_nomenclature_proprietaire_type)
        if nomenclature and nomenclature["cd_nomenclature"] == "PT_PRI":
            hide_proprietaire(foret_dict)

    return foret_dict


# Cette route permet de récupérer une déclaration complète, incluant les données de la forêt, du propriétaire,
# ainsi que toutes les zones ("areas") associées à la forêt et à la déclaration.
# Elle est utilisée notamment pour l'affichage détaillé d'une déclaration, par exemple dans le composant "voir_declaration.vue".
@bp.route("declaration", methods=["GET"])
# @bp.route("declaration", methods=["GET"], defaults={"id_declaration": None})
@check_auth_redirect_login(
    CONNECTE
)  # Vérifie que l'utilisateur est authentifié (niveau 1 minimum)
# @json_resp_accept_empty_list  # Retourne une liste vide si aucune déclaration n'est trouvée
def api_get_declaration():
    """
    Récupère une déclaration complète avec toutes les informations nécessaires à l'affichage détaillé.
    Utilisée pour consulter ou afficher une déclaration avec ses zones géographiques.
    """
    id_declaration = request.args.get("id", type=int)
    # Une déclaration existante n'est consultable que si les droits de l'utilisateur le permettent
    if id_declaration and not acces_declaration_autorise(id_declaration):
        return reponse_acces_refuse()
    apiResponse = get_form_declaration(id_declaration=id_declaration, session=session)
    # Retourne le dictionnaire de la déclaration complète au format JSON
    return apiResponse.response_to_frontend()


@bp.route("voir_declaration/<int:id_declaration>", methods=["GET"])
@check_auth_redirect_login(CONNECTE)
@json_resp
def route_declaration(id_declaration):
    """
    Retourne la declaration d'id id_declaration
    utilisée pour la page "voir_declaration.vue" qui donne les informations détaillées et les géométries.
    """
    # Vérifie la présence d'un utilisateur dans la session et récupère l'objet utilisateur

    # Pas de fiche (même vide) pour une déclaration hors des droits de l'utilisateur
    if not acces_declaration_autorise(id_declaration):
        message = "Vous n'avez pas les droits sur cette déclaration."
        return {"success": False, "message": message}, 403

    response = get_fiche_declaration(id_declaration=id_declaration, session=session)

    if response.success == False:
        return None

    return response.data


# pas d'authentification check_auth ici car on passe par un token
@bp.route("declaration_renouvellement", methods=["GET"])
# @json_resp_accept_empty_list
def api_get_declaration_renouvellement():
    """
    Récupère une déclaration complète pour le renouvellement, incluant les données de la forêt, du propriétaire,
    ainsi que toutes les zones ("areas") associées à la forêt et à la déclaration.
    Utilisée notamment pour l'affichage détaillé d'une déclaration lors du renouvellement, par exemple dans le composant "voir_declaration.vue".
    La sécurité de cette route est assurée par la vérification du token de renouvellement et de sa date d'expiration dans la fonction check_token_declaration.
    """
    id_declaration = request.args.get("id", type=int)
    token = request.args.get("token", type=str)

    response = check_token_renouvellement_declaration(id_declaration, token)
    if response.success == False:
        print(
            "Token de renouvellement invalide ou expiré. Accès refusé à la déclaration pour le renouvellement."
        )
        return response.response_to_frontend()
    else:

        # Création d'un utilisateur provisoire en session
        session["temp_user"] = {
            "token": token,
            "id_verification": id_declaration,
            "mode": "renouvellement_declaration",
        }

    response = get_form_declaration(id_declaration=id_declaration, session=session)

    # Retourne le dictionnaire de la déclaration complète au format JSON
    # response.data = declaration_dict
    return response.response_to_frontend()


@bp.route("all_areas_declaration", methods=["GET"])
@json_resp
def all_areas_declaration():
    """
    Retourne toutes les aires concernant une déclaration.
    Utilisée pour afficher la carte dans voir déclaration.
    """

    id_declaration = request.args.get("id", type=int)
    str_list_id_types = request.args.get("list_id_types", type=str)
    list_id_types = (
        [int(x) for x in str_list_id_types.split(",")] if str_list_id_types else []
    )
    stmt = get_stmt_all_areas_declaration(id_declaration, list_id_types)

    data = DB.session.execute(stmt).scalars().all()
    geojson_areas = VMAreasSimplesSchema(
        many=True, as_geojson=True, include_geom=True
    ).dump(data)

    return geojson_areas


# ---------------------------------------------------------------------------
# Proxy des tuiles cartographiques (fond IGN Cartes / Scan25)
# ---------------------------------------------------------------------------
# Les cartes de la fiche déclaration (voir_declaration.vue / map_declaration_simple.vue)
# récupèrent leur fond de carte via cette route au lieu d'appeler directement
# le Géoportail IGN depuis le navigateur. Intérêts :
#   - le poste client n'a plus besoin d'atteindre wxs.ign.fr (réseaux
#     d'administration filtrants, antivirus qui casse le HTTPS/CORS...) : il ne
#     contacte que le backend de l'application. Corrige les "cartes grises".
#   - le backend maîtrise les en-têtes CORS (via flask-cors) : l'export PDF peut
#     donc capturer les tuiles avec html2canvas sans canvas "tainted".
# Un cache disque (data/cache/tile/) évite de retélécharger les tuiles.
# Service Géoplateforme IGN (data.geopf.fr), successeur de l'ancien wxs.ign.fr
# (décommissionné). Couche "Plan IGN" (GEOGRAPHICALGRIDSYSTEMS.PLANIGNV2) :
# fond topographique multi-échelles en accès libre, sans clé d'API, qui a
# remplacé l'ancienne couche GEOGRAPHICALGRIDSYSTEMS.MAPS (Cartes/Scan25).


def _tile_cache_dir():
    root = current_app.config.get("ROOT_DIR")
    base = Path(root) if root else Path(current_app.root_path).parent.parent
    # sous-dossier par fournisseur/couche : évite de resservir une tuile en cache
    # d'un ancien fournisseur (ex. OSM) si celui-ci change un jour, sans purge manuelle
    return base / "data" / "cache" / "tile" / current_app.config["TILE_CACHE_DIR_NAME"]


@bp.route("tiles/v2/<int:z>/<int:x>/<int:y>.png", methods=["GET"])
def proxy_tile(z, x, y):
    """Relaie une tuile IGN (Plan IGN / Cartes), avec cache disque.

    Le préfixe `v2/` (fournisseur IGN, ex-OSM) fait partie de l'URL pour que le
    changement de fournisseur invalide aussi le cache HTTP des navigateurs clients
    (Cache-Control: max-age=7 jours ci-dessous) : sans ça, les tuiles OSM déjà en
    cache navigateur continueraient d'être servies pendant 7 jours après le
    déploiement, sans repasser par le serveur. À incrémenter si le fournisseur
    change à nouveau.
    """
    # garde-fous : bornes valides du schéma de tuilage web mercator
    if not (0 <= z <= 19) or not (0 <= x < 2**z) or not (0 <= y < 2**z):
        abort(404)

    tile_path = _tile_cache_dir() / str(z) / str(x) / f"{y}.png"

    tile_max_age = current_app.config["TILE_CACHE_MAX_AGE"]

    def _send(content, max_age=tile_max_age):
        return Response(
            content,
            content_type="image/png",
            headers={"Cache-Control": f"public, max-age={max_age}"},
        )

    # 1. cache frais -> on sert directement
    try:
        if (
            tile_path.is_file()
            and (time.time() - tile_path.stat().st_mtime) < tile_max_age
        ):
            return _send(tile_path.read_bytes())
    except OSError:
        pass

    # 2. téléchargement depuis le Géoportail IGN
    try:
        resp = requests.get(
            current_app.config["TILE_UPSTREAM_URL"].format(z=z, x=x, y=y),
            headers={"User-Agent": current_app.config["TILE_USER_AGENT"]},
            timeout=current_app.config["TILE_TIMEOUT"],
        )
        resp.raise_for_status()
        content = resp.content
    except requests.RequestException:
        # 3. IGN injoignable : on sert la version périmée si on l'a
        try:
            if tile_path.is_file():
                return _send(tile_path.read_bytes(), max_age=3600)
        except OSError:
            pass
        abort(502)

    # écriture atomique dans le cache
    try:
        tile_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = tile_path.with_name(f"{y}.png.{time.monotonic_ns()}.tmp")
        tmp_path.write_bytes(content)
        tmp_path.replace(tile_path)
    except OSError as e:
        current_app.logger.warning("Cache tuile non écrit (%s) : %s", tile_path, e)

    return _send(content)


@bp.route("check_token_declaration", methods=["GET"])
@json_resp
def check_token_declaration():
    """
    Vérifie la validité d'un token de déclaration.
    Utilisée pour sécuriser l'accès à certaines fonctionnalités liées aux déclarations,
    par exemple lors de la consultation ou de la modification d'une déclaration spécifique.
    """

    # Récupère le token de déclaration depuis les paramètres de la requête
    token = request.args.get("token")
    if not token:
        return {"valid": False, "error": "Token manquant dans la requête"}, 400
    id_declaration = request.args.get("id")
    if not id_declaration:
        return {
            "valid": False,
            "error": "ID de déclaration manquant dans la requête",
        }, 400

    stmt = stmt_one_declaration_a_renouveler(id_declaration)
    result = DB.session.execute(stmt).fetchone()
    if not result:
        return {"valid": False, "error": "Déclaration non trouvée"}, 404

    # Normalize row access to a mapping/dict for safety across SQLAlchemy versions
    row = result._mapping if hasattr(result, "_mapping") else dict(result)
    token_renouvellement = row.get("token_renouvellement")
    date_fin_token = row.get("date_fin_token")

    if token_renouvellement is None:
        return {
            "valid": False,
            "error": "Cette déclaration n'a pas de token de renouvellement",
        }, 404
    if date_fin_token is None:
        return {
            "valid": False,
            "error": "Cette déclaration n'a pas de date de fin de token",
        }, 404

    now = datetime.now()
    # If date_fin_token is a date (not datetime), convert to datetime for a proper comparison
    if isinstance(date_fin_token, date) and not isinstance(date_fin_token, datetime):
        date_fin_token = datetime.combine(date_fin_token, datetime.max.time())

    if now > date_fin_token:
        return {"valid": False, "error": "Le lien a expiré"}, 404

    if token != token_renouvellement:
        return {"valid": False, "error": "Token invalide"}, 404
    else:
        return {"valid": True, "message": "Token valide"}, 200


@bp.route("degats", methods=["GET"])
@json_resp
def degats():
    """
    Retourne les dégats pour la page 'résultats de suivis'-> alertes signaléés.
    Est appelé dans une page dynamique des résultats
    """
    # on fait le .where ici et non dans all_stmt pour éviter une boucle d'import circulaire avec
    # les variables de déclaration.
    variables_declarations = get_variables_declaration()
    stmt = get_stmt_for_resultats_degats()
    stmt = stmt.where(
        TDeclaration.statut == variables_declarations["STATUT_DECLARATION"]["Active"]
    )
    result = DB.session.execute(stmt).mappings().all()
    if not result:
        return []
    data = [dict(row) for row in result]

    return data


@bp.route("declarations", methods=["GET"])
@check_auth_redirect_login(CONNECTE)
@json_resp
def declarations():
    """
    Liste des déclarations pour la page "alertes signalées". Utilise une vue PostgreSQL qui transforme les données
    en interne pour être directement affichées.
    Retourne aussi beaucoup de données uniquement intégrées dans l'export.
    Réservé aux utilisateurs connectés (droit >= 1). Ne retourne que les déclarations auxquelles
    l'utilisateur a accès selon ses droits (voir get_filtres_droits_declarations).
    """

    # Vérifie la présence d'un utilisateur dans la session et récupère l'objet utilisateur
    id_role = get_current_user().get("id_role")
    user = get_user(id_role) if id_role else None

    # Retourne la liste des déclarations accessibles à cet utilisateur
    return get_liste_declarations(user=user)


##############################################################################################
################## MODIIFICATION / CREATION DECLARATION  #####################################
###############################################################################################


def acces_declaration_autorise(id_declaration):
    """
    Vérifie que le demandeur a le droit d'agir sur la déclaration id_declaration :
    - utilisateur connecté : la déclaration doit figurer parmi celles que ses droits lui
      permettent de voir (les siennes, celles de son organisme, toutes pour droit >= 5)
    - utilisateur temporaire (lien de renouvellement) : le token en session doit avoir été
      émis pour cette même déclaration (le décorateur ne valide que le token de la session)
    """
    if not id_declaration:
        return False
    user = get_current_user()
    if user:
        # L'utilisateur en session peut ne pas contenir l'organisme : on recharge depuis la base
        user_db = get_user(user.get("id_role")) if user.get("id_role") else None
        return bool(
            get_liste_declarations(user=user_db or user, id_declaration=id_declaration)
        )
    temp_user = session.get("temp_user") or {}
    return temp_user.get("mode") == "renouvellement_declaration" and str(
        temp_user.get("id_verification")
    ) == str(id_declaration)


def reponse_acces_refuse(message="Vous n'avez pas les droits sur cette déclaration."):
    response = ApiResponse(log_file="declarations.log", session=session)
    response.add_error(user_message=message, system_error=message, status_code=403)
    return response.response_to_frontend()


def clean_declaration_data(declaration_data):
    """
    Nettoie la déclaration avant l'enregistrement en base de données.
    en retirant les champs liés au pâturage, à la protection ou à la maturité du peuplement dans certains cas particuliers
    """
    if not declaration_data:
        return

    # si il n'y a pas de presence de paturage, on s'assure de retirer les champs liés au pâturage qui auraient pu être remplis
    if declaration_data.get("b_peuplement_paturage_presence") is False:
        declaration_data["nomenclatures_peuplement_paturage_type"] = []
        declaration_data["id_nomenclature_peuplement_paturage_statut"] = None
        declaration_data["id_nomenclature_peuplement_paturage_frequence"] = None
        declaration_data["nomenclatures_peuplement_paturage_saison"] = []

    # si il n'y a pas de protection, on s'assure de retirer les champs liés à la protection qui auraient pu être remplis
    if declaration_data.get("b_peuplement_protection_existence") is False:
        declaration_data["nomenclatures_peuplement_protection_type"] = []

    # si le type de peuplement est "futaie irrégulière", on retire les champs liés à la maturité du peuplement
    if declaration_data.get("id_nomenclature_peuplement_type") == 525:
        declaration_data["nomenclatures_peuplement_maturite"] = []

    return declaration_data


# Cette route permet de modifier une déclaration existante via une requête PATCH.
# Elle est utilisée lorsqu'un utilisateur souhaite mettre à jour les informations d'une déclaration
# déjà enregistrée dans la base de données, par exemple pour corriger une erreur ou ajouter des précisions.
@bp.route("declaration", methods=["PATCH"])
@check_auth_redirect_login(
    CONNECTE
)  # Vérifie que l'utilisateur est authentifié (niveau 1 minimum)
# @json_resp  # Retourne la réponse au format JSON
def api_patch_declaration():
    """
    Met à jour une déclaration existante.
    Utilisée lors de la modification d'une déclaration par un utilisateur autorisé.
    """

    # Récupère les données envoyées dans la requête PATCH (au format JSON)
    post_data = request.get_json()

    post_data = clean_declaration_data(post_data)

    id_declaration = post_data.get("id_declaration") if post_data else None
    if not id_declaration:
        response = ApiResponse(log_file="declarations.log", session=session)
        response.add_error(
            user_message="ID de déclaration manquant pour la modification",
            system_error="PATCH declaration sans id_declaration",
            status_code=200,
        )
        return response.response_to_frontend()

    # Le demandeur doit avoir des droits sur cette déclaration
    if not acces_declaration_autorise(id_declaration):
        return reponse_acces_refuse()

    # Une déclaration dont la date de validité est dépassée ne peut être modifiée que par un
    # admin (droit >= 4). Les autres utilisateurs doivent la renouveler ou la clôturer.
    if id_declaration:
        declaration_existante = DB.session.get(TDeclaration, id_declaration)
        date_fin = declaration_existante.date_fin if declaration_existante else None
        if isinstance(date_fin, datetime):
            date_fin = date_fin.date()
        current_user = get_current_user()
        niveau = (
            current_user.get("max_level_profil", current_user.get("id_droit_max")) or 0
        )
        if date_fin and date_fin < date.today() and niveau < ADMIN:
            response = ApiResponse(log_file="declarations.log", session=session)
            response.add_error(
                system_error=f"Modification refusée de la déclaration {id_declaration} : date de validité dépassée",
                user_message="La date de validité de cette déclaration est dépassée : vous ne pouvez plus la modifier, seulement la renouveler ou la clôturer.",
                status_code=403,
            )
            return response.response_to_frontend()

    # Appelle la fonction qui crée ou met à jour la déclaration dans la base de données
    # Ici, on suppose que l'identifiant de la déclaration existe déjà dans post_data
    result_declaration, response = create_or_update_declaration(post_data)
    # Envoie un mail de notification pour informer de la modification de la déclaration
    # (le second paramètre "False" indique qu'il ne s'agit pas d'une création mais d'une modification).
    # On n'envoie le mail que si l'enregistrement a réussi, et un échec d'envoi de mail
    # ne doit pas faire échouer la requête (la déclaration est déjà enregistrée).
    if getattr(response, "success", True):
        try:
            send_mail_validation_declaration(result_declaration, False)
        except Exception as e:
            current_app.logger.exception(
                "Erreur lors de l'envoi du mail de modification de déclaration : %s", e
            )
    # Retourne le résultat de la modification au format JSON
    response.data = result_declaration
    return response.response_to_frontend()


# Cette route permet de créer une nouvelle déclaration de dégât en forêt via une requête POST.
# Elle est utilisée lorsqu'un utilisateur souhaite enregistrer une nouvelle déclaration dans la base de données.
# Typiquement, cette route est appelée lors de la soumission d'un formulaire de déclaration par un utilisateur.
@bp.route("declaration", methods=["POST"])
@check_auth_redirect_login(
    CONNECTE
)  # Vérifie que l'utilisateur est authentifié (niveau 1 minimum)
# @json_resp  # Retourne la réponse au format JSON
def api_post_declaration():
    """
    Crée une nouvelle déclaration de dégât en forêt.
    Utilisée lors de la soumission d'une déclaration par un utilisateur.
    """

    # Récupère les données envoyées dans la requête POST (au format JSON)
    post_data = request.get_json()
    post_data = clean_declaration_data(post_data)
    # Détermine s'il s'agit d'une création (True si aucun id_declaration n'est présent)
    b_create = not (post_data.get("id_declaration"))

    # Appelle la fonction qui crée ou met à jour la déclaration dans la base de données
    # Ici, on suppose que l'identifiant de la déclaration n'existe pas encore (création)
    post_data_arranged, response = create_or_update_declaration(post_data)

    # Envoie un mail de notification pour informer de la création de la déclaration.
    # On n'envoie le mail que si l'enregistrement a réussi, et un échec d'envoi de mail
    # ne doit pas faire échouer la requête (la déclaration est déjà enregistrée).
    if getattr(response, "success", True):
        try:
            send_mail_validation_declaration(post_data_arranged, b_create)
        except Exception as e:
            current_app.logger.exception(
                "Erreur lors de l'envoi du mail de création de déclaration : %s", e
            )

    # Retourne le résultat de la création au format JSON
    response.data = post_data_arranged
    return response.response_to_frontend()


# renouvellement de déclaration. Ne pas utilser check_auth_redirect_login car cette route est appelée via un lien de renouvellement qui peut être utilisé par des utilisateurs non connectés ou avec des droits limités. La sécurité de cette route est assurée par la vérification du token de renouvellement et de sa date d'expiration dans la fonction check_token_declaration.
@bp.route("duplicate_declaration", methods=["POST"])
# @json_resp
@check_auth_redirect_login(CONNECTE)
def duplicate_declaration():
    """
    Duplique une déclaration existante.
    Utilisée lorsqu'un utilisateur souhaite créer une nouvelle déclaration basée sur une déclaration existante.
    """

    apiResponse = ApiResponse(log_file="declarations.log", session=session)

    variables_declaration = get_variables_declaration()

    statut_declaration = variables_declaration.get("STATUT_DECLARATION")
    nb_jours_validite_declaration = variables_declaration.get(
        "NB_JOURS_VALIDITE_DECLARATION"
    )

    post_data = clean_declaration_data(request.get_json())
    id_declaration = post_data.get("id_declaration") if post_data else None
    if not id_declaration:
        apiResponse.add_error(
            user_message="ID de déclaration manquant",
            system_error="ID de déclaration manquant dans la requête",
            status_code=200,
        )
        return apiResponse.response_to_frontend()

    # Le token (ou les droits) doit concerner cette déclaration précise
    if not acces_declaration_autorise(id_declaration):
        return reponse_acces_refuse()

    # La déclaration d'origine doit exister et ne pas être déjà archivée (évite les doublons)
    declaration_originale = DB.session.get(TDeclaration, id_declaration)
    if declaration_originale is None:
        apiResponse.add_error(
            user_message="Déclaration à renouveler introuvable",
            system_error=f"Déclaration {id_declaration} inexistante",
            status_code=200,
        )
        return apiResponse.response_to_frontend()
    if declaration_originale.statut == statut_declaration.get("Archivée"):
        apiResponse.add_error(
            user_message="Cette déclaration est déjà archivée (probablement déjà renouvelée ou clôturée).",
            system_error=f"Déclaration {id_declaration} déjà archivée",
            status_code=200,
        )
        return apiResponse.response_to_frontend()
    post_data["id_declaration_originale"] = id_declaration
    post_data["id_declaration"] = None
    post_data["b_valid"] = False
    post_data["token_renouvellement"] = (
        None  # Le token de renouvellement doit être généré à nouveau pour la nouvelle déclaration
    )
    post_data["date_fin_token"] = (
        None  # La date de fin du token doit être réinitialisée pour la nouvelle déclaration
    )
    post_data["meta_create_date"] = str(
        datetime.now()
    )  # Met à jour la date de création pour la nouvelle déclaration
    post_data["meta_update_date"] = str(
        datetime.now()
    )  # Met à jour la date de mise à jour pour la nouvelle déclaration
    date_fin = datetime.now() + timedelta(days=nb_jours_validite_declaration or 1095)
    post_data["date_fin"] = date_fin.isoformat(
        sep=" ", timespec="seconds"
    )  # Met à jour la date de fin en fonction de la durée de validité définie dans les variables
    post_data["statut"] = statut_declaration.get(
        "Non validée"
    )  # Met à jour le statut de la déclaration renouvelée à "Active"

    # met la toutes les valeurs "id_declaration". "id_degat" et "id_degat_essence" à null dans post_data pour éviter les conflits avec la déclaration originale lors de la création de la nouvelle déclaration
    for degat in post_data.get("degats") or []:
        degat["id_declaration"] = None
        degat["id_degat"] = None

        # Si la clé 'degat_essences' existe, on retire les id_degat et id_degat_essence pour éviter les conflits lors de la création de la nouvelle déclaration
        if "degat_essences" in degat:
            for degat_essence in degat["degat_essences"]:
                if "id_degat" in degat_essence:
                    degat_essence["id_degat"] = None
                if "id_degat_essence" in degat_essence:
                    degat_essence["id_degat_essence"] = None

    _, response = create_or_update_declaration(post_data)

    if response.success == False:
        print(
            "Erreur lors de la création de la nouvelle déclaration pour le renouvellement. Envoi du mail d'échec de renouvellement."
        )
        print(f"  message : {response.message}")
        print(f"  system_error : {response.system_error}")
        send_mail_echec_renouvellement_declaration(
            {**post_data, "id_declaration": id_declaration}
        )
        return response.response_to_frontend()

    new_declaration = response.data
    id_new_declaration = new_declaration.get("id_declaration")

    new_declaration["id_declaration_originale"] = id_declaration
    # new_declaration["prenom_role"] = session["current_user"]["prenom_role"]
    # new_declaration["nom_role"] = session["current_user"]["nom_role"]
    url_declaration = (
        f"{get_config()['URL_FRONTEND']}#/declaration/voir_declaration/{id_declaration}"
    )
    new_declaration["url_declaration"] = url_declaration
    url_new_declaration = f"{get_config()['URL_FRONTEND']}#/declaration/voir_declaration/{new_declaration['id_declaration']}"
    new_declaration["url_new_declaration"] = url_new_declaration

    # archivage de la déclaration originale (séparé de l'envoi du mail :
    # une panne d'envoi ne doit pas être prise pour un échec d'archivage)
    try:
        stmt_update_statut = stmt_change_statut_declaration(
            id_declaration, statut_declaration.get("Archivée")
        )
        DB.session.execute(stmt_update_statut)
        DB.session.commit()
    except Exception as e:
        DB.session.rollback()
        # on supprime la nouvelle déclaration pour qu'un nouvel essai ne crée pas de doublon
        try:
            DB.session.execute(
                delete(TDeclaration).where(
                    TDeclaration.id_declaration == id_new_declaration
                )
            )
            DB.session.commit()
        except Exception:
            DB.session.rollback()
        response.add_error(
            user_message="Erreur lors de l'archivage de la déclaration originale",
            system_error=str(e),
            status_code=500,
        )
        send_mail_echec_renouvellement_declaration(new_declaration)
        return response.response_to_frontend()

    try:
        send_mail_alerte_renouvellement_declaration(new_declaration)
    except Exception as e:
        # la déclaration est renouvelée et archivée : on journalise seulement
        print(f"Erreur d'envoi du mail de renouvellement : {e}")

    # send_mail_validation_declaration(post_data_arranged, True)
    return response.response_to_frontend()


@bp.route("cloture_declaration", methods=["POST"])
@check_auth_redirect_login(CONNECTE)
def cloture_declaration():
    """
    Clôture une déclaration existante.
    Utilisée lorsqu'un utilisateur souhaite clôturer une déclaration.
    """
    import json
    from datetime import timedelta
    from sqlalchemy import update
    from pathlib import Path

    variables_declaration = get_variables_declaration()
    statut_declaration = variables_declaration.get("STATUT_DECLARATION")

    post_data = request.get_json()

    id_declaration = post_data.get("id_declaration")
    token = post_data.get("token_renouvellement")

    if not acces_declaration_autorise(id_declaration):
        return reponse_acces_refuse()

    response = check_token_renouvellement_declaration(id_declaration, token)
    if response.success == False:
        return response.response_to_frontend()

    if not id_declaration:
        response.add_error(
            user_message="ID de déclaration manquant",
            system_error="ID de déclaration manquant dans la requête",
            status_code=200,
        )

        return response.response_to_frontend()

    try:

        stmt = (
            update(TDeclaration)
            .where(TDeclaration.id_declaration == id_declaration)
            .values(
                b_valid=True,
                statut=statut_declaration.get("Archivée"),
            )
        )
        DB.session.execute(stmt)
        DB.session.commit()
        response.message = "Déclaration clôturée avec succès"
        post_data["url_declaration"] = (
            f"{get_config()['URL_FRONTEND']}#/declaration/voir_declaration/{id_declaration}"
        )
        send_mail_alerte_cloture_declaration(post_data)
    except Exception as e:
        DB.session.rollback()
        response.add_error(
            user_message="Erreur lors de la clôture de la déclaration",
            system_error=str(e),
            status_code=500,
        )
        return response.response_to_frontend()

    return response.response_to_frontend()


@bp.route("delete_declaration/<int:id_declaration>", methods=["POST"])
@check_auth_redirect_login(ADMIN)
@json_resp
def delete_declaration(id_declaration):
    """
    Supprime une déclaration (id_déclaration) de la base de données.
    Non utilisé pour le moment.
    """

    # Création de la requête de suppression pour la déclaration d'id donné
    stmt = delete(TDeclaration).where(
        TDeclaration.id_declaration == id_declaration,
    )
    # Exécution de la requête sur la session de base de données
    DB.session.execute(stmt)
    # Validation de la suppression en base
    DB.session.commit()

    # Retourne "ok" pour confirmer la suppression
    return "ok"


@bp.route("validate_declaration", methods=["POST"])
@check_auth_redirect_login(ADMIN)
@json_resp
def validate_declaration():
    """
    Valide une déclaration (id_déclaration) en la mettant à jour dans la base de données.

    Utilisation :
    - Cette route est appelée lorsqu'un utilisateur authentifié (niveau d'accès 4 ou plus)
      souhaite valider une déclaration spécifique identifiée par son id.
    Elle est utilisée principalement dans le tableau des listes de déclarations.
    """
    data = request.get_json()

    id_declaration = data.get("id_declaration")
    b_valid = data.get("b_valid")
    if not id_declaration:
        return {"error": "ID de déclaration manquant"}, 400

    declaration = DB.session.get(TDeclaration, id_declaration)
    if declaration is None:
        return {"error": f"Déclaration {id_declaration} introuvable"}, 404

    # Le statut suit la validation sans écraser un statut d'archivage, de relance ou d'erreur
    declaration.statut = statut_selon_validation(declaration.statut, b_valid)
    declaration.b_valid = b_valid
    DB.session.commit()

    # statut renvoyé pour que le tableau des déclarations se mette à jour sans rechargement
    return {
        "id_declaration": id_declaration,
        "b_valid": declaration.b_valid,
        "statut": declaration.statut,
    }


@bp.route("send_mail_renouvellement", methods=["GET"])
@check_auth_redirect_login(ADMIN)  # comme le bouton de relance (réservé admin)
def send_mail():
    """
    Envoie un mail de renouvellement de déclaration.
    Utilisée lorsqu'un utilisateur souhaite recevoir un mail pour renouveler une déclaration avant son expiration.
    """
    response = ApiResponse(log_file="declarations.log", session=session)
    id_declaration = request.args.get("id_declaration", type=int)

    reponse_declaration = get_fiche_declaration(
        id_declaration=id_declaration, session=session
    )

    if reponse_declaration.success == False:
        print("Déclaration non trouvée. Envoi du mail de renouvellement impossible.")
        response.add_error(
            user_message="Déclaration non trouvée. Envoi du mail de renouvellement impossible.",
            system_error="Déclaration non trouvée pour l'envoi du mail de renouvellement",
            status_code=404,
        )
        return response.response_to_frontend()

    if reponse_declaration.data["b_valid"] == False:
        print(
            "La déclaration n'est pas encore validée. Envoi du mail de renouvellement impossible."
        )
        response.add_log(
            message="La déclaration n'est pas encore validée. Envoi du mail de renouvellement impossible.",
            level="ERROR",
        )
        return response.response_to_frontend()

    try:
        send_mail_actualisation_declaration(
            reponse_declaration.data, change_statut=False
        )
        response.message = "Mail de renouvellement envoyé avec succès"
    except Exception as e:
        response.add_error(
            user_message="Erreur lors de l'envoi du mail de renouvellement",
            system_error=str(e),
            status_code=500,
        )

    return response.response_to_frontend()


##################################################################################
###################    RELANCES AUTOMATIQUES  ####################################
##################################################################################


@bp.route("relances_auto", methods=["GET"])
@check_auth_redirect_login(ANIMATEUR)
@json_resp
def api_get_relances_auto():
    """Page d'administration « Relances automatiques » : état de l'interrupteur
    et liste des déclarations relancées automatiquement."""
    return {
        "actif": get_relances_auto_actives(),
        "relances": get_liste_relances(),
    }


@bp.route("relances_auto/actif", methods=["POST"])
@check_auth_redirect_login(ANIMATEUR)
def api_post_relances_auto_actif():
    """Active ou désactive les relances automatiques. Corps : {"actif": true|false}."""
    response = ApiResponse(log_file="declarations.log", session=session)
    post_data = request.get_json(silent=True) or {}
    actif = post_data.get("actif")
    if not isinstance(actif, bool):
        response.add_error(
            user_message="Paramètre 'actif' manquant ou invalide",
            system_error="relances_auto/actif : 'actif' doit être un booléen",
            status_code=400,
        )
        return response.response_to_frontend()
    try:
        response.data = {"actif": set_relances_auto_actives(actif)}
    except Exception as e:
        DB.session.rollback()
        response.add_error(
            user_message="Erreur lors de la modification du paramètre",
            system_error=str(e),
            status_code=500,
        )
    return response.response_to_frontend()


##################################################################################
###################    EXPORT CSV / SHAPE  ########################################
###################################################################################


def get_file_name(type_out):
    """
    Génère le nom de fichier pour l'export des déclarations.

    Utilisation :
    - Cette fonction est utilisée lors de l'export des déclarations au format CSV ou SHAPE,
      notamment dans les routes 'declarations_csv' et 'declarations_shape'.

    Arguments :
    - type_out (str) : Type de déclaration à exporter. Peut être 'degat' pour les dégâts,
      ou tout autre valeur pour les alertes.

    Retour :
    - (str) : Nom du fichier généré, par exemple 'export_degats_12-06-2024' ou 'export_alertes_12-06-2024'.
    """
    file_name = "export_"
    if type_out == "degat":
        # Si le type est 'degat', on ajoute 'degats_' au nom du fichier
        file_name += "degats_"
    else:
        # Sinon, on considère qu'il s'agit d'alertes
        file_name += "alertes_"

    # Ajoute la date du jour au format JJ-MM-AAAA
    file_name += date.today().strftime("%d-%m-%Y")
    return file_name


@bp.route("export_liste_declarations", methods=["GET"])
@check_auth_redirect_login(CONNECTE)
def export_declarations():
    """
    Exporte les déclarations au format CSV ou GeoPackage selon les paramètres de la requête.
     - type_out : 'degat' pour les dégâts, 'declaration' pour les alertes (toutes les déclarations)
     - type_file : 'gpkg' pour GeoPackage, 'csv' pour CSV
     Utilise la fonction get_stmt_for_declarations_export pour récupérer les données à exporter selon le type de déclaration et le format de fichier souhaité.
     Les fichiers exportés sont stockés dans des répertoires spécifiques selon leur format, et sont ensuite envoyés en téléchargement à l'utilisateur.
    """

    # Récupère le type de déclaration à exporter depuis les paramètres de la requête
    type_out = request.args.get("type_out")  # 'degat', 'declaration'
    type_file = request.args.get("type_file")  # 'gpkg', 'csv'
    if type_file not in ["gpkg", "csv"]:
        return {"error": "type_file doit être 'gpkg' ou 'csv'"}, 400
    if type_out not in ["degat", "declaration"]:
        return {"error": "type_out doit être 'degat' ou 'declaration'"}, 400

    file_name = get_file_name(type_out)

    # Définition du répertoire où seront stockés les fichiers shapefile
    if type_file == "gpkg":
        dir_path = str(get_config()["ROOT_DIR"] / "static/shapefiles")
        output_filename = f"{dir_path}/{file_name}.gpkg"
    elif type_file == "csv":
        dir_path = str(get_config()["ROOT_DIR"] / "static/data")
        output_filename = f"{dir_path}/{file_name}.csv"

    # Crée le dossier de sortie s'il n'existe pas
    Path(dir_path).mkdir(parents=True, exist_ok=True)

    print(
        f"Export des déclarations : type_out={type_out}, type_file={type_file}, output_filename={output_filename}"
    )
    # Récupère les données à exporter selon l'utilisateur courant et le type d'export
    stmt_data = get_stmt_for_declarations_export(type_file=type_file, type_out=type_out)
    result_data = DB.session.execute(stmt_data)

    # Exécution de la requête
    rows = result_data.fetchall()
    keys = result_data.keys()

    if not rows:
        print("Aucun résultat trouvé.")
        return

    # Conversion en DataFrame
    df = pd.DataFrame(rows, columns=keys)

    # Type entier nullable pour éviter que la colonne soit convertie en float à cause des valeurs manquantes (ex: 123.0)
    df["id declaration origine"] = df["id declaration origine"].astype("Int64")

    # Remplace le code statut par son libellé (config/variables/declaration.json -> STATUT_DECLARATION)
    df["Statut"] = df["Statut"].apply(
        lambda code_statut: (
            get_label_statut_declaration(code_statut)
            if code_statut is not None
            else None
        )
    )

    if type_file == "gpkg":
        # Conversion de la colonne geom en géométrie Shapely
        # Selon le format de votre colonne geom (WKB ou WKT)

        # Si la géométrie est en WKB (format binaire)
        if isinstance(df["geom"].iloc[0], bytes):
            df["geometry"] = df["geom"].apply(lambda x: wkb.loads(x) if x else None)

        # Si la géométrie est en WKT (format texte)
        elif isinstance(df["geom"].iloc[0], str):
            df["geometry"] = df["geom"].apply(lambda x: wkt.loads(x) if x else None)

        # Si la géométrie est déjà un objet Shapely ou autre
        else:
            df["geometry"] = df["geom"].apply(
                lambda x: wkb.loads(str(x), hex=True) if x else None
            )

        # Suppression de la colonne geom originale
        df = df.drop(columns=["geom"])

        # Création du GeoDataFrame
        gdf = gpd.GeoDataFrame(df, geometry="geometry", crs="EPSG:4326")

        # Export en GeoPackage
        gdf.to_file(output_filename, layer="ma_couche", driver="GPKG")

    else:  # export en CSV
        df.to_csv(output_filename, index=False, encoding="utf-8-sig")

    return send_from_directory(
        dir_path, file_name + f".{type_file}", as_attachment=True
    )
