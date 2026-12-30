# BlendTogether 0.5.0 · Vérifications headless

**Le renommage d’un maillage avec clés de forme conserve les huit sommets du cube, les deux clés et la déformation après réouverture du fichier reçu.** La version 0.4.0 pouvait laisser un maillage vide dans ce scénario. Le script [blender_collaboration.py](../tests/blender_collaboration.py) contrôle également le refus d’une substitution sans géométrie valide.

## Versions testées

Tests locaux sous Windows avec les paramètres d’usine, sans ouvrir de fenêtre Blender ni charger de projet utilisateur. Les salons de test utilisaient uniquement l’adresse de bouclage et des ports temporaires. Chaque salon utilise une seule série majeure et mineure de Blender.

| Série | Version | ZIP installé et activé | Scripts Blender et essais à deux | Sept scénarios supplémentaires à deux ou trois |
| --- | --- | --- | --- | --- |
| 4.2 | 4.2.23 | Oui | Réussis | Réussis |
| 4.3 | 4.3.2 | Oui | Réussis | Hors sélection |
| 4.4 | 4.4.3 | Oui | Réussis | Hors sélection |
| 4.5 | 4.5.18 | Oui | Réussis | Réussis |
| 5.0 | 5.0.1 | Oui | Réussis | Hors sélection |
| 5.1 | 5.1.2 | Oui | Réussis | Hors sélection |
| 5.2 | 5.2.6 | Oui | Réussis | Hors sélection |
| 5.3 | 5.3.1 | Oui | Réussis | Réussis |

La suite comprend 34 tests Python, 22 scripts Blender par version avec sélection des fonctions disponibles selon la série et neuf scénarios à deux processus par version. Le scénario de dessin 4.2 utilise l’ancienne API. La répétition native des gestes dépend de la version de Blender. Les sept scénarios supplémentaires sont réunis dans [ensemble.py](../tests/ensemble.py).

Les essais parallèles ont révélé un dépassement du délai de démarrage TLS sur 5.1.2 et un verrouillage du journal temporaire à la fermeture sur 5.0.1 et 5.2.6. Le lanceur récupère désormais le signal du relais par un canal direct en mémoire. Un lecteur indépendant vide ce canal sans appeler Blender. Les tests de démarrage, d’arrêt, de dessin et de transfert TLS ont été rejoués sur les huit versions après cette modification.

Windows a aussi refusé une fois l’ouverture d’un port de test temporaire sur 5.2.6. Une nouvelle exécution complète et deux répétitions du scénario concerné ont abouti. Ces essais ne garantissent pas la disponibilité d’un port particulier sur un réseau externe.

## Scénarios de régression

| Opération | Résultat contrôlé |
| --- | --- |
| Supprimer et recréer un cube du même nom | Le nouvel objet arrive avec sa géométrie. L’ancien reste récupérable sous un nom interne. |
| Intervertir les noms d’un parent et de son enfant | Noms exacts, parent correct, aucun suffixe ajouté. |
| Convertir un texte en maillage | La géométrie et les références de parentage suivent la conversion. |
| Appliquer un Array sur un cube pondéré | Les 24 sommets et les poids arrivent ensemble. Des poids absents ou incohérents laissent la pile initiale en place. |
| Retirer des clés de forme | La sauvegarde du maillage reste accessible après réouverture. Les changements de structure risquant de déplacer une animation sont refusés. |
| Revenir après un renommage et une suppression | La scène restée ouverte retrouve le nouvel objet sans doublon. La lumière supprimée ne revient pas. Le client reconnecté peut publier un déplacement. |
| Arriver presque simultanément | Les trois participants affichent trois noms et reçoivent deux présences chacun. |
| Déplacer un même objet sur trois axes | Les trois clients obtiennent la position (1, 2, 3) sans conflit. |
| Dessiner sur la même image | Trois ajouts simultanés convergent. Modifier un trait et en ajouter un autre conserve les deux modifications. La sélection suit le trait survivant après effacement. |
| Reproduire la vue d’une caméra de 18 mm | La vue locale passe de 50 à 18 mm. La matrice de la caméra de rendu ne change pas. |
| Désactiver le pointeur et suspendre la capture | Aucune ancienne coordonnée retransmise. Le relais ne rediffuse plus un repère expiré à un nouvel arrivant. |
| Partager les nœuds | Le même groupe est reconnu depuis deux matériaux. Un matériau et un monde homonymes gardent des curseurs distincts. Un graphe ou une entrée invalide préserve le graphe ou le modificateur testé. |
| Modifier une scène depuis un deuxième Blender | La sphère générée passe de 42 à 162 sommets. La déformation animée, les réglages du corps rigide et la gravité changent sur l’autre poste. |
| Modifier deux lignes distinctes dans Notes | Les deux lignes sont conservées. La position de lecture, la cadence et l’axe non animé d’un objet animé suivent aussi les changements. |

## Mesures Grease Pencil

Les versions 0.4.0 et 0.5.0 sont comparées avec [le même script](../tests/bench_ink.py) sur la même machine, après la fin des suites de tests en parallèle. Chaque trait contient 100 points. Le temps indiqué est la médiane de cinq traitements après un échauffement. Il comprend la lecture du message, la mise à jour des données Blender et leur recapture. Il exclut le réseau, le chiffrement et l’affichage. La taille est celle du message sérialisé par l’extension.

| Changement | Taille en octets, avant → après | Décompressions, avant → après | Blender 5.3.1, en ms | Blender 4.5.9, en ms |
| --- | ---: | ---: | ---: | ---: |
| 1 point sur 1 trait | 2 634 → 2 604 | 1 → 1 | 3,29 → 2,27 | 2,88 → 2,68 |
| 1 point sur 100 traits | 251 190 → 2 604 | 100 → 1 | 9,20 → 4,46 | 8,90 → 4,75 |
| 1 point sur 1 000 traits | 2 511 774 → 2 604 | 1 000 → 1 | 99,29 → 17,06 | 95,06 → 32,72 |
| Ajout à 1 000 traits | 2 514 294 → 2 623 | 1 001 → 1 | 103,07 → 26,20 | 93,80 → 28,96 |
| 1 point sur 1 000 traits répartis sur 10 images | 251 190 → 2 604 | 1 000 → 1 | 68,36 → 14,64 | 73,43 → 20,04 |
| Opacité de calque sur 10 images | 331 → 331 | 1 000 → 0 | 59,22 → 12,68 | 70,04 → 20,34 |

Sur une scène de 253 objets dans Blender 5.3.1, [le test de mouvement](../tests/bench_scene.py) mesure 0,41 ms pour le déplacement avec évaluation de la scène, 0,34 ms en réception et 58,14 ms pour un contrôle complet. Un contrôle complet peut donc encore dépasser l’intervalle de 40 ms.

Les gains concernent principalement les dessins denses. Un petit dessin conserve un coût fixe de synchronisation. Lors d’un essai parallèle avec d’autres processus Blender actifs, le cas à un seul trait est passé de 2,46 à 5,52 ms sur 5.3.1. Ce surcoût possible mérite d’être surveillé. Les résultats varient selon le processeur, la charge de la machine, les modificateurs et le contenu du projet.

## Limites de la vérification

Les contrôles de présence combinent des données Blender natives avec des événements ou états de fenêtre simulés. Le confort visuel, le dessin au stylet, les interactions avec d’autres extensions, le rendu des superpositions par le GPU et une connexion Internet entre deux domiciles restent à tester séparément. La synchronisation de la tête de lecture transmet des positions échantillonnées. Les caches des simulations restent locaux. Pour les exclusions par outil, consultez le [guide](fr.md#limites-de-cette-version).

Les [commandes de reproduction](development.md#headless-checks) et la [vérification de compatibilité](../.github/workflows/compatibility.yml) sont publiques. La détection automatique des nouvelles séries peut signaler une incompatibilité nécessitant un correctif.
