# BlendTogether 0.7.0 en mode headless

La version 0.7.0 permet à deux artistes de modifier le même maillage de 250 000 sommets en restant en mode Édition. Pour un maillage déformable, les artistes peuvent utiliser des clés de forme relatives et des groupes de sommets tout en conservant les détails d’un modificateur Multires. Le [guide en français](fr.md) précise les conditions d’utilisation.

## Essais en arrière-plan

Les vérifications Windows utilisent des fichiers de test, des profils isolés et des processus Blender distincts. Les relais temporaires écoutent uniquement sur la boucle locale. Le relais public est resté arrêté.

| Versions | Couverture |
| --- | --- |
| 4.2.23, 4.3.2, 4.4.3, 4.5.18, 5.0.1, 5.1.2, 5.2.6, 5.3.1 | Validation, installation et activation du ZIP. Lancement de 28 scripts Blender avec les contrôles compatibles avec chaque API, 13 scénarios à deux clients, puis deux scénarios de maillage à deux et trois clients. |
| 4.2.23, 4.5.18 et 5.3.1 | Sept autres scénarios de reconnexion, d’arrivée simultanée, d’identification des objets, de persistance des clés et de dessin. |
| Python | 38 tests sur le relais, TLS, les messages partiels, la reprise, les conflits et le choix des versions de Blender. |

Les tests de non-régression couvrent également le sculpt, Dyntopo, les shaders, les textures, le Grease Pencil, les armatures, l’animation, les lattices, les courbes, les groupes de nœuds, les réglages de simulation et les outils de présence. Le contenu exact varie selon les API disponibles. Les tests de maillage dense, de déformation, de récupération et de reprise après coupure ont été répétés sur les huit versions après intégration.

## Modifications simultanées

- **Grille dense.** Deux artistes déplacent les extrémités d’une grille de 250 000 sommets et 249 001 faces. Chaque poste soumet son changement avant de lire celui du partenaire. Les deux sommets arrivent aux positions attendues. La sélection active reste locale. Le maillage relu en mode Édition puis en mode Objet correspond à celui du relais.
- **Clés et poids.** Deux artistes travaillent sur le même sommet avec deux clés actives différentes et changent deux poids d’un même groupe sur un objet doté de Multires. Ils reçoivent les changements en restant en mode Édition. Des essais distincts vérifient les clés dépendantes, la création et la suppression de groupes et la réouverture d’un fichier enregistré.
- **Multires.** Pendant qu’une personne modifie la surface détaillée avec une opération de déformation native, l’autre bouge un point de la cage en mode Édition. Elles modifient ensuite la cage en parallèle. Le test compare les coordonnées des surfaces évaluées et vérifie que les poids subsistent.
- **Conflits.** Les tests font entrer en concurrence deux coordonnées identiques puis deux modifications incompatibles de la même clé et du même poids. La première écriture acceptée garde la priorité. Le poste perdant conserve une copie locale du maillage, de ses clés et des poids compatibles, hors du salon.

## Connexion et transfert

Le scénario de reprise interrompt un canal TLS après l’enregistrement d’un déplacement et avant la lecture de sa confirmation. Un artiste modifie à nouveau la même coordonnée hors connexion. L’autre modifie un autre axe. Les deux processus retrouvent le même maillage à la révision attendue, avec le certificat initial et sans envoi supplémentaire du premier déplacement. Les contrôles rejettent un changement de salon et un certificat différent.

| Mesure | Résultat |
| --- | ---: |
| Déplacements isolés sur la grille de 250 000 points, Blender 5.3.1 | 932 et 1 522 octets |
| Un poids modifié dans un groupe de 65 536 sommets | 1 205 octets pour le message |
| Groupe entier encodé, sans l’enveloppe du message | 131 904 octets |
| Confirmation de l’écriture de test de 200 000 caractères | Moins de 64 octets |

## Comparaison avec la 0.6.0

L’essai [bench_live.py](../tests/bench_live.py) compare le même script avec les deux versions de l’extension sur Blender 5.3.1. Trois processus par version sont exécutés successivement en alternant les versions. Chaque processus mesure onze répétitions après échauffement. Le tableau donne la médiane des trois médianes de la dernière série, une fois la réutilisation du maillage temporaire intégrée.

| Mesure locale | 0.6.0 | 0.7.0 |
| --- | ---: | ---: |
| Déplacer un point du cube dans une scène de 253 objets | 50,874 ms | 0,935 ms |
| Modifier une coordonnée UV parmi 160 000 coins | 23,504 ms | 23,227 ms |
| Accusé de réception du déplacement dans cet essai | 175 octets | 41 octets |
| Accusé de réception de la modification UV | 1 446 octets | 41 octets |

L’essai inclut la mise à jour des dépendances de Blender, la capture, la détection du changement, l’encodage et la confirmation locale entre les contrôles périodiques. Les trois médianes de déplacement vont de 47,043 à 51,935 ms en 0.6.0 et de 0,900 à 2,087 ms en 0.7.0. Les temps de la 0.6.0 ont fortement varié entre les séries sur cette machine. Pour les UV, les plages de temps se recouvrent. La réduction du message de confirmation est ici le gain le plus clair.

Créer puis supprimer un maillage à chaque lecture obligeait Blender à réévaluer d’autres objets. La 0.7.0 réutilise un seul maillage temporaire sans propriétaire pour les captures ordinaires. Un test vérifie son nettoyage avant sauvegarde, à la sortie du mode Édition et à la déconnexion. Il vérifie aussi le cas où le maillage est supprimé par un autre outil ou récupéré par l’utilisateur.

Le résultat obtenu pour le cube ne décrit pas la vitesse d’une transformation de 250 000 sommets. Sur la grande grille, la validation relit la géométrie complète après le geste et peut prendre plusieurs dizaines de millisecondes.

## Limites à connaître

Les dimensions maximales sont cumulatives. En mode Édition, la limite de 250 000 sommets s’accompagne de plafonds de 500 000 arêtes, 250 000 faces, 1 million de coins et 64 Mio de couches. Le salon entier doit tenir dans un état sérialisé inférieur à 64 Mio. La fusion automatique de changements de connectivité simultanés est plafonnée à 100 000 sommets et demande des zones indépendantes sur un maillage simple. La grille de 250 000 points a servi au test de déplacement.

Pour les poids, clés et grilles Multires, gardez la topologie et la structure des couches stables. Utilisez un seul propriétaire, des clés relatives pour la combinaison avec Multires et un modificateur Multires unique aux données intégrées. Les changements de structure peuvent exiger le mode Objet.

**Blender 5.1.2** signale à la fermeture de certains tests Multires de petites allocations mémoire non libérées. Le diagnostic a été reproduit avec les opérations natives de Blender sans charger l’extension. Les vérifications de géométrie et de persistance ont réussi. Les sept autres versions testées n’ont pas affiché cet avertissement.

Les essais ne mesurent ni la fréquence d’affichage de la vue 3D ni la latence entre deux connexions Internet. La reprise suppose un relais toujours actif et le même projet resté ouvert. Conservez des sauvegardes séparées.
