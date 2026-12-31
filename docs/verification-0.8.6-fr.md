# Vérification de BlendTogether 0.8.6

Cette préversion complète la [0.8.5](verification-0.8.5-fr.md) avec le transfert des poids en sculpture adaptative, le parentage d’objets à des os et trois familles de modificateurs. Elle corrige aussi les conflits lors de la création simultanée de cartes UV ou d’attributs de couleur.

## Sculpture adaptative avec groupes de sommets

La version précédente suspendait l’envoi automatique dès qu’un maillage avait des groupes de sommets. Le [scénario à deux processus](../tests/blender_surface_peer.py) part maintenant d’une sphère de 42 sommets avec un groupe complet verrouillé et un second groupe partiel. Le deuxième poste reçoit 1 602 puis 3 842 sommets pendant que le premier reste en mode Sculpture avec Dyntopo actif. Les vérifications portent sur les poids interpolés, leur verrouillage, le masque, les groupes de faces et l’ordre final des sommets.

Le [test de reprise](../tests/blender_sculpt.py) simule une lecture de poids indisponible, puis un ancien jeu de poids dont les indices ne correspondent plus. Dans les deux cas, la dernière paire cohérente de géométrie et de poids reste disponible jusqu’à la nouvelle tentative. Le même test augmente puis réduit la densité du maillage.

Gardez le même ensemble de groupes et un seul sculpteur sur chaque objet en Dyntopo. Les clés de forme, les modificateurs Armature ou Multires et les Hook à indices explicites empêchent le transfert automatique pendant le remaillage. Les écritures distantes sur ce maillage restent en attente.

## Création simultanée de couches

Deux personnes peuvent créer une carte de même nom en mode Édition et travailler sur des éléments distincts à topologie fixe. Le [test à deux postes](../tests/blender_shared_peer.py) crée des UV, une couleur flottante par sommet, une couleur par coin de face, des coutures et des plis.

Pour fusionner deux nouvelles cartes UV ou couches de couleur sans état commun, chaque poste doit avoir laissé plus de la moitié de ses éléments à la valeur vierge. Cette valeur est (0, 0) en UV et blanc opaque en couleur. En cas de chevauchement, le premier envoi accepté garde la paire UV ou les quatre canaux RGBA ensemble. L’extension signale le conflit. Les dépliages complets et copies de cartes doivent rester coordonnés.

Le [test des limites](../tests/blender_mesh_wire.py) vérifie aussi la reprise de session, les suppressions concurrentes et deux artistes qui ajoutent chacun une huitième carte UV différente. Le salon conserve une disposition valide à huit cartes et le déplacement indépendant d’un sommet.

## Parentage à un os

Le [test à deux clients](../tests/blender_advanced.py) crée une armature et un objet attaché à l’un de ses os. Le nouvel arrivant doit retrouver le bon parent, l’os et la matrice inverse, puis suivre les changements de pose et retrouver l’attache après un détachement. L’extension applique ce parentage une fois le rig construit.

Les [tests de scène](../tests/blender_scene.py) couvrent aussi le cas où l’armature arrive plus tard, la suppression d’une attache et le refus d’une cible invalide ou d’un cycle. Les armatures liées à une bibliothèque et le parentage par sommets restent hors périmètre.

## Trois familles de modificateurs

L’extension échange maintenant certains réglages de **33 familles de modificateurs** de maillage. Les [tests de modificateurs](../tests/blender_modifiers.py) et le [duo de modélisation](../tests/blender_modeling_peer.py) ajoutent trois cas.

| Modificateur | Vérifications |
| --- | --- |
| Hook | Cible, os, matrice inverse, centre, influence et appartenance explicite jusqu’à 250 000 sommets. Les indices périmés et les courbes personnalisées restent locaux. |
| UV Project | Couche UV, réglages d’échelle et de proportions, ordre et réaffectation des projecteurs. La limite est de dix emplacements. |
| Edge Split | Angle, traitement des arêtes nettes et résultat évalué sur les deux postes. |

Pour un Hook à indices explicites, la mise à jour des indices dépend de la renumérotation native en quittant le mode Édition. Préférez un groupe de sommets lorsque vous changez la topologie.

## Étendue des vérifications

L’archive a été installée dans huit profils isolés sous Windows x64, avec Blender 4.2.23, 4.3.2, 4.4.3, 4.5.18, 5.0.1, 5.1.2, 5.2.6 et 5.3.1. Les 464 exécutions en arrière-plan ont réussi. Chaque version a passé 33 scénarios individuels, 16 duos et 9 scénarios supplémentaires à deux ou trois processus. Les 38 tests Python ont également réussi.

Les essais supplémentaires avec Blender 4.2.23 et 5.3.1 ont fait passer un maillage de 249 001 à 249 009 sommets par deux extrusions concurrentes avec Multires, groupes de sommets et clés de forme. Les deux postes ont retrouvé la même géométrie et les réglages attendus. Le scénario a pris entre 33 et 47 secondes selon le poste et la version pendant l’exécution des autres tests. Cette mesure inclut les traitements de la scène et ne mesure pas la latence d’un coup de pinceau.

Sur ces deux versions, le relais TLS a accepté un salon de 255 Mio. Un client arrivé ensuite a retrouvé les mêmes données. Le relais a refusé la mise à jour qui dépassait la limite de 256 Mio et conservé le salon intact.

Blender 5.1.2 a émis huit avertissements de mémoire non libérée à la fermeture des processus, chacun sous 0,013 Mo. Un avertissement de cette catégorie a aussi été reproduit sans l’extension lors des essais de la [0.8.5](verification-0.8.5-fr.md). L’origine de chaque avertissement reste à déterminer.

Les échanges ont utilisé des relais temporaires sur la boucle locale. Ces essais ne mesurent ni la fluidité de l’interface et de l’affichage GPU, ni le comportement sur Internet. Ils couvrent les scénarios décrits. Pour collaborer, utilisez la même série majeure et mineure de Blender et la version 0.8.6 de l’extension sur tous les postes. Gardez une sauvegarde indépendante.
