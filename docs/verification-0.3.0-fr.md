# BlendTogether 0.3.0 · Bilan des essais

Les essais ont été exécutés sous Windows x64, en arrière-plan avec Blender `-b --factory-startup`. La comparaison porte sur la version 0.2.0 et la version 0.3.0 alpha. Consultez le [guide français](fr.md) pour les réglages et les limites.

## Fluidité

Pendant un déplacement, l’extension relit les transformations des objets concernés. Elle évite de reparcourir les matériaux et les maillages inchangés à chaque échantillon. Des contrôles périodiques détectent aussi les changements que Blender ne signale pas. Les positions intermédiaires sont envoyées pendant le geste. Une annulation redonne aux autres artistes la transformation initiale.

L’intervalle par défaut passe de 200 à 40 millisecondes. Il reste réglable dans le panneau Together pendant une session. Un changement en attente de confirmation peut retarder le suivant. L’extension conserve alors le dernier état demandé.

### Mesures locales dans Blender 5.3.1

Le [script de mesure](../tests/bench_scene.py) utilise 253 objets avec 250 copies de maillage et 50 matériaux supplémentaires. Chaque paire d’essais exécute le même script sur l’ancienne version, puis sur la nouvelle. Le tableau donne la médiane des trois résultats obtenus pour chaque version, en millisecondes.

| Opération | 0.2.0 | 0.3.0 |
| --- | ---: | ---: |
| Déplacement avec évaluation de la scène et notifications de Blender | 29,73 | 0,32 |
| Préparation locale du déplacement seul | 24,36 | 0,12 |
| Vérification rapide sans modification | 22,99 | 0,03 |
| Lecture complète de la scène | 49,02 | 35,40 |

Le premier essai mesure 30 mouvements par exécution. Le deuxième et le troisième en mesurent 15, et le dernier effectue trois lectures. Les confirmations du serveur sont simulées dans ce banc d’essai. Les valeurs excluent le réseau et l’affichage. Les lectures complètes, les textures et les gros changements de géométrie peuvent encore produire des pauses.

## Vérification générale

Les huit versions ont validé le ZIP, son installation et son activation dans des profils temporaires. Les 27 tests Python du protocole, de la synchronisation, de TLS et de la sélection des versions ont réussi.

| Blender | Scripts Blender réussis | Scénarios à deux réussis | Rejeu du pinceau natif |
| --- | ---: | ---: | --- |
| 4.2.23 | 13 | 5 | Indisponible en arrière-plan |
| 4.3.2 | 13 | 5 | Indisponible en arrière-plan |
| 4.4.3 | 14 | 5 | Réussi |
| 4.5.18 | 14 | 5 | Réussi |
| 5.0.1 | 14 | 5 | Réussi |
| 5.1.2 | 14 | 5 | Réussi |
| 5.2.6 | 14 | 5 | Réussi |
| 5.3.1 | 14 | 5 | Réussi |

Les scripts couvrent les maillages, les UV, les notifications, les shaders, les caméras, les lumières, les collections, les armatures, les poids, les animations, les textures peintes et rechargées depuis un fichier, Dyntopo, Multires, les lattices, les courbes, le texte et 30 familles de modificateurs. Sur Blender 4.2 et 4.3, Dyntopo et Multires ont été testés avec des opérations natives de remplissage et de déformation.

### Cinq scénarios par version

Chaque scénario lance deux processus Blender distincts et un relais temporaire sur l’adresse locale 127.0.0.1, avec un port attribué pour le test.

1. Deux personnes modifient simultanément des sommets et des entrées d’un shader. Elles créent, renomment et retirent aussi un objet.
2. Une armature posée, ses poids, des clés d’animation et des textures peintes sont échangés avec TLS.
3. Une sculpture Dyntopo publiée et des déplacements Multires sont transmis entre les deux scènes.
4. Six transformations successives, une modification distante différée et une annulation sont vérifiées. Le test simule le maintien du geste et l’annulation sans souris.
5. Le second Blender reçoit une lattice, une courbe et un texte formaté. Le test vérifie la déformation réelle du cube, la fusion de deux coins distincts de la cage, puis une subdivision et une modification d’UV avant la sortie du mode Édition.

## Ce qui reste à vérifier en conditions réelles

Le confort à la souris, le débit Internet entre deux domiciles, les très grandes scènes et les interactions avec d’autres extensions dépendent de la configuration. Les deux participants doivent installer la même version de BlendTogether et utiliser la même série de Blender. Les clés de forme sur les lattices, les graphes Geometry Nodes complets et les simulations ne sont pas pris en charge. La liste détaillée est disponible dans le [tableau des fonctions](../README.md#what-travels).

Les [instructions de reproduction](development.md) et la [vérification automatique des versions](../.github/workflows/compatibility.yml) permettent de relancer les essais.
