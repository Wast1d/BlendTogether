# Vérification de BlendTogether 0.8.1

**Alpha publique.** Deux clients ont pu extruder les extrémités d’un même maillage de 249 001 sommets avec des clés de forme, des poids et un niveau de Multires. Les deux sont restés en mode Édition pendant la synchronisation. Sur cette scène, l’attente a dépassé une minute. Gardez une copie indépendante du fichier et laissez le temps aux deux postes de finir avant d’enchaîner de grandes opérations.

## Édition du même maillage

Les deux processus Blender démarrent sur la même révision. Chacun extrude une face, envoie son changement et attend que l’autre ait envoyé le sien avant de lire les réponses. Le test exige deux révisions supplémentaires sans conflit. Il compare le maillage en cours d’édition, les clés, les poids et, si présent, le relief avec les données acceptées. Après la fusion, le test repasse en mode Objet pour vérifier la persistance des deux extrusions, des poids sur les sommets ajoutés et d’un déplacement de clé. Avec Multires, il compare aussi les surfaces évaluées des deux côtés.

| Sommets avant → après | Multires | Blender | Attente mesurée sur les deux postes en 5.3.1 |
| --- | --- | --- | --- |
| 101 124 → 101 132 | Non | Les huit versions | 3,9 et 4,5 s |
| 101 124 → 101 132 | Niveau 1 | 5.3.1 | 25,4 et 29,2 s |
| 249 001 → 249 009 | Non | 5.3.1 | 15,8 et 18,2 s |
| 249 001 → 249 009 | Niveau 1 | 4.2.23 et 5.3.1 | 62,1 et 67,8 s |

Ces temps incluent l’extrusion, les échanges sur la boucle locale et les attentes entre processus. Ils excluent la relecture finale en mode Objet. Chaque ligne donne une exécution sous charge sur une seule machine Windows x64. Lors du dernier essai sous Blender 4.2.23 avec 249 001 sommets et Multires, les deux processus ont attendu 71,9 et 78,3 secondes. Les mesures ne prédisent ni la latence Internet ni le nombre d’images par seconde.

La fusion exige des zones distinctes et une correspondance non ambiguë entre les sommets. Les plafonds cumulés sont de 250 000 sommets, 500 000 arêtes, 250 000 faces et 1 000 000 de coins, résultat compris. Par version du maillage, prévoyez au plus 32 Mio pour les couches et 32 Mio pour les coordonnées de clés. Utilisez la clé Basis avec Multires et gardez un seul objet propriétaire. Un déplacement combiné à une extrusion sur la même branche peut rester ambigu.

## Coût de la fusion locale

Médianes de trois passages par version avec Blender 5.3.1 et quatre fils de calcul. Le [banc d’essai](../tests/bench_topology.py) utilise deux extrusions opposées sur 51 076 sommets, deux clés et un groupe de sommets. Les essais alternent les versions sans exécuter les autres scénarios Blender en parallèle. Le temps de fusion inclut le calcul des correspondances et le réencodage. La colonne d’application mesure la mise à jour du maillage destinataire en mode Édition. Ces deux opérations excluent le réseau.

| Scène | Fusion 0.8.0 | Fusion 0.8.1 | Application 0.8.0 | Application 0.8.1 |
| --- | ---: | ---: | ---: | ---: |
| Sans Multires | 2 393,8 ms | 251,1 ms | 406,7 ms | 336,0 ms |
| Avec Multires | 5 920,7 ms | 2 672,6 ms | 1 218,8 ms | 1 330,8 ms |

Avec Multires, le temps médian d’application augmente de 112 ms sur cette série courte. La médiane du temps cumulé de fusion et d’application passe de 7,14 à 4,00 s. Sans Multires, elle passe de 2,80 à 0,58 s. Ces médianes sont calculées sur les durées cumulées de chaque passage.

Le calcul réutilise les correspondances entre faces pour transférer les grilles Multires. Les indices du maillage passent par des tableaux natifs et les poids sont traités groupe par groupe. La version 0.8.0 refusait la fusion du cas à 101 124 sommets.

## Défauts reproduits et corrigés

- **Poids après renommage.** Deux renommages identiques pendant une extrusion et une peinture de poids pouvaient produire un maillage de huit sommets avec des poids pour douze. Les tests vérifient la reprise après report, reconnexion et nouvelle tentative. Si la copie de secours échoue, l’objet garde son maillage en attendant une sauvegarde réussie.
- **Compositeur de Blender 5.3.** Vingt renommages d’un effet créaient vingt groupes orphelins. Le test exige désormais la conservation du groupe et un nombre total de groupes inchangé. Il vérifie aussi la protection des réglages animés. Les groupes effectivement retirés restent disponibles pour une récupération manuelle.
- **Correspondance de la géométrie.** Les tests couvrent les triangles, quadrilatères, grands polygones, UV, points isolés, insertions et suppressions. Les cas ambigus, dont deux nouveaux points confondus en coordonnées +0 et −0, doivent être refusés.

## Couverture et limites

Tous les essais utilisent Blender en arrière-plan, les paramètres d’usine, des scènes de test et des relais temporaires sur 127.0.0.1. Le ZIP a été construit avec Blender 5.3.1 puis validé, installé et activé dans huit profils isolés.

- **Blender 4.2.23, 4.3.2, 4.4.3, 4.5.18, 5.0.1, 5.1.2, 5.2.6 et 5.3.1.** Chaque version a exécuté 33 scripts individuels, 16 scénarios à deux processus et 9 scénarios supplémentaires à deux ou trois processus. Les 464 exécutions ont réussi, ainsi que 38 tests Python. Certaines vérifications dépendent de la version, notamment celles du Grease Pencil et de la répétition de coups de brosse.
- **Grandes scènes.** Les huit versions ont transmis une texture RGBA 4K de plus de 64 Mio encodés, accueilli un client tardif et appliqué la mise à jour d’une seule tuile. En 4.2.23 et 5.3.1, un essai TLS supplémentaire a transféré 255 Mio de données synthétiques, vérifié l’accueil d’un second client et confirmé que le salon restait utilisable après un dépassement refusé.
- **Portée.** Le [rapport précédent](verification-0.8.0-fr.md) détaille les autres scénarios. Une sculpture Dyntopo active reste locale jusqu’à sa publication. Les graphes animés ou imbriqués du compositeur, les sorties de fichiers et le stockage Multires externe restent exclus. Blender 5.1.2 a émis sept avertissements concernant des blocs mémoire non libérés à la fermeture. Le même type de message a été observé sans l’extension.
- **Reproduction.** Les [commandes de test](development.md) incluent les options pour les grandes scènes. La [liste des fonctions prises en charge](../README.md#what-travels) précise les restrictions. Les sessions prolongées en production, le réseau d’un particulier et le comportement de l’interface restent à évaluer.
