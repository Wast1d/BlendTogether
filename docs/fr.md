# BlendTogether en français

[Tests de la version 0.4.0](verification-0.4.0-fr.md) · [Mesures de fluidité de la version 0.3.0](verification-0.3.0-fr.md)

[ZIP à installer](https://github.com/Wast1d/BlendTogether/releases/download/v0.4.0/blend_together-0.4.0.zip) · [Tests de compatibilité](https://github.com/Wast1d/BlendTogether/actions/workflows/compatibility.yml) · [Code source](../README.md)

**Version 0.4.0 alpha.** Installez la version 0.4.0 sur chaque poste et mettez également le relais autonome à jour. Un ancien relais ignore les nouvelles coordonnées de caméra et de pointeur. Travaillez sur des copies séparées et gardez une sauvegarde. À la connexion, les données du salon peuvent remplacer les objets, maillages et matériaux homonymes en mémoire.

## Installer et se connecter

1. Téléchargez le ZIP de la version publiée et gardez-le compressé. Dans **Édition → Préférences → Obtenir des extensions**, ouvrez le menu en haut à droite et choisissez **Installer depuis le disque**. Sélectionnez le ZIP, puis activez BlendTogether.
2. Autorisez l’accès en ligne dans **Préférences → Système**. Tout le groupe utilise la même série de Blender, par exemple 5.3.x. Les correctifs peuvent différer. Une instance 4.5 ne peut pas rejoindre un salon 5.3.
3. Ouvrez la même scène sur chaque poste, avec les mêmes images et groupes de nœuds. Intégrez les ressources au fichier de départ si nécessaire. Commencez en mode Objet.
4. Dans la vue 3D ou l’éditeur de shaders, appuyez sur **N → Together** et entrez votre pseudo.
5. L’hôte indique l’adresse IPv4 de son interface VPN ou de son réseau local privé. Pour deux instances sur le même PC, conservez **127.0.0.1**. Cliquez sur **Créer un salon**, puis **Copier l’invitation**.
6. Transmettez l’invitation en privé. Chaque invité clique sur **Coller l’invitation**, puis **Rejoindre le salon**. Le port TCP par défaut est 9045. Si nécessaire, autorisez-le sur le réseau privé choisi uniquement.
7. Avant de quitter, vérifiez les changements, les alertes et les objets ignorés. Chacun enregistre sa propre copie. Fermer le salon coupe la connexion de tous les participants et efface l’état du relais.

**Relais autonome.** Si un relais est déjà en marche, tout le monde choisit **Coller l’invitation → Rejoindre le salon**. Le premier participant fournit la scène de départ. Attendez la révision 1 avant de transmettre les invitations. L’adresse locale peut différer de l’adresse publique. Avec l’hébergement intégré, le champ IP publique permet de changer l’adresse copiée dans l’invitation. Il ne configure pas la box.

**Sécurité.** Le relais chiffre les connexions réseau avec TLS. Un certificat est créé à chaque démarrage. L’invitation contient son empreinte et une clé secrète qui autorise la modification de la scène. Partagez-la en privé. Seul l’hôte réseau a besoin d’OpenSSL ou de Git pour Windows. Les connexions sur le même PC en 127.0.0.1 peuvent rester en clair. Privilégiez un VPN privé et invitez uniquement des personnes de confiance.

## Voir son partenaire

Dans **N → Together**, les options **Partager ma vue** et **Partager mes curseurs** sont activées par défaut. Vous pouvez les désactiver avant la connexion ou en cours de session. Les boutons **Vues** et **Curseurs** permettent de masquer les repères reçus. Dans la vue 3D, conservez les superpositions de Blender activées.

- **Caméra.** Un cadre coloré indique où votre partenaire regarde. Cliquez sur l’icône de caméra à côté de son pseudo pour reprendre son orientation, son centre de vue et sa distance une seule fois. Cette commande laisse la caméra de rendu en place. Le cadrage peut varier selon la focale et la taille de l’écran.
- **Souris.** Le pointeur porte le pseudo de son propriétaire. Sa position suit la surface visée ou le plan de dessin Grease Pencil. Dans le vide, le calcul utilise la profondeur du centre de la vue. L’accrochage à un trait existant est approximatif. Dans les éditeurs d’images et de nœuds, ouvrez la même image ou le même graphe.
- **Écriture.** Dans l’éditeur de texte, ouvrez un bloc de texte du même nom et de même contenu pour voir le point d’insertion, la ligne et la colonne. L’extension transmet les coordonnées et un identifiant de correspondance. Les frappes, les chemins de fichiers et le contenu de cet éditeur restent locaux. Pour un objet Texte 3D, le texte est partagé à la sortie du mode Édition. Blender n’expose pas son curseur d’insertion 3D.

Ces repères sont temporaires. Ils disparaissent après déconnexion ou expiration et ne sont enregistrés ni dans le fichier ni dans le rendu.

## Dessiner ensemble avec Grease Pencil

1. Ajoutez un objet **Grease Pencil**. Choisissez un calque visible et déverrouillé, puis placez-vous tous les deux sur la même image de la chronologie.
2. Passez en mode Dessin. Tracez un trait chacun, puis relâchez le stylet. Chaque trait terminé apparaît chez l’autre. Vous pouvez rester en mode Dessin pour recevoir les modifications.
3. Effacez un trait ou changez la couleur du matériau. Les effacements, les calques et les images clés se transmettent dans les deux sens. La position de lecture de la chronologie reste locale.
4. Si les deux personnes ajoutent des traits au même dessin sans toucher aux traits existants, les ajouts peuvent fusionner. Coordonnez les effacements, le changement d’ordre des calques et l’édition des mêmes traits. Sortez des modes Édition ou Sculpture pour recevoir les changements en attente.

Les dessins acceptent jusqu’à 128 calques, 4 096 images clés, 500 000 points et 32 768 traits, dans la limite de taille du salon. Sur Blender 4.2, la limite est de 16 384 traits et 8 192 points par trait. Les annotations, les masques, les groupes de calques, le parentage, les poids, les attributs personnalisés, les courbes non polygonales et les dessins partagés entre plusieurs images restent exclus. Les fichiers de pinceaux et de textures propres aux matériaux Grease Pencil restent locaux.

## Un premier essai à deux

Sur le cube de départ, une personne modifie la rugosité du shader Principled BSDF et l’autre son paramètre métallique. Les deux valeurs doivent se retrouver sur les deux postes. Sur un maillage plus dense, essayez ensuite de sculpter deux zones distinctes. Terminez votre geste pour laisser passer les changements distants. Les transformations d’objets en cours sont visibles chez votre partenaire. Si vous annulez avec Échap, l’objet reprend sa position initiale sur les deux postes.

**Réglage de la fluidité.** L’intervalle par défaut est de **0,04 s**. Vous pouvez le modifier dans le panneau Together sans quitter le salon. Essayez 0,08 s si la scène est lourde. Le délai réel dépend de la scène, de Blender et de la connexion.

**Tester une lattice.** Ajoutez une lattice autour du cube. Sur le cube, ajoutez le modificateur **Lattice**, puis choisissez la cage comme cible. Sélectionnez la cage et déplacez quelques points en mode Édition. L’autre personne doit voir le cube se déformer. Si elle modifie aussi la cage, revenez en mode Objet pour intégrer ses changements. Les points distincts peuvent fusionner. Confiez les changements de résolution à une seule personne à la fois.

**Tester un maillage.** Sur un cube sans clés de forme ni groupes de sommets, effectuez une extrusion, une subdivision ou un changement d’UV. Votre partenaire reçoit les opérations terminées pendant que vous restez en mode Édition. Pour recevoir ses modifications sur le même maillage, revenez en mode Objet.

Deux personnes peuvent modifier des sommets distincts du même maillage. Si elles modifient exactement le même sommet ou le même champ avant de recevoir le changement de l’autre, la première version acceptée par le relais a priorité. Une modification de topologie concerne le maillage entier. Réservez ce travail à une seule personne à la fois. Les masques, les calques d’attributs, les dégradés et les piles de modificateurs se synchronisent comme des ensembles.

## Limites de cette version

- Les transformations, objets courants, matériaux, nœuds de shaders, UV, couleurs, masques, groupes de faces, lumières et caméras sont couverts en partie. Consultez le [tableau détaillé](../README.md#what-travels).
- **Lattices** jusqu’à 32 000 points, avec interpolation, poids et modificateur sur les maillages. Les cages avec clés de forme ou données pondérées partagées restent exclues.
- **Maillages en mode Édition** jusqu’à 50 000 sommets, 100 000 arêtes, 50 000 faces, 200 000 coins et 16 Mio de couches. Au-delà, ou avec des groupes de sommets ou Multires, revenez en mode Objet. La géométrie des clés de forme et les normales personnalisées restent exclues.
- **Courbes et texte** après la sortie du mode Édition. Les courbes Bézier, NURBS et polylignes classiques, le texte formaté et les matériaux sont pris en charge. Installez les mêmes polices sur les deux postes. Les surfaces, les profils personnalisés et les textes à plusieurs cadres restent locaux.
- **Modificateurs** avec une sélection de réglages pour 30 familles sur les maillages, dont Boolean, Curve, Shrinkwrap et Simple Deform. Certains réglages de Geometry Nodes sont partagés si le modificateur et son groupe existent déjà des deux côtés. Les textures et collections référencées doivent exister localement.
- **Dyntopo** conserve un maillage interne pendant la sculpture. Cliquez sur **Publier et quitter Dyntopo** ou désactivez Dyntopo pour le partager. Une seule personne doit modifier la topologie d’un maillage à la fois.
- **Multires** transmet la géométrie au niveau le plus détaillé puis réapplique les déplacements. Utilisez un seul modificateur Multires sur un maillage non partagé, avec données intégrées. Revenez en mode Objet pour recevoir les changements. Limites de 8 niveaux et de 2 millions de sommets évalués. La suppression de niveaux reste locale.
- **Rigging** prend en charge les os, les poses, la hiérarchie, l’IK, les contraintes d’os courantes et les poids. Gardez l’armature visible et sélectionnable. Revenez en mode Objet pour les changements de structure et de poids. Les collections d’os et les scripts de rig restent locaux.
- **Animation** partage les courbes de l’action active, par canal. Les pilotes, pistes NLA, courbes modifiées ou échantillonnées et la lecture synchronisée restent exclus. Une animation de clé de forme nécessite une clé identique sur chaque poste.
- **Partager les textures** est activé par défaut. L’extension échange les pixels des images fixes référencées par les shaders, par tuiles de 128 × 128. Les copies reçues sont intégrées au fichier. Le premier changement distant conserve une copie de l’image d’origine. Enregistrez vous-même les images sources peintes localement. Limite de 4096 pixels par côté en 8 bits, 2048 en flottant et 32 Mio encodés par image. Les UDIM, vidéos et séquences restent exclus. Désactiver l’option coupe la publication et l’application des pixels sur ce poste. Le relais transmet toujours les données du salon à tous les membres.
- Les interfaces de groupes, les graphes Geometry Nodes, les simulations et l’historique d’annulation ne sont pas transmis.
- Les noms servent à reconnaître les données de départ. Évitez les créations et renommages simultanés portant le même nom. Les objets retirés à distance sont dissociés et conservés avec un utilisateur fictif.
- Le salon reste en mémoire et accepte jusqu’à 32 connexions. Son état sérialisé doit rester sous 64 Mio. Cette taille diffère de celle du fichier .blend. Le débit réel dépend de la scène et du réseau.
- Si une modification est ignorée ou qu’un conflit apparaît, comparez les fichiers avant de sauvegarder. En cas de divergence, repartez de copies d’une scène validée ensemble.

La [suite headless](https://github.com/Wast1d/BlendTogether/actions/workflows/compatibility.yml) cherche chaque semaine les correctifs stables des séries à partir de Blender 4.2. Elle signale les régressions. Une évolution de l’API Blender peut nécessiter un correctif de l’extension.
