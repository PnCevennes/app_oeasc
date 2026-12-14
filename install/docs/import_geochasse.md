# Import des réalisations Geochasse (`/chasse/imports`)

Geochasse exporte des noms de colonnes décalés. **Avant chaque import**, corriger la ligne 1 à la main
(cellules de l'export du 2026-12-10) :

| Cellule | Nom | Contenu | Champ en base |
|---|---|---|---|
| BA1 | LONG CORNE G (ISARD) | dague gauche | `long_dagues_gauche` |
| BB1 | LONG CORNE D (ISARD) | dague droite | `long_dagues_droite` |
| BC1 | PARC_NOM_TIREUR | tireur | `auteur_tir_str` |
| BD1 | PARC_LIEU_DIT | lieu de tir | `lieu_tir_txt` |

**Effacer aussi le nom en AR1** : l'export y écrit `LONG CORNE D (ISARD)` (données : cornes des
mouflons, non importées), ce qui ferait un doublon avec BB1 et bloquerait l'import.

L'import est bloqué si (`mapping_entete`, `importation_csv.py`) :
- la dernière colonne n'a pas de nom, ou des lignes ont plus de champs que l'en-tête ;
- PARC_NOM_TIREUR ou PARC_LIEU_DIT ne contiennent que des nombres ;
- PARC_NOM_TIREUR, PARC_LIEU_DIT ou LONG CORNE G/D (ISARD) sont absentes ;
- un même nom désigne deux colonnes contenant des données (un doublon vide est ignoré).

## Colonnes à garder dans le CSV (même vides)

Ce sont les colonnes lues par l'import, surlignées dans l'exemple de la page :
`ID`, `NUMERO`, `ESPECE`, `AGE`, `SEXE`, `POIDS`, `PESEE`, `TYPE CHASSE`, `DATE`, `COMMUNE`,
`LON`, `LAT`, `COMMENTAIRE`, `LONG.MACHOIRE 1`, `LONG.MACHOIRE 2`, `NB CORS`,
`LONG CORNE G (ISARD)`, `LONG CORNE D (ISARD)`, `PARC_NOM_TIREUR`, `PARC_LIEU_DIT`.

Si la liste lue par `importation_csv.py` change, mettre à jour `COLONNES_UTILISEES`
(`imports-chasse.vue`) et cette liste.
