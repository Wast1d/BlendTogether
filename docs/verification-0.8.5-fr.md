# Vérification de BlendTogether 0.8.5

Cette préversion permet de recevoir plusieurs états successifs d’une sculpture pendant que Dyntopo reste actif chez le sculpteur. Elle étend aussi la fusion des extrusions aux réglages des clés relatives et aux verrouillages des poids. Les essais suivants complètent le [bilan de la 0.8.4](verification-0.8.4-fr.md).

## Dyntopo entre deux gestes

Après un premier remaillage, la lecture directe et la lecture du maillage évalué retournaient encore **42 sommets** au lieu de **1 602** sur Blender 4.2.23 et 5.3.1. La nouvelle lecture utilise la commande native `bpy.ops.ed.flush_edits()` pour mettre à jour le maillage sans changer le mode de l’artiste. L’extension attend la fin des outils actifs et évite cette opération globale pendant un rendu ou lorsque d’autres objets sont en cours d’édition.

Le [test à deux processus](../tests/blender_surface_peer.py) part de cette même sphère. Le second poste reçoit 1 602 puis 3 842 sommets, avec le masque et les groupes de faces. Les deux confirmations arrivent avant la sortie de Dyntopo. Le [test local](../tests/blender_sculpt.py) vérifie aussi la conservation du dernier état complet après une erreur, le refus des écritures distantes sur le maillage actif et la stabilité entre deux modifications. Sur Blender 4.x, quitter Dyntopo peut réordonner les sommets. Le test compare les coordonnées indépendamment de leur ordre avant de vérifier la mise à jour finale.

**Un seul artiste à la fois doit remesher un objet en Dyntopo.** Les envois automatiques concernent l’objet actif, local, à propriétaire unique, sans groupe de sommets, clé de forme, modificateur Armature ou Multires. Les changements distants sur ce maillage restent en attente. L’opération manuelle de publication en fin de sculpture est conservée. Les tests utilisent des remaillages natifs de Blender en arrière-plan. Ils ne mesurent pas la réponse de la tablette ou du pinceau à l’écran.

## Topologie, Multires, clés et poids

Les [deux éditeurs](../tests/blender_topology_peer.py) créent des extrusions et suppriment des faces éloignées sur le même maillage. Leurs réglages indépendants de limites de curseur, de valeur, de groupe d’influence et de verrouillage des poids peuvent maintenant accompagner ces changements. Les tests conservent une animation évaluée à deux images différentes, les grilles Multires, les coutures et le masque. Un second scénario fait recevoir des changements de topologie en mode Objet à un poste dont le partenaire reste en mode Édition.

Le [test de fusion et de restauration](../tests/blender_topobundle.py) vérifie le rejet des valeurs devenues incompatibles avec une nouvelle plage de curseur, la reprise et la restauration après une erreur tardive. Les listes de clés et de groupes, les relations entre clés et le nombre de subdivisions doivent rester stables pendant la fusion. Utilisez des zones séparées et des sommets identifiables.

### Temps de fusion

Sur Blender 5.3.1 sous Windows x64, quatre fils de calcul, le [banc d’essai](../tests/bench_topology.py) effectue deux extrusions opposées sur une grille de 51 076 sommets avec deux clés relatives, un groupe et un niveau Multires sculpté. Il exige six résultats identiques et calcule la médiane des cinq mesures après échauffement.

| Code testé | Fusion locale | Reconstructions natives du relief |
| --- | ---: | ---: |
| Avant optimisation | 2 136,3 ms | 3 |
| Après optimisation | 1 602,5 ms | 2 |

La durée de fusion baisse d’environ **25 %** sur ce cas. Le chronomètre exclut le transfert, l’application sur le second poste et le dessin de la vue. La nouvelle fusion réutilise les déplacements des coins inchangés. Elle compare la surface entière au résultat attendu, puis reconstruit le relief depuis les données reçues si la comparaison échoue. Le [test de contrôle](../tests/blender_gridstructure.py) impose notamment la conservation d’un coup de brosse sur une nouvelle face. Les [lectures répétées](../tests/blender_mesh_speed.py) réutilisent les tableaux locaux si tous les blocs encodés correspondent. Les dimensions, les indices et les valeurs non finies restent contrôlés.

## Collections d’os et compositeur

- **[Armatures](../tests/blender_rig.py)**. La hiérarchie des collections, l’ordre, la visibilité, le mode solo et l’appartenance d’un os à plusieurs collections sont vérifiés après sauvegarde et réouverture. Le [test à deux artistes](../tests/blender_motion_peer.py) combine ces changements avec une animation de pose. La sélection, le dépliage des branches et la collection active restent locaux. Il faut une armature locale à propriétaire unique, sans animation sur le bloc de données Armature lui-même. Les limites sont de 512 collections, 32 niveaux et 65 536 appartenances.
- **[Compositeur](../tests/blender_compositor_peer.py)**. Plusieurs instances dans un même graphe peuvent référencer un seul groupe. Les entrées de chaque instance sont distinctes et les réglages internes restent communs. Les [tests de reconstruction](../tests/blender_compositor.py) séparent puis réunissent des branches et vérifient les renommages, les cycles, les images et les références externes. Les limites de 8 niveaux, 32 instances par racine et 512 nœuds par scène incluent les répétitions. Les groupes partagés entre plusieurs racines ou scènes sont exclus. Les branches détachées restent locales et peuvent s’accumuler après des réorganisations.

## Étendue des vérifications

Sous Windows x64, les versions 4.2.23, 4.3.2, 4.4.3, 4.5.18, 5.0.1, 5.1.2, 5.2.6 et 5.3.1 ont chacune passé 33 scénarios individuels, 16 scénarios à deux processus et 9 scénarios supplémentaires à deux ou trois processus. Les **464 exécutions** en arrière-plan et les **38 tests Python** ont réussi. L’archive a été installée et chargée sur les huit versions dans des profils jetables. Blender 5.1.2 a émis huit avertissements de mémoire à la fermeture, contre sept en 0.8.4. Un contrôle natif avec Multires, clés et copies de maillage a reproduit ce type d’avertissement sans l’extension sur 5.1.2. Ce contrôle ne permet pas d’attribuer chaque avertissement à Blender. Les codes de sortie et les assertions ont été vérifiés séparément.

Le [test de grande cage](../tests/blender_dense_topology_peer.py) passe de 101 124 à 101 132 sommets sur les huit versions avec une clé relative et un groupe. Les deux postes modifient aussi les réglages de la clé, le verrouillage, les coutures et le masque. Deux essais ajoutent un niveau de relief Multires et passent de **249 001 à 249 009 sommets**. La comparaison des surfaces évaluées réussit sur 4.2.23 et 5.3.1. Cette double extrusion complète a pris **35 à 45 secondes** selon le poste, temps d’attente du partenaire inclus, pendant que d’autres tests tournaient sur la même machine. Une opération de cette taille peut donc encore interrompre le travail.

Sur ces deux versions, le [test TLS de grande scène](../tests/blender_room_size.py) vérifie un envoi de 255 Mio, l’arrivée tardive d’un deuxième client et la conservation de l’état du salon après le rejet d’un dépassement de capacité.

Les relais temporaires ont utilisé uniquement la boucle locale. Ces résultats portent sur des scènes synthétiques et des données de Blender. La fluidité de l’interface, la qualité du réseau entre deux domiciles, l’identité des rendus et la totalité des outils restent à vérifier. Utilisez la version 0.8.5 des deux côtés avec la même série majeure et mineure de Blender. Le [guide](fr.md) précise les limites et la [documentation de développement](development.md) donne les commandes de reproduction.
