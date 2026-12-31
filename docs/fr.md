# BlendTogether en français

[Tests de la version 0.8.2](verification-0.8.2-fr.md) · [Mesures de fluidité de la version 0.3.0](verification-0.3.0-fr.md)

[ZIP à installer](https://github.com/Wast1d/BlendTogether/releases/download/v0.8.2/blend_together-0.8.2.zip) · [Tests de compatibilité](https://github.com/Wast1d/BlendTogether/actions/workflows/compatibility.yml) · [Code source](../README.md)

**Version 0.8.2 alpha.** Installez la version 0.8.2 sur chaque poste pour synchroniser les groupes du compositeur et les premiers masques de sculpture. Le relais autonome reste identique à celui de la 0.8.0. Utilisez le protocole 6 et la même série majeure et mineure de Blender. Travaillez sur des copies séparées et gardez une sauvegarde. À la connexion, les données du salon peuvent remplacer les objets, maillages et matériaux homonymes en mémoire.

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

## Choisir les données à partager

Chaque personne choisit ces trois options dans **N → Together** avant de se connecter. Elles sont désactivées par défaut.

- **Partager la tête de lecture** transmet l’image et la fraction d’image. Une personne peut faire défiler la scène ou lancer la lecture. Les autres suivent les positions reçues. La cadence dépend du réseau et de Blender.
- **Partager format et cadence** synchronise la résolution, le pourcentage, le rapport des pixels, la transparence du film, la fréquence, la plage et le pas des images. Le moteur, le périphérique et le chemin de sortie restent locaux.
- **Partager le texte Notes** synchronise un seul bloc interne nommé exactement `Notes`. Créez-le dans l’éditeur de texte du premier participant. Les modifications de lignes distinctes peuvent fusionner si le nombre de lignes reste identique. Lors du premier remplacement, le destinataire conserve une copie du texte local non vide si son contenu diffère. L’extension exclut les fichiers externes, les modules enregistrés et les textes en mode Live Edit. Limite de 256 Kio et 8 192 lignes.

**Tout le salon reçoit les données publiées.** Ces options contrôlent la publication et l’application locales. Gardez les informations confidentielles hors de Notes et n’exécutez jamais un texte reçu.

## Voir son partenaire

Dans **N → Together**, les options **Partager ma vue** et **Partager mes curseurs** sont activées par défaut. Vous pouvez les désactiver avant la connexion ou en cours de session. Les boutons **Vues** et **Curseurs** permettent de masquer les repères reçus. Dans la vue 3D, conservez les superpositions de Blender activées.

- **Caméra.** Un cadre coloré indique où votre partenaire regarde. Cliquez sur l’icône de caméra à côté de son pseudo pour reprendre son orientation, sa projection, sa focale et son centre de vue une seule fois. Cette commande laisse la caméra de rendu en place. Le cadrage peut varier selon le capteur, le décalage de la caméra, le zoom et la taille de la fenêtre.
- **Souris.** Le pointeur porte le pseudo de son propriétaire. Sa position suit la surface visée ou le plan de dessin Grease Pencil. Dans le vide, le calcul utilise la profondeur du centre de la vue. L’accrochage à un trait existant est approximatif. Dans les éditeurs d’images et de nœuds, ouvrez la même image ou le même graphe.
- **Écriture.** Dans l’éditeur de texte, ouvrez un bloc de texte du même nom et de même contenu pour voir le point d’insertion, la ligne et la colonne. L’extension transmet les coordonnées et un identifiant de correspondance. Les frappes et les chemins restent locaux. Seule l’option distincte de partage de Notes transmet du contenu. Pour un objet Texte 3D, le texte est partagé à la sortie du mode Édition. Blender n’expose pas son curseur d’insertion 3D.

Ces repères sont temporaires. Ils disparaissent après déconnexion ou expiration et ne sont enregistrés ni dans le fichier ni dans le rendu.

## Dessiner ensemble avec Grease Pencil

1. Ajoutez un objet **Grease Pencil**. Choisissez un calque visible et déverrouillé, puis placez-vous tous les deux sur la même image de la chronologie.
2. Passez en mode Dessin. Tracez un trait chacun, puis relâchez le stylet. Chaque trait terminé apparaît chez l’autre. Vous pouvez rester en mode Dessin pour recevoir les modifications.
3. Effacez un trait ou changez la couleur du matériau. Les effacements, les calques et les images clés se transmettent dans les deux sens. La tête de lecture reste locale sauf si vous activez son partage.
4. Un point modifié transmet seulement le trait concerné. Les ajouts simultanés et les modifications de traits distincts peuvent fusionner. Coordonnez les effacements, le changement d’ordre des calques et l’édition des mêmes traits. Sortez des modes Édition ou Sculpture pour recevoir les changements en attente.

Les dessins acceptent jusqu’à 128 calques, 4 096 images clés, 500 000 points et 32 768 traits, dans la limite de taille du salon. Sur Blender 4.2, la limite est de 16 384 traits et 8 192 points par trait. Les annotations, les masques, les groupes de calques, le parentage, les poids, les attributs personnalisés, les courbes non polygonales et les dessins partagés entre plusieurs images restent exclus. Les fichiers de pinceaux et de textures propres aux matériaux Grease Pencil restent locaux.

## Un premier essai à deux

Sur le cube de départ, une personne modifie la rugosité du shader Principled BSDF et l’autre son paramètre métallique. Les deux valeurs doivent se retrouver sur les deux postes. Sur un maillage plus dense, essayez ensuite de sculpter deux zones distinctes. Terminez votre geste pour laisser passer les changements distants. Les transformations d’objets en cours sont visibles chez votre partenaire. Si vous annulez avec Échap, l’objet reprend sa position initiale sur les deux postes.

**Réglage de la fluidité.** L’intervalle par défaut est de **0,04 s**. Vous pouvez le modifier dans le panneau Together sans quitter le salon. Essayez 0,08 s si la scène est lourde. Le délai réel dépend de la scène, de Blender et de la connexion.

**Tester une lattice.** Ajoutez une lattice autour du cube. Sur le cube, ajoutez le modificateur **Lattice**, puis choisissez la cage comme cible. Sélectionnez la cage et déplacez quelques points en mode Édition. L’autre personne doit voir le cube se déformer. Si elle modifie aussi la cage, revenez en mode Objet pour intégrer ses changements. Les points distincts peuvent fusionner. Confiez les changements de résolution à une seule personne à la fois.

**Modifier le même maillage.** Sélectionnez le même cube sur les deux postes et appuyez chacun sur **Tab**. Déplacez deux sommets distincts, puis essayez **G X** et **G Y** sur le même sommet. Vous pouvez rester en mode Édition tous les deux. Chaque artiste conserve sa sélection et ses épingles UV. Pour un maillage sans clés et à indices stables, l’aperçu parcourt le maillage par lots de 16 384 sommets en commençant par la zone du sommet actif. La validation ou l’annulation du geste déclenche une lecture complète. Les modifications reçues pendant votre propre geste attendent sa validation ou son annulation.

**Travailler sur un personnage.** Préparez des clés de forme relatives et un groupe de sommets sur un maillage utilisé par un seul objet. Sélectionnez chacun une clé, par exemple Sourire ou Clignement, puis passez en mode Édition. Déplacez un point chacun ou attribuez des poids différents à deux points du même groupe. Vous gardez votre clé active et vos sélections. Les modifications des clés sont envoyées entre deux gestes. Les ajouts et suppressions de groupes sont aussi pris en charge.

**Sculpter à deux.** Sur une topologie fixe, les deux artistes peuvent créer le premier masque en parallèle sur des zones séparées. Des groupes de faces créés sur deux régions distinctes restent séparés, même si Blender leur a attribué le même numéro. En cas d’effacement du masque, les nouveaux points peints sur des zones auparavant vierges peuvent être conservés. Coordonnez les coups sur une même zone et les changements de topologie.

**Déformer un modèle sculpté.** Utilisez un modificateur Multires unique avec ses données intégrées. Les deux personnes peuvent modifier la cage de base en mode Édition. Si une personne sculpte, l’autre peut recevoir les détails du coup de brosse terminé en restant en mode Édition. Les clés relatives et les groupes peuvent être présents sur ce même objet. Pour modifier la topologie ensemble, sélectionnez **Basis** et extrudez deux faces opposées. Terminez chaque geste pour voir les modifications de votre partenaire. Gardez les mêmes niveaux, groupes, clés et relations entre clés pendant les opérations de topologie.

**Travailler dans le compositeur.** Préparez deux nœuds, par exemple Exposition et Luminosité/Contraste. Une personne règle l’exposition pendant que l’autre modifie le contraste. Les valeurs se combinent si le graphe reste compatible. Un branchement qui créerait une boucle lors de la fusion déclenche un conflit. Vous pouvez placer ces nœuds dans des groupes imbriqués. Gardez un seul utilisateur par groupe. Les noms des blocs de données des sous-groupes restent locaux. Activez le partage de textures sur chaque poste pour envoyer les images fixes du graphe, y compris dans les sous-groupes.

Les axes d’un sommet et les canaux des coordonnées UV, couleurs et masques se combinent indépendamment. Deux extrusions sur des faces opposées ou des suppressions dans des zones distinctes peuvent aussi fusionner. Les sommets restants doivent être identifiables sans ambiguïté. Réservez les opérations sur la même zone, la réorganisation des sommets et le remaillage à une seule personne à la fois.

**En cas de conflit**, la première modification acceptée par le relais reste prioritaire sur la coordonnée ou la géométrie incompatible. Le panneau signale le conflit. Lors du premier conflit récupérable sur un maillage, l’extension conserve une copie locale **BT Conflict - …**. Pour la consulter, sauvegardez sous un autre nom, déconnectez-vous, ajoutez un objet maillé et choisissez la copie dans la liste des données de maillage, onglet au triangle vert. Elle reste hors du salon. Elle conserve le maillage de base et, si disponibles, ses clés, ses poids et ses grilles Multires intégrées. Pour voir le relief, ajoutez un modificateur Multires sur l’objet de secours. La pile de modificateurs, les animations et l’historique des changements suivants ne sont pas inclus.

## En cas de coupure

Gardez le fichier ouvert sur la même scène. Après une coupure temporaire, le panneau affiche **Reconnexion**. L’extension effectue jusqu’à six tentatives espacées et vérifie l’identité du salon. Elle vérifie aussi si le relais avait déjà enregistré le dernier envoi avant de combiner les changements locaux et distants. La priorité habituelle s’applique en cas de conflit. La valeur en millisecondes mesure l’aller-retour avec le relais, y compris le temps d’attente du minuteur Blender.

Si les tentatives échouent, sauvegardez une copie séparée avant de vous reconnecter manuellement. Un relais redémarré crée un nouveau salon. Son état précédent reste perdu s’il n’a pas été sauvegardé sur un poste.

## Limites de cette version

- Les transformations, objets courants, matériaux, nœuds de shaders, UV, couleurs, masques, groupes de faces, lumières et caméras sont couverts en partie. Consultez le [tableau détaillé](../README.md#what-travels).
- **Lattices** jusqu’à 32 000 points, avec interpolation, poids et modificateur sur les maillages. Les cages avec clés de forme ou données pondérées partagées restent exclues.
- **Maillages en mode Édition** jusqu’à 250 000 sommets, 500 000 arêtes, 250 000 faces, 1 million de coins et 64 Mio de couches. Toutes les limites se cumulent avec celle du salon. Les normales personnalisées restent exclues.
- **Fusion de deux changements de topologie** sur des zones séparées d’un maillage, jusqu’à 250 000 sommets, 500 000 arêtes, 250 000 faces, 1 000 000 de coins et 32 Mio de couches. Le maillage doit appartenir à un seul objet pour fusionner les groupes, les clés relatives et le relief Multires. Les coordonnées des clés de chaque version doivent tenir dans 32 Mio pour cette fusion. Ces limites s’appliquent aussi au résultat de la fusion. Sur les maillages denses, surtout avec Multires, Blender peut rester occupé plusieurs dizaines de secondes. Attendez la fin de la synchronisation sur les deux postes avant de continuer. Les sommets conservés doivent rester identifiables. Des changements simultanés sur une même zone peuvent déclencher un conflit.
- **Clés de forme** en mode Édition sur une structure existante, dans la limite de 512 clés et 8 millions de points cumulés par maillage. Revenez en mode Objet pour modifier l’ordre ou les dépendances des clés. Les minutages absolus personnalisés restent locaux. Une suppression distante de clés non animées crée une copie du maillage nommée `BT Backup - …` avec utilisateur fictif. Sur un maillage à clés animées, seuls les ajouts en fin de liste sont permis pour les changements de structure.
- **Caméra et contraintes** avec sélection de la caméra active, cible de mise au point, copie des transformations, limites, suivi et Child Of. Les piles mixtes contenant une contrainte non prise en charge restent locales.
- **Courbes et texte** après la sortie du mode Édition. Les courbes Bézier, NURBS et polylignes classiques, le texte formaté et les matériaux sont pris en charge. Installez les mêmes polices sur les deux postes. Les surfaces, les profils personnalisés et les textes à plusieurs cadres restent locaux.
- **Modificateurs** avec une sélection de réglages pour 30 familles sur les maillages, dont Boolean, Curve, Shrinkwrap et Simple Deform. L’application d’un modificateur sur un maillage pondéré demande un seul propriétaire et des poids cohérents avec la nouvelle géométrie. Les textures et collections référencées doivent exister localement.
- **Dyntopo** conserve un maillage interne pendant la sculpture. Cliquez sur **Publier et quitter Dyntopo** ou désactivez Dyntopo pour le partager. Confiez la topologie de ce maillage à une seule personne pendant la sculpture adaptative.
- **Multires** transmet la géométrie au niveau le plus détaillé puis réapplique les déplacements. Utilisez un seul modificateur Multires sur un maillage non partagé, avec données intégrées. Revenez en mode Objet pour changer le nombre de niveaux. Limites de 8 niveaux et de 2 millions de sommets évalués. La suppression de niveaux reste locale.
- **Rigging** prend en charge les os, les poses, la hiérarchie, l’IK, les contraintes d’os courantes et les poids. Gardez l’armature visible et sélectionnable. Revenez en mode Objet pour les changements de structure osseuse ou de modificateur Armature. Les poids sont modifiables en mode Édition. Les collections d’os et les scripts de rig restent locaux.
- **Animation** partage les courbes de l’action active, par canal. Après une coupure, les réglages non animés peuvent être récupérés même si vous avez changé d’image en travaillant hors ligne. Les pilotes, pistes NLA et courbes modifiées ou échantillonnées restent exclus.
- **Compositing** avec les nœuds natifs pris en charge, les liens, les valeurs, les cadres et les effets de Blender 5.3. Limites de 512 nœuds par scène, 16 effets, 8 niveaux et 32 sous-groupes par graphe principal. Les graphes animés ou partagés entre plusieurs propriétaires, les panneaux d’interface, les sorties vers des fichiers, les nœuds personnalisés et les images d’autres scènes restent exclus.
- **Partager les textures** est activé par défaut. L’extension échange les pixels des images fixes référencées par les shaders ou par le compositeur, par tuiles de 128 × 128. Les copies reçues sont intégrées au fichier. Le premier changement distant conserve une copie de l’image d’origine. Enregistrez vous-même les images sources peintes localement. Limite de 4096 pixels par côté en 8 bits, 2048 en flottant et 96 Mio encodés par image. Les UDIM, vidéos et séquences restent exclus. Désactiver l’option coupe la publication et l’application des pixels sur ce poste. Le relais transmet toujours les données du salon à tous les membres.
- **Groupes de shaders et Geometry Nodes** avec création de graphes imbriqués, interfaces simples, liens et entrées des modificateurs de maillage. Les panneaux, scripts, sockets texte, zones de simulation et caches restent exclus. Les références externes peuvent exiger des données locales correspondantes.
- **Physique** avec corps rigides actifs et passifs, réglages du monde, gravité et une sélection des réglages de tissu, corps souple et collision. Un modificateur par type. Chaque poste calcule sa simulation. Les caches, les simulations précalculées et l’historique d’annulation restent locaux.
- Les noms servent à reconnaître les données de départ. La reconnexion au même salon depuis la même scène restée ouverte retrouve les objets déjà partagés. Une réouverture du fichier ou un redémarrage perd cette association. Évitez les créations et renommages simultanés portant le même nom. Les objets retirés à distance sont dissociés et conservés avec un utilisateur fictif.
- Le salon reste en mémoire et accepte jusqu’à 32 connexions. Son état sérialisé doit rester sous 256 Mio, avec 64 Kio réservés au message d’accueil. Le traitement peut occuper plusieurs fois ce volume en mémoire. Cette taille diffère de celle du fichier .blend. Le débit réel dépend de la scène et du réseau.
- Si une modification est ignorée ou qu’un conflit apparaît, comparez les fichiers avant de sauvegarder. En cas de divergence, repartez de copies d’une scène validée ensemble.

La [suite headless](https://github.com/Wast1d/BlendTogether/actions/workflows/compatibility.yml) cherche chaque semaine les correctifs stables des séries à partir de Blender 4.2. Elle signale les régressions. Une évolution de l’API Blender peut nécessiter un correctif de l’extension.
