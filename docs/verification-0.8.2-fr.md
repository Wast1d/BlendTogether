# Vérification de BlendTogether 0.8.2

**Alpha publique.** Installez la 0.8.2 sur les deux postes et utilisez la même série majeure et mineure de Blender. Les groupes du compositeur nécessitent ces deux mises à jour. Le relais utilise toujours le protocole 6. Le fichier du relais autonome est identique à celui de la 0.8.0. Gardez une sauvegarde indépendante du salon.

## Changements reproduits dans Blender

| Cas de test | Résultat observé |
| --- | --- |
| Deux artistes créent le premier masque au même moment | Avant la correction, le maillage entier pouvait être déclaré en conflit. Les deux points peints sur des zones séparées arrivent désormais sur les deux postes. |
| Deux groupes de faces reçoivent le même identifiant sur des régions distinctes | Les deux régions conservent chacune leur groupe, avec des numéros distincts. Un effacement du masque en parallèle d’un nouveau point peint sur une zone vierge conserve ce nouveau point. |
| Un artiste publie une sculpture Dyntopo après ces modifications | Le second processus reçoit la nouvelle topologie après publication. Le BMesh Dyntopo reste privé pendant le coup de brosse. Le test vérifie les données après l’opération et le transfert de relief Multires dans les deux sens. |
| Une lecture ciblée devance la notification de changement de géométrie | Sur la 0.8.1, une extrusion pouvait associer la nouvelle cage à l’ancienne disposition des grilles. Le test exige maintenant un seul export cohérent des clés et du relief, avec les poids correspondants. En cas d’échec de la lecture des grilles, le lot attend une nouvelle tentative. |
| Une coupure TLS survient après l’acceptation d’une édition, avant son accusé de réception | Les deux éditeurs continuent hors ligne. Après reconnexion, les modifications du maillage et des réglages non animés de caméra et d’éclairage sont conservées. Les clients gardent chacun leur image courante lorsque la tête de lecture est locale. |
| Une animation est évaluée pendant d’autres éditions | Les tests combinent le changement d’image avec des axes non animés, des rotations d’os, des influences de contraintes, des clés de forme et des propriétés de matériau. Les valeurs calculées par l’animation ne doivent pas remplacer les autres modifications. |

## Groupes dans le compositeur

La version 0.8.1 refusait les nœuds de groupe du compositeur. Le [scénario à deux processus](../tests/blender_compositor_peer.py) échange maintenant un graphe avec une image fixe placée au deuxième niveau. Les deux processus modifient simultanément des paramètres situés à des profondeurs différentes, avec des noms de nœuds identiques. Les tests comparent les données et connexions des graphes. Ils ne mesurent pas la fidélité des pixels d’un rendu final.

Les [tests de reconstruction](../tests/blender_compositor.py) vérifient les valeurs de sockets, le renommage répété d’une branche, la réouverture d’une scène temporaire, les références incorrectes, les cycles et les images manquantes. Dix renommages consécutifs conservent les groupes existants. Un groupe animé ou partagé ne doit pas être détaché automatiquement.

Les limites sont de 8 niveaux et 32 sous-groupes par graphe principal, avec 512 nœuds par scène. Utilisez des groupes locaux à propriétaire unique. Les noms des blocs de données des sous-groupes restent locaux. Les panneaux d’interface, les nœuds personnalisés et les sorties vers des fichiers sont exclus.

## Fluidité et grandes scènes

Le [banc d’essai](../tests/bench_topology.py) mesure une nouvelle lecture après extrusion sur une cage de 51 080 sommets avec deux clés relatives et un groupe de sommets. Il compare le résultat d’une lecture ciblée à une analyse complète. Médiane de cinq mesures après échauffement, Blender 5.3.1 sous Windows x64, quatre fils de calcul, sans réseau ni affichage.

| Lecture après une extrusion | 0.8.1 | 0.8.2 |
| --- | ---: | ---: |
| Clés relatives et poids | 113,2 ms | 40,1 ms |
| Avec un niveau de Multires en plus | 474,8 ms | 262,3 ms |

Le maillage, les clés et le relief utilisent le même export privé. Les groupes de sommets sont lus une seule fois. La vérification d’une reconstruction Multires lit les coordonnées avant et après le transfert sans répéter la première lecture.

Une série distincte de trois passages par version mesure la **fusion puis l’application de deux extrusions** sur une cage de 51 076 sommets au départ. Avec Multires, le temps médian cumulé passe de 4,53 à 4,23 s. Sans Multires, il passe de 775 à 646 ms. Les temps varient avec la charge. Le premier passage a coïncidé avec la fin des tests du compositeur.

Le [test des petits changements](../tests/bench_live.py) a également été relancé deux fois par version sur 253 objets. Le déplacement d’un sommet prend entre 0,36 et 0,40 ms pour les deux versions. La modification d’une coordonnée UV parmi 160 000 coins prend de 7,76 à 8,09 ms. Ces variations sont trop faibles pour conclure à un gain sur ces deux opérations.

Deux clients sont restés en mode Édition pendant deux extrusions opposées sur une cage de **249 001 à 249 009 sommets**, avec clés, poids et un niveau de Multires. Ils ont attendu respectivement 41,1 et 47,3 secondes sur Blender 5.3.1, puis 54,1 et 60,8 secondes sur 4.2.23. Les deux processus d’un même essai partagent la machine avec d’autres tests. Les temps incluent l’extrusion et la synchronisation, avant la relecture en mode Objet. Une opération de cette taille peut encore bloquer Blender plusieurs dizaines de secondes. Les [plafonds de fusion](verification-0.8.1-fr.md) restent en vigueur.

Le transfert d’une image RGBA 4K de plus de 64 Mio encodés, l’arrivée d’un second client et la mise à jour d’une seule tuile ont été testés sur les huit versions. Deux essais TLS supplémentaires sur Blender 4.2.23 et 5.3.1 ont transmis 255 Mio de données synthétiques, vérifié le contenu reçu par un nouvel arrivant, refusé le dépassement de capacité et confirmé que le salon restait utilisable.

## Étendue des vérifications

Les séances locales ont utilisé uniquement Blender en arrière-plan sur Windows x64, les paramètres d’usine, des scènes temporaires et la boucle locale. Le ZIP a été construit avec Blender 5.3.1, puis validé, installé et activé dans huit profils isolés.

Les versions **4.2.23, 4.3.2, 4.4.3, 4.5.18, 5.0.1, 5.1.2, 5.2.6 et 5.3.1** ont chacune exécuté 33 scripts individuels, 16 scénarios à deux processus et 9 scénarios supplémentaires à deux ou trois processus. Les 464 exécutions et les 38 tests Python ont réussi. Les assertions concernant les pinceaux et le Grease Pencil s’adaptent à la version. Le script du compositeur a été relancé sur chacune des huit versions avec des tests supplémentaires à 8 et 9 niveaux puis 32 et 33 sous-groupes. Les limites ont été respectées sans altérer la copie chez le destinataire.

Blender 5.1.2 a émis sept avertissements de blocs mémoire non libérés à la fermeture. Le même type de message est apparu lors d’un contrôle natif antérieur sans l’extension. Les codes de sortie et les assertions ont été vérifiés séparément.

Les [commandes de reproduction](development.md) détaillent le protocole. Les [fonctions couvertes et leurs limites](../README.md#what-travels) restent importantes pour choisir une scène de travail. Les conflits sur le même élément, l’édition simultanée d’une même région pendant un remaillage et les canaux hors des actions prises en charge restent à coordonner. Les tests n’évaluent ni les images par seconde dans l’interface, ni la connexion Internet de deux particuliers, ni une session de production prolongée.
