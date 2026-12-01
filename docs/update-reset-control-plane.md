# Gestion centralisée des mises à jour et réinitialisations

## Portée

Cette spécification accompagne le pilote REM-0022. REM-0021 reste exclu jusqu’à comparaison avec sa sauvegarde. Aucun déploiement n’est déclenché par ces changements.

La fonction complète nécessite deux composants : l’extension Niu Hub Activation (contrôle local et exécution) et le portail NiuSmart (inventaire global, droits root, journal d’opérations et commandes). Le dépôt de l’extension ne contient pas le code PHP du portail; son raccordement devra être livré dans le dépôt NiuSmart.

## Mises à jour

- Une page NiuSmart réservée à root liste toutes les unités actives, y compris celles hors ligne ou exclues de la gestion centralisée. Elle montre les versions installée et disponible et l’état de connexion.
- Root déclenche chaque mise à jour individuellement. Aucun déploiement automatique ne doit s’exécuter en arrière-plan.
- Le portail crée un identifiant d’opération unique et demande au hub en ligne un précontrôle en lecture seule. Le précontrôle vérifie les fichiers et clés de configuration que la version cible modifierait, les inclusions YAML et les ressources nécessaires. Toute incompatibilité ou erreur de lecture renvoie un diagnostic exploitable et bloque l’appel de mise à jour.
- Après précontrôle réussi seulement, le portail appelle l’API Supervisor pour installer la version cible. L’extension ne peut pas intercepter le remplacement de son propre conteneur : le contrôle doit donc précéder l’appel Supervisor, et le portail doit conserver l’opération même lorsque l’extension redémarre.
- Le portail suit le redémarrage et attend un rapport du hub confirmant la version installée. Il enregistre succès ou échec, avec le motif. Un hub hors ligne reste visible; la commande attend sa reconnexion ou est refusée avec un motif clair.
- Root peut désactiver la gestion centralisée d’une unité après échec. Cela ne retire ni l’unité ni ses données; les mises à jour ultérieures sont alors manuelles.

## Réinitialisation

1. Root demande la réinitialisation depuis NiuSmart. Le portail crée une demande liée à l’identifiant stable du hub et envoie la commande.
2. NiuSmart envoie un code de confirmation à root@niusmart.com. Le code est à usage unique, conservé sous forme protégée et expire après huit heures.
3. Root se connecte à l’interface locale du hub par NetBird et saisit le code. Le hub confirme la demande auprès du serveur avant toute suppression.
4. Le hub efface l’activation NiuSmart et les données propres au site, mais conserve NetBird et les éléments strictement nécessaires à sa reconnexion. Il renomme le nœud NetBird avec un nom aléatoire unique, identifiable comme non activé.
5. Le hub rapporte le résultat au portail. Seulement après un accusé de succès, NiuSmart marque l’unité « non activée » et permet de générer un nouveau code d’activation. Si la procédure échoue avant la suppression complète, l’unité conserve son activation et son fonctionnement normal; le portail la garde activée et montre l’erreur.

## Conditions de sécurité et de reprise

- Toutes les commandes sont authentifiées, autorisées pour root côté portail, liées au hub et protégées contre les rejeux avec un identifiant d’opération.
- La confirmation de réinitialisation n’est jamais acceptée depuis le portail seul : la saisie locale via la liaison NetBird est obligatoire.
- La suppression doit être transactionnelle ou conçue avec une phase de préparation et une reprise idempotente. Ne jamais annoncer « terminé » avant vérification de l’état et accusé envoyé à NiuSmart.
- En cas de coupure après suppression mais avant accusé, le hub doit pouvoir reprendre l’envoi de son résultat sans réactiver son ancienne configuration.

## Ordre de validation et de déploiement

1. Terminer l’extension et le raccordement du portail, sans modifier les unités.
2. Installer et valider la version candidate sur REM-0022. Vérifier le fonctionnement courant, puis tester le cycle complet de réinitialisation, désactivation côté portail, génération d’un nouveau code et réactivation.
3. Comparer la configuration et la sauvegarde de REM-0021 avec les changements prévus. N’autoriser sa mise à jour que si le précontrôle confirme la compatibilité.
4. Après réussite sur les deux unités, préparer la mise à jour des autres hubs; garder une confirmation explicite avant le lancement de chaque unité.

Le passage à l’étape suivante dépend du résultat observé de l’étape précédente. Une erreur arrête le déploiement de l’unité concernée et reste visible dans l’historique NiuSmart.


## Isolation de la nouvelle API

- Créer un nouveau fichier PHP versionné pour l’API de la nouvelle version de Niu Hub Activation. Ne pas remplacer ni modifier le point d’entrée actuellement utilisé par les versions antérieures.
- Configurer explicitement l’extension candidate pour appeler cette nouvelle URL. Les anciennes extensions continuent d’appeler leur URL actuelle et gardent leur comportement.
- Garder les actions et validations de l’ancienne API inchangées. La nouvelle API reprend les validations nécessaires, puis ajoute le précontrôle/mise à jour et le flux de réinitialisation avec ses états et accusés.
- Déployer l’extension candidate et le nouveau fichier PHP comme un ensemble cohérent, après revue. Ne pas mettre le nouveau fichier en production pendant le développement ni changer l’URL des hubs existants.
