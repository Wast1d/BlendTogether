# Vérification de BlendTogether 0.8.3

Cette préversion permet de travailler à deux sur une lattice en mode Édition et de peindre dans une même tuile de texture. Elle corrige aussi des pertes de synchronisation lors de la création de couches sur un maillage. Le protocole reste en version 6. Pour reproduire ces résultats, utilisez la 0.8.3 des deux côtés avec la même version majeure et mineure de Blender.

## Scénarios reproduits et corrigés

| Opération | Résultat observé |
| --- | --- |
| [Déplacer les contrôles d’une lattice pondérée](../tests/blender_modeling_peer.py) | La lecture directe des groupes en mode Édition pouvait faire planter Blender 4.2.23 et 5.3.1. La nouvelle lecture passe par une copie hors édition. Deux points différents, ou deux axes d’un même point, peuvent maintenant évoluer ensemble. Le test vérifie la déformation du maillage et la conservation de la sélection locale. |
| [Extruder deux faces éloignées](../tests/blender_topology_peer.py) | Un artiste crée le premier masque de sculpture et l’autre les premières coutures UV. Les deux extrusions, les clés de forme, les poids et le relief Multires sont conservés sans sortir du mode Édition. Le test compare également le résultat après des suppressions simultanées. |
| [Ajouter et retirer des couches](../tests/blender_editstructure.py) | À topologie fixe, une personne peut créer une carte UV pendant qu’une autre crée un attribut de couleur. La sélection, la clé active et son animation sont contrôlées. Des erreurs provoquées pendant l’application vérifient le retour à l’état antérieur. |
| [Peindre dans le compositeur](../tests/blender_compositor_peer.py) | Les deux postes peignent dans une même tuile de 128 × 128 sur deux images, dont une dans un sous-groupe. Les pixels différents sont conservés. Si les deux personnes changent le même pixel, les quatre composantes du premier envoi accepté restent ensemble et le conflit est signalé. Les [tests de texture](../tests/blender_textures.py) couvrent aussi les images flottantes et les tuiles de bord. |
| [Dessiner et gommer en parallèle](../tests/blender_ink_peer.py) | Les ajouts et effacements de traits entiers peuvent fusionner si les deux côtés gardent au moins un trait d’origine identifiable sans ambiguïté. Les groupes de calques imbriqués sont testés dès Blender 4.3, les groupes vides dès 4.5 et les masques de calque avec inversion et visibilité dès 5.2. |

## Temps mesurés

Les mesures suivantes proviennent de Blender 5.3.1 sous Windows x64, en arrière-plan avec quatre fils de calcul. Elles excluent l’affichage et le transport sur Internet.

- **[Textures 4K](../tests/bench_textures.py)**. Dix lectures alternées de deux images de bruit RGBA de 4 096 × 4 096 pixels avec une modification d’un pixel par lecture. La médiane de capture passe de **1 025,42 ms** en 0.8.2 à **168,71 ms** en 0.8.3, soit environ 84 % de temps en moins. Une seule tuile diffère à chaque passage. Quand les données brutes sortent du cache, une comparaison avec la tuile précédente évite de recompresser les pixels identiques. La capture complète reste coûteuse.
- **[Grease Pencil](../tests/bench_ink.py)**. Pour 1 000 traits de 100 points sur une image avec groupes et masque, déplacer un point produit un envoi de **2 604 octets**, une décompression et **8,89 ms** de traitement local à la réception. Médiane de cinq essais après échauffement.

## Charge et limites

Le [test dense](../tests/blender_dense_topology_peer.py) passe de 101 124 à 101 132 sommets avec clés et poids sur les huit versions. Deux essais supplémentaires ajoutent un niveau de Multires avec du relief, le premier masque et les coutures sur **249 001 sommets**, pour un résultat de **249 009**. Les deux processus comparent aussi les positions de la surface évaluée. Les chronos mesurent l’opération concurrente complète avec l’attente du partenaire en boucle locale. D’autres tests tournaient sur la même machine.

| Blender | Invité | Hôte |
| --- | ---: | ---: |
| 4.2.23 | 38,758 s | 43,254 s |
| 5.3.1 | 31,908 s | 36,265 s |

**Cette opération lourde peut bloquer le travail plusieurs dizaines de secondes.** Réservez les modifications de topologie à des zones séparées sur des données à propriétaire unique. Créez les nouvelles cartes UV et couches de couleur à topologie fixe. Les changements de groupes et de résolution d’une lattice attendent le retour en mode Objet. Coordonnez les effacements complets et réorganisations de dessins. Le transfert Dyntopo reste ponctuel.

Sur 4.2.23 et 5.3.1, le [test TLS de grande scène](../tests/blender_room_size.py) accepte un salon synthétique de 255 Mio et en vérifie la copie à l’arrivée tardive d’un deuxième client. La tentative de dépassement est refusée et la copie initiale reste intacte. La limite du salon est de 256 Mio de données encodées. Chaque type de donnée a aussi ses propres limites.

## Couverture

Sur Windows x64, les versions 4.2.23, 4.3.2, 4.4.3, 4.5.18, 5.0.1, 5.1.2, 5.2.6 et 5.3.1 ont chacune passé 33 scénarios individuels, 16 scénarios à deux processus et 9 scénarios de concurrence à deux ou trois processus. Cela représente **464 exécutions** en arrière-plan. Les 38 tests Python ont réussi. L’archive a été installée et chargée dans huit profils de test séparés.

Les essais reprennent les cas du [rapport 0.8.2](verification-0.8.2-fr.md), dont la reprise après perte d’un accusé de réception TLS, les groupes du compositeur, les canaux animés et les masques de sculpture. Sept avertissements de mémoire non libérée sont apparus à la fermeture de Blender 5.1.2, sans échec des assertions. Des avertissements de fermeture ont aussi été reproduits sur cette version sans l’extension.

Les relais de test écoutaient uniquement sur la boucle locale. Cette validation porte sur les données et leur convergence dans les scènes testées. La fluidité de la vue 3D, le rendu des surimpressions, le comportement sur Internet et la couverture exhaustive des opérateurs Blender restent à vérifier. Consultez le [guide](fr.md) et les [commandes de reproduction](development.md).
