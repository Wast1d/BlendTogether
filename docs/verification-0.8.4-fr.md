# Vérification de BlendTogether 0.8.4

Les tests ont reproduit trois problèmes de la [version 0.8.3](verification-0.8.3-fr.md). Deux extrusions éloignées pouvaient entrer en conflit à cause de réglages Multires distincts. Une seule courbe de torsion B-Bone pouvait bloquer le partage d’une action entière. Enfin, un envoi bloqué pouvait empêcher la détection d’une coupure. Cette préversion corrige ces trois cas.

## Multires à deux

Dans le [test de topologie](../tests/blender_topology_peer.py), les deux postes restent en mode Édition sur le même maillage. Le premier modifie le niveau de la vue et le second celui du rendu. Ils extrudent deux extrémités, créent des coutures et un masque, puis ajoutent une carte UV et un attribut de couleur à topologie fixe. Ils modifient ensuite les niveaux de la vue et de la sculpture pendant deux suppressions de faces. Les deux postes doivent conserver les mêmes réglages, clés de forme, groupes de sommets et relief.

Le [test à topologie fixe](../tests/blender_protected_peer.py) combine une modification de la surface sculptée avec une modification de la cage. Les niveaux de vue, rendu et sculpture sont traités séparément. Si deux artistes proposent des valeurs différentes pour un même niveau à topologie fixe, la première acceptée reste prioritaire et le conflit est signalé. Pendant deux changements de topologie, une contradiction de ce type bloque la fusion automatique du lot. Les réglages qui changent le calcul du relief restent à coordonner.

### Coût d’un changement de niveau

Le [banc d’essai](../tests/bench_topology.py) utilise une grille de 51 076 sommets avec un niveau Multires, du relief, deux clés et un groupe de sommets. Il alterne les niveaux de vue 0 et 1 en mode Édition. Chaque lecture de contrôle compare ensuite le relief complet à l’état attendu. Une modification des seuls réglages de niveau évite désormais de copier le maillage et de reconstruire les grilles. Le [test de reconstruction](../tests/blender_gridstructure.py) impose le contrôle complet dès que les données du relief changent et vérifie le rejet de données endommagées.

| Version | Temps médian d’application à la réception |
| --- | ---: |
| 0.8.3 | 220,370 ms |
| 0.8.4 | 8,322 ms |

Soit **96 % de temps en moins pour ce changement de réglage**. Les sept mesures après échauffement ont été faites sur Blender 5.3.1, Windows x64, quatre fils de calcul. Elles incluent l’application locale et la mise à jour de la scène. Elles excluent la lecture de contrôle, le réseau et l’affichage. Une modification de la topologie ou du relief demande toujours une reconstruction et peut prendre plusieurs dizaines de secondes sur une cage dense.

## Courbes d’animation du rig

Le [test d’animation](../tests/blender_animation.py) vérifie les courbes de 38 propriétés de pose sur les versions testées, en s’appuyant sur les contrôles effectivement exposés et animables dans Blender. Le [scénario à deux processus](../tests/blender_motion_peer.py) crée une armature et anime l’échelle d’un B-Bone et l’étirement IK. Un client reste à l’image 1, l’autre à l’image 12. Chaque artiste peut encore modifier les axes non animés et recevoir les changements de l’autre. Les pilotes, les pistes NLA et les contrôles personnalisés arbitraires restent hors de ce périmètre.

## Reconnexion

Le [test de reprise TLS](../tests/blender_resume_peer.py) utilise un relais local et deux processus. Il coupe une connexion après acceptation d’un envoi, avant que l’accusé de réception arrive. Il simule aussi une écriture bloquée et avance l’horloge du client. Une progression même très faible maintient le transfert. Après plus de 35 secondes sans progrès, la connexion est rétablie et la modification en attente est renvoyée. Le client conserve une scène déjà reçue si un outil en cours en retarde l’application. Les deux processus terminent en mode Édition à la révision 6, sans doublon ni conflit en attente.

Les délais et le blocage de l’écriture sont simulés. Le relais, les échanges TLS, la déconnexion et la reprise utilisent de vraies connexions en boucle locale. Ces essais ne mesurent pas la qualité d’une liaison Internet.

## Étendue des vérifications

Sur Windows x64, les versions 4.2.23, 4.3.2, 4.4.3, 4.5.18, 5.0.1, 5.1.2, 5.2.6 et 5.3.1 ont chacune passé 33 scénarios individuels, 16 scénarios à deux processus et 9 scénarios de concurrence à deux ou trois processus. Les **464 exécutions** en arrière-plan et les **38 tests Python** ont réussi. L’archive a été validée, installée et chargée sur les huit versions dans des profils isolés. Blender 5.1.2 a émis sept avertissements de mémoire à la fermeture, comme dans la série précédente. Les assertions et les codes de sortie ont été contrôlés séparément.

Les essais supplémentaires sur 4.2.23 et 5.3.1 vérifient le passage de 249 001 à 249 009 sommets avec Multires, clés de forme, poids, masque et coutures, ainsi que l’égalité de la surface évaluée. Avec les autres régressions en cours, la double extrusion complète avec attente du partenaire a pris entre 34 et 46 secondes selon le processus. Les essais TLS de 255 Mio vérifient l’arrivée d’un deuxième client et la conservation du salon après rejet d’un dépassement de capacité.

Utilisez la même version de l’extension et la même série majeure et mineure de Blender sur les deux postes. Ces résultats portent sur des scènes de test. L’affichage, les performances du GPU, les sessions de production prolongées et la totalité des outils Blender restent à vérifier. Le Dyntopo utilise toujours une publication ponctuelle. Le [guide français](fr.md) précise les limites de chaque famille et la [documentation de développement](development.md) donne les commandes de reproduction.
