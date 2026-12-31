# Vérification de BlendTogether 0.8.0

Tous les essais locaux ont utilisé Blender en arrière-plan sur Windows x64, avec les paramètres d’usine, des scènes de test et des relais temporaires sur la boucle locale. Il s’agit d’une alpha. Travaillez sur des copies et gardez une sauvegarde indépendante.

## Compatibilité

Le ZIP a été construit avec Blender 5.3.1. La validation, l’installation et l’activation ont été vérifiées dans huit profils isolés. Les deux clients d’un même salon doivent utiliser la même série majeure et mineure de Blender et le protocole 6. Mettez aussi à jour le relais si vous le lancez séparément.

| Blender | Scripts individuels lancés | Scénarios à deux processus | Scénarios supplémentaires à deux ou trois processus |
| --- | ---: | ---: | ---: |
| 4.2.23 | 33 | 15 | 9 |
| 4.3.2 | 33 | 15 | 2 |
| 4.4.3 | 33 | 15 | 2 |
| 4.5.18 | 33 | 15 | 9 |
| 5.0.1 | 33 | 15 | 2 |
| 5.1.2 | 33 | 15 | 2 |
| 5.2.6 | 33 | 15 | 2 |
| 5.3.1 | 33 | 15 | 9 |

Les sorties des scripts et des scénarios ont été contrôlées. Certaines assertions dépendent des possibilités de la version de Blender, notamment pour le Grease Pencil historique et la répétition de coups de brosse. Les 38 tests Python du relais, du transport et de la réplication passent aussi. Les [commandes de reproduction](development.md) et le [workflow Linux](../.github/workflows/compatibility.yml) sont publics.

## Ce qui a été vérifié

- **Édition simultanée.** Deux instances de Blender partent d’une même révision, extrudent deux faces opposées puis suppriment deux faces distinctes. Les deux personnes conservent le mode Édition pendant ces opérations. Un seul objet possède un Multires de niveau 2 avec relief, des clés relatives et des poids. Le test compare les données dans les deux éditeurs, puis les surfaces évaluées après retour en mode Objet. Une autre extrusion est reçue par un client resté en mode Objet.
- **Correspondance des données.** Les essais couvrent les clés actives différentes de Basis, les identifiants internes de clés différents, les groupes dans un ordre différent, les poids, les sélections et épingles UV, la persistance et la réouverture. Un test local reconstruit un maillage de plus de 51 000 sommets avec clés et groupes. Un autre scénario réseau déplace des points sur une cage de 250 000 sommets.
- **Conflits et reconnexion.** Une peinture de poids reçue pendant une extrusion doit suivre la nouvelle topologie. Si un groupe apparaît au même moment, le lot attend. Les essais vérifient aussi un renommage pendant une nouvelle tentative ou une reconnexion, ainsi qu’une copie de secours dont les grilles restituent le relief. Une coupure TLS juste après l’acceptation d’une mise à jour teste la reprise sans double envoi.
- **Multires.** Les comparaisons portent sur des grilles sculptées, des extrusions, des suppressions et un coup de sculpture indépendant d’une opération de topologie. Les essais de transfert utilisent les grilles internes de Blender. Les grilles externes et les empilements de modificateurs avec Multires restent exclus.
- **Compositeur.** Les tests couvrent les graphes de scène de Blender 4.x, les groupes de compositing de 5.x et les effets de 5.3. Ils vérifient aussi l’arrivée différée d’une image, les liens, le refus d’un cycle issu de deux changements simultanés et les réglages indépendants d’exposition et de contraste sur deux clients.
- **Grand transfert.** Une texture RGBA 8 bits de 4 096 × 4 096 pixels aléatoires est publiée puis reçue par un client arrivé plus tard. Le test vérifie l’image intégrée, l’égalité de toutes ses tuiles et la réception d’un pixel modifié. Sur Blender 5.3.1, le premier envoi pèse 89 530 864 octets, puis le changement de tuile 87 494 octets. Un test TLS distinct sous 5.3.1 a envoyé 255 Mio de blocs synthétiques. Le client arrivé ensuite les a reçus à l’identique. Un ajout de 1 Mio dépassant le plafond a été refusé, puis une petite modification de la dernière révision valide a bien été acceptée.
- **Autres familles.** Des scénarios existants vérifient entre autres shaders, groupes de nœuds, modificateurs, déformations par cage, rigging, courbes d’animation, Grease Pencil, physique, Dyntopo, présence et notes. La matrice ne couvre pas chaque opérateur et chaque combinaison de Blender.

## Mesures locales

Médianes mesurées avec Blender 5.3.1 en arrière-plan sur la même machine. Les mesures de texture portent sur sept lectures après chargement du cache. Les chiffres varient selon le matériel et la charge. Ils excluent l’affichage et la latence réseau.

| Opération | 0.7.0 | 0.8.0 |
| --- | ---: | ---: |
| Lecture d’une texture 2K inchangée | 105,25 ms | 40,24 ms |
| Lecture d’une texture 2K après changement d’une tuile | 104,27 ms | 41,41 ms |
| Lecture d’une texture 4K inchangée | Dépasse l’ancienne limite pour cette image | 152,53 ms |
| Déplacement d’un sommet dans une scène de 253 objets | 0,31 ms | 0,28 ms |
| Modification d’une coordonnée UV parmi 160 000 coins | 9,17 ms | 8,88 ms |

## Limites observées

- La fusion simultanée de deux changements de connectivité est plafonnée à 100 000 sommets et nécessite des correspondances non ambiguës. Deux grandes extrusions avec Multires peuvent encore bloquer le fil principal plusieurs secondes. Une sculpture Dyntopo active reste locale jusqu’à sa publication.
- Le salon réserve 64 Kio sur 256 Mio pour l’accueil. Les textures peuvent occuper jusqu’à 96 Mio encodés par image. La RAM nécessaire à l’évaluation, à l’encodage et à la diffusion peut atteindre plusieurs fois la taille transférée.
- Les graphes du compositeur animés, imbriqués, utilisés par plusieurs propriétaires ou contenant des sorties de fichiers restent exclus. Sous 5.3, renommer un effet peut laisser un ancien groupe sans utilisateur jusqu’au nettoyage des données.
- Blender 5.1.2 signale à la fermeture de certains essais de petits blocs mémoire non libérés. Le même type de message apparaît dans un contrôle natif sans l’extension, après une extrusion sur Multires et une réouverture. Ce contrôle ne permet pas d’attribuer tous les blocs au seul Blender. Les assertions fonctionnelles et les codes de sortie ont été contrôlés séparément.
- Ces essais ne mesurent ni le comportement d’un réseau Internet domestique, ni les images par seconde dans l’interface, ni la stabilité d’une session de production de plusieurs heures.
