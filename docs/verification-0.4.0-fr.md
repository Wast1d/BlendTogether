# BlendTogether 0.4.0 · Vérification de la collaboration

Les tests ont été exécutés sous Windows x64, en arrière-plan avec `-b --factory-startup`. Chaque scénario à deux utilise deux processus Blender et un relais temporaire sur l’adresse locale 127.0.0.1. Les deux participants exécutent la même série de Blender.

| Version de Blender | ZIP installé et activé | Scénarios à deux réussis | Grease Pencil |
| --- | --- | ---: | --- |
| 4.2.23 | Oui | 7 sur 7 | API historique |
| 4.3.2 | Oui | 7 sur 7 | API moderne |
| 4.4.3 | Oui | 7 sur 7 | API moderne |
| 4.5.18 | Oui | 7 sur 7 | API moderne |
| 5.0.1 | Oui | 7 sur 7 | API moderne |
| 5.1.2 | Oui | 7 sur 7 | API moderne |
| 5.2.6 | Oui | 7 sur 7 | API moderne |
| 5.3.1 | Oui | 7 sur 7 | API moderne et rejeu d’un geste de pinceau natif |

Les 31 tests Python ont réussi, y compris les contrôles du format des coordonnées, de la présence temporaire, des modifications simultanées et des effacements concurrents.

## Caméra, souris et écriture

- Le [scénario à deux](../tests/blender_presence_peer.py) part de coordonnées connues dans une fenêtre Blender. Il vérifie la position sur le cube, sa projection chez le partenaire, la reprise de la vue sans mouvement de la caméra de rendu, le masquage volontaire des données envoyées et la disparition des repères après déconnexion. La révision de la scène reste inchangée.
- Les [essais de projection](../tests/blender_views.py) couvrent les vues en perspective et orthographiques, les surfaces, le plan de dessin Grease Pencil, les changements de point de vue et la géométrie des repères.
- Les [essais de curseur](../tests/blender_cursor.py) contrôlent l’observateur de souris, les coordonnées du graphe et de l’image, ainsi que la distinction entre la souris et le point d’insertion dans un bloc de texte. Les positions des caractères et les changements de zoom sont simulés pour les éditeurs dont la mise en page nécessite un affichage. Les frappes et le contenu du bloc de texte restent locaux.

## Grease Pencil

Le [scénario de dessin](../tests/blender_ink_peer.py) vérifie que le second artiste rejoint une scène contenant déjà un dessin, reçoit les matériaux et peut ajouter un trait. Le premier efface un trait et modifie la couleur. Le second crée un calque et une image clé. Les deux ajoutent ensuite des traits à partir de la même révision. Les deux ajouts doivent être présents sur chaque poste avant l’effacement final du second artiste. Les deux participants restent en mode Dessin pendant les échanges.

Les [tests modernes](../tests/blender_pencil.py) et [historiques](../tests/blender_legacy.py) contrôlent aussi les dessins natifs, les tailles de points, les couleurs, les modifications de calques, la sélection et les données invalides. Sur Blender 5.3.1, le test moderne rejoue également un geste du pinceau Grease Pencil. Les autres versions utilisent les données natives des dessins.

## Autres contrôles et limites

Les cinq autres scénarios à deux couvrent les maillages et shaders, les armatures et textures, Dyntopo et Multires, les transformations annulées et la modélisation avec lattice. Les [instructions de reproduction](development.md) détaillent les commandes.

Les essais headless vérifient les données, les projections et le transport. Le rendu des repères sur un écran réel, un stylet physique, la latence Internet et les configurations multi-écrans restent à évaluer en pratique. Les traits sont transmis à la fin du geste. L’éditeur de texte partage le curseur d’insertion. Le curseur interne des objets Texte 3D reste local. Voir les [réglages et limites](fr.md).
