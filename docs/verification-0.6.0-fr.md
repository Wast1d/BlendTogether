# BlendTogether 0.6.0 en mode headless

Deux ou trois personnes peuvent rester en mode Édition sur le même maillage de base. Pour l’essayer, utilisez la version 0.6.0 sur chaque poste et sur le relais, avec la même série de Blender. Le [guide en français](fr.md) explique la connexion et la récupération des copies locales.

## Ce qui a été vérifié

Les essais Windows utilisent des processus Blender en arrière-plan avec des scènes de test, des profils isolés et des relais temporaires sur la boucle locale. Le serveur destiné aux utilisateurs reste arrêté.

| Versions testées | Scénarios exécutés sur chaque version |
| --- | --- |
| 4.2.23, 4.3.2, 4.4.3, 4.5.18, 5.0.1, 5.1.2, 5.2.6, 5.3.1 | Validation, installation et activation du ZIP. Lancement de 25 scripts Blender selon les API disponibles, 10 scénarios à deux clients, puis les scénarios de maillage à deux et trois clients. |
| 4.2.23, 4.5.18, 5.3.1 | Sept scénarios supplémentaires autour des arrivées simultanées, des reconnexions, des identités d’objets, des clés de forme et du dessin. |

Les 34 tests Python ont réussi. Les tests de non-régression couvrent aussi les shaders, l’animation, les armatures, les textures, le sculpt, les lattices, les courbes, les modificateurs, le Grease Pencil et la présence. Certains exercices dépendent de la version de Blender. Par exemple, la simulation d’un coup de brosse de sculpture s’exécute à partir de la série 4.4.

### Modifications simultanées

- Trois clients envoient des changements à partir de la même révision. Chacun modifie un sommet distinct et un axe du même sommet. Les trois scènes contiennent les six changements, avec les mêmes coordonnées finales.
- Trois coins UV sont modifiés en parallèle. Les coordonnées sont partagées. Les épingles UV, la sélection et son historique restent propres à chaque artiste.
- Un artiste annule un déplacement pendant qu’un autre modifie un sommet différent. L’annulation conserve la modification distante. Le test simule l’état modal et la remise à la position initiale. Il utilise un vrai BMesh et trois processus Blender.
- Deux clients extrudent des faces opposées sur le même cube. Ils obtiennent 16 sommets, 28 arêtes et 14 faces, puis 12 faces après deux suppressions simultanées. Les données restent identiques à la sortie du mode Édition.
- Deux clients modifient la même coordonnée en parallèle. La première écriture acceptée conserve la priorité. L’autre poste conserve une copie du maillage hors scène, et les modifications indépendantes sont intégrées. Le test vérifie également que cette copie ne part jamais dans le salon.
- Les tests de transfert couvrent la reconnexion avec un cache vide, les calques incomplets, la suppression d’attributs et la modification concurrente du même bloc de données.

## Mesures de fluidité

| Essai | 0.5.0 | 0.6.0 | Réduction |
| --- | ---: | ---: | ---: |
| Déplacer un sommet dans une scène de 253 objets | 44,098 ms | 6,104 ms | 86,2 % |
| Modifier une coordonnée UV sur une grille | 11,898 ms | 10,538 ms | 11,4 % |
| Message pour cette modification UV | 292 688 octets | 1 419 octets | 99,5 % |

Pour le déplacement d’un sommet, les médianes par lancement vont de 35,516 à 51,935 ms en 0.5.0 et de 5,367 à 6,183 ms en 0.6.0. Pour les UV, le gain le plus marqué concerne la quantité de données transférées. Un changement localisé ne demande plus de renvoyer toute la couche.

Le script [bench_live.py](../tests/bench_live.py) est identique pour les deux versions. Chaque mesure est la médiane de trois lancements de Blender 5.3.1 avec onze répétitions chronométrées par lancement, après échauffement. La scène de 253 objets contient 50 copies de matériaux comportant six nœuds de calcul supplémentaires. La mesure d’édition inclut la mise à jour de la scène, la capture, la détection du changement, l’encodage du message et son accusé de réception local, entre deux contrôles périodiques. La grille UV contient 40 401 sommets et 160 000 coins. La taille inclut l’en-tête du message.

Ces mesures excluent l’affichage, la latence Internet et le calcul sur l’ordinateur distant. L’intervalle par défaut de 40 ms reste un réglage d’échantillonnage. Les essais ne prédisent ni la fréquence d’affichage ni la latence de bout en bout.

## Limites

L’édition partagée en continu est limitée à 50 000 sommets, 100 000 arêtes, 50 000 faces, 200 000 coins et 16 Mio de couches. L’aperçu en cours de transformation demande au plus 20 000 sommets et des indices stables. Les modifications reçues attendent la fin de l’outil local. Pour les maillages avec groupes de sommets, clés de forme ou Multires, revenez en mode Objet.

La fusion de topologie demande des zones indépendantes et une correspondance fiable entre les sommets conservés. Une opération ambiguë, une modification sur la même zone ou un remaillage complet peuvent entraîner un conflit. La copie de récupération ne conserve que le premier conflit récupérable par maillage et par session. Gardez une sauvegarde indépendante du projet.

La vérification porte sur des scènes de test locales. Le rendu visuel des outils et les échanges entre deux connexions Internet n’ont pas été évalués.
