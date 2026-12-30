# BlendTogether en français

[ZIP à installer](https://github.com/Wast1d/BlendTogether/releases/download/v0.1.0/blend_together-0.1.0.zip) · [Tests de compatibilité](https://github.com/Wast1d/BlendTogether/actions/workflows/compatibility.yml) · [Code source](../README.md)

**Version 0.1.0 alpha.** Chacun travaille sur sa propre copie du même fichier Blender. Gardez une sauvegarde séparée. À la connexion, les données du salon peuvent remplacer les objets, maillages et matériaux homonymes en mémoire.

## Installer et se connecter

1. Téléchargez le ZIP de la version publiée et gardez-le compressé. Dans **Édition → Préférences → Obtenir des extensions**, ouvrez le menu en haut à droite et choisissez **Installer depuis le disque**. Sélectionnez le ZIP, puis activez BlendTogether.
2. Autorisez l’accès en ligne dans **Préférences → Système**. Tout le groupe utilise la même série de Blender, par exemple 5.3.x. Les correctifs peuvent différer. Une instance 4.5 ne peut pas rejoindre un salon 5.3.
3. Ouvrez la même scène sur chaque poste, avec les mêmes images et groupes de nœuds. Intégrez les ressources au fichier de départ si nécessaire. Commencez en mode Objet.
4. Dans la vue 3D ou l’éditeur de shaders, appuyez sur **N → Together** et entrez votre pseudo.
5. L’hôte indique l’adresse IPv4 de son interface VPN ou de son réseau local privé. Pour deux instances sur le même PC, conservez **127.0.0.1**. Cliquez sur **Créer un salon**, puis **Copier l’invitation**.
6. Transmettez l’invitation en privé. Chaque invité clique sur **Coller l’invitation**, puis **Rejoindre le salon**. Le port TCP par défaut est 9045. Si nécessaire, autorisez-le sur le réseau privé choisi uniquement.
7. Avant de quitter, vérifiez les changements, les alertes et les objets ignorés. Chacun enregistre sa propre copie. Fermer le salon coupe la connexion de tous les participants et efface l’état du relais.

**Sécurité.** Le jeton donne le droit de modifier la scène. Les échanges TCP circulent en clair. Réservez le salon à des personnes de confiance et utilisez un VPN chiffré entre sites. N’ouvrez jamais ce port directement sur Internet. L’extension n’enregistre pas automatiquement votre fichier.

## Un premier essai à deux

Sur le cube de départ, une personne modifie la rugosité du shader Principled BSDF et l’autre son paramètre métallique. Les deux valeurs doivent se retrouver sur les deux postes. Sur un maillage plus dense, essayez ensuite de sculpter deux zones distinctes. Terminez votre geste pour laisser passer les changements distants. En mode Édition, revenez en mode Objet pour envoyer le résultat.

Deux personnes peuvent modifier des sommets distincts du même maillage. Si elles modifient exactement le même sommet ou le même champ avant de recevoir le changement de l’autre, la première version acceptée par le relais a priorité. Une modification de topologie concerne le maillage entier. Réservez ce travail à une seule personne à la fois. Les masques, les calques d’attributs, les dégradés et les piles de modificateurs se synchronisent comme des ensembles.

## Limites de cette version

- Les transformations, objets courants, matériaux, nœuds de shaders, UV, couleurs, masques, groupes de faces, lumières et caméras sont couverts en partie. Consultez le [tableau détaillé](../README.md#what-travels).
- La sculpture utilise le maillage de base à topologie fixe. Dyntopo, Multires et les clés de forme sont exclus. Les opérations du mode Édition ne sont partagées qu’une fois terminées.
- Les fichiers de textures, la peinture d’images, les interfaces de groupes, les graphes Geometry Nodes, les squelettes, les animations, les simulations et l’historique d’annulation ne sont pas transmis.
- Les noms servent à reconnaître les données de départ. Évitez les créations et renommages simultanés portant le même nom. Les objets retirés à distance sont dissociés et conservés avec un utilisateur fictif.
- Le salon reste en mémoire et accepte jusqu’à 32 connexions. Son état sérialisé doit rester sous 64 Mio. Cette taille diffère de celle du fichier .blend. Le débit réel dépend de la scène et du réseau.
- Si une modification est ignorée ou qu’un conflit apparaît, comparez les fichiers avant de sauvegarder. En cas de divergence, repartez de copies d’une scène validée ensemble.

La [suite headless](https://github.com/Wast1d/BlendTogether/actions/workflows/compatibility.yml) cherche chaque semaine les correctifs stables des séries à partir de Blender 4.2. Elle signale les régressions. Une évolution de l’API Blender peut nécessiter un correctif de l’extension.
