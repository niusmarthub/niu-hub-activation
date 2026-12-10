# Niu Hub Activation

Ce dépôt contient l’add-on Home Assistant et ses tests Python. Les fichiers cPanel de la version 0.4.2 sont livrés séparément.

## Version 2026.12.10.03

- La page du hub affiche l’état des adaptateurs Bluetooth et de l’intégration Home Assistant. Si un hub activé a besoin du Bluetooth, l’add-on tente de rallumer son unique adaptateur et de réactiver l’intégration si elle était désactivée manuellement.

- Remonte à NiuSmart les changements de noms MQTT même si la valeur du capteur reste identique. Le hub conserve les identifiants des entités utilisées par les associations du portail.
- Active la synchronisation BMS par défaut et affiche son état de configuration. L’ajout automatique des batteries utilise les adresses Bluetooth attribuées à l’unité.
- Conserve la dernière mesure solaire valide pendant une interruption de lecture et affiche son horodatage dans le diagnostic.

## Version 2026.12.10.02

- Le hub récupère le profil privé de son unité sur `hub_provisioning_api.php` au démarrage et toutes les cinq minutes. Il crée ou corrige le compte Mosquitto `niusmart_mqtt`, associe les BMS attribués et utilise leurs noms pour les mesures publiées. L’option solaire active la synchronisation BMS.
- Niu Hub Activation affiche le résultat du secours Tuya Cloud, la remise à zéro et des diagnostics Bluetooth plus précis. La remise à zéro se demande avec le compte root dans Gestion des hubs et se confirme par code sur le hub via NetBird.

### Fichiers cPanel

- Dossier web de NiuSmart. Déployer `web/hub_provisioning_api.php`, `web/hub_inventory_api.php`, `web/hub_management.php`, `web/hub_tuya_cloud_api.php`, `web/hub_reset_api.php` et `web/hub_reset_common.php`.
- Dossier privé `niusmart_private`. Installer `web/smartlife_read_states.py` et créer `hub_provisioning.json` avec des permissions limitées au compte cPanel. Garder ce JSON hors du dossier web.

```json
{
  "_defaults": {
    "router_mqtt_password": "<mot de passe MQTT commun de Smartlink>"
  },
  "ID_SITE": {
    "CODE_UNITE": {
      "router_mqtt_password": "<mot de passe MQTT propre à cette unité>",
      "bms_devices": {
        "00:11:22:33:44:55": "Batterie B1"
      },
      "solar_bluetooth_address": "00:11:22:33:44:66"
    }
  }
}
```

Le mot de passe MQTT défini pour une unité a priorité sur `_defaults`. Sans mot de passe propre à l’unité, chaque hub activé reçoit le réglage commun, même sans entrée pour son site. Les réglages Bluetooth restent propres à chaque unité. Omets `solar_bluetooth_address` si le hub ne voit qu’un seul MPPT-BT02. Une option locale existante sert de secours si sa valeur manque dans la réponse du serveur. Le prélèvement des mesures BMS nécessite que `hub_batch_api.php` annonce déjà la capacité `bms_ble_v1`.

- Base de données. Appliquer `migrations/20261209_site_identifiers.sql` et `migrations/20261209_hub_reset.sql` si elles sont absentes. Le secours Tuya utilise la session Smart Life de l’unité, et la remise à zéro utilise la configuration NetBird et le courriel root décrits ci-dessous.

## Version 2026.12.10.01

- Le numéro de version suit le format `AAAA.MM.JJ.RR`, où `RR` est le numéro de révision de la journée. Mettre à jour `web/hub_inventory_api.php` sur NiuSmart pour que le portail accepte ce format et continue d’accepter les anciennes versions.
- MQTT et Bluetooth sont configurés automatiquement sur les hubs concernés, y compris après une mise à jour. Le hub ajoute les entrées NDIH-432 manquantes et installe BMS BLE lorsqu’il est requis.
- Pour un QX210 déjà configuré, saisir son mot de passe MQTT comme option facultative `router_mqtt_password` dans Niu Hub Activation. L’add-on crée le compte local Mosquitto `niusmart_mqtt` si nécessaire. Les comptes existants sont conservés.
- Le tableau de bord précise les erreurs de lecture Bluetooth du MPPT. Les mesures solaires récentes sont synchronisées en mode ÉCONO toutes les quinze minutes.
- La version corrige la destination des rapports version/numéro de série et retire l’automatisation Dometic standard si son ancienne action REST est indisponible.
- Le hub peut lire les mesures depuis la session Smart Life de NiuSmart et recevoir une demande de remise à zéro confirmée par courriel. Les fichiers à déployer sont décrits dans la section consacrée au portail.

## Version 0.4.10

- Active au démarrage les automatisations NiuSmart livrées avec l’add-on. La migration corrige le modèle 0.4.9 et détecte les conflits de nom ou d’identifiant.
- Affiche les diagnostics LuCI, SIM, trafic cellulaire et ports CAN dans la page locale.
- Attribue aux hubs un numéro de série au format `NIUHUB` suivi de huit lettres majuscules. Un hub déjà activé reçoit son numéro à la prochaine synchronisation réussie.
- Les fichiers cPanel ajoutent la consultation de la version installée et du numéro du hub ainsi que la saisie du numéro de série de l’unité et de son numéro Intertek, réservée à root.

## Version 0.4.2

- L’activation et les clés sont liées au site attribué par NiuSmart. Les événements conservés localement restent liés au site et à l’identité du Hub, y compris après une rotation de clé.
- Le Hub conserve les changements d’état compatibles dans SQLite et les supprime après confirmation de NiuSmart, par lots de 500 événements maximum.
- En mode AUTO, l’activité sur NiuSmart réveille la synchronisation pendant cinq minutes. La file se vide également toutes les 15 minutes en ÉCONO et en priorité sous pression disque. Les fonctions locales continuent.
- Le tableau de bord privilégie la lecture LOCAL. En cas d’échec, le hub peut lire les mesures CLOUD à partir de la session Smart Life du site dans NiuSmart. Une intégration Tuya déjà liée dans Home Assistant demeure une source de secours. La source CACHE affiche la dernière lecture connue pendant au plus 24 heures.

### Activer le secours Smart Life et la remise à zéro sur le portail

- Placer `hub_tuya_cloud_api.php`, `hub_reset_api.php`, `hub_reset_common.php` et la nouvelle version de `hub_management.php` dans le répertoire web de NiuSmart. La page de gestion réutilise `access.php` et `dashboard_site_status.php`.
- Placer `web/smartlife_read_states.py` dans le dossier privé `niusmart_private`. Il utilise la même installation Python et les mêmes sessions par site que l’opération Smart Life existante. Le premier appairage Smart Life se fait dans le portail.
- Exécuter la migration `migrations/20261209_hub_reset.sql`. Dans la configuration PHP privée, définir `NIU_NETBIRD_API_URL` (l’URL HTTPS de l’API, avec le suffixe `/api`) et `NIU_NETBIRD_API_TOKEN` (un jeton autorisé à lire et renommer les pairs). Configurer l’envoi de courriel de `root@niusmart.com` sur le serveur.
- Le compte root demande le code depuis **Gestion des hubs**, puis le saisit sur la page Niu Hub Activation ouverte via l’adresse NetBird. Le code est valide huit heures. Le serveur renomme le pair existant. Le hub efface ensuite l’identité, les fichiers de synchronisation et la file NiuSmart. Il garde l’installation de NetBird, son numéro de série matériel et la configuration générale de Home Assistant. Le portail expire l’ancienne activation et renouvelle la clé du site après réception de la confirmation finale.
- La protection alerte sous 256 Mio libres ou à 75 % de la limite de 256 Mio de la file. Sous 128 Mio libres ou à saturation de la file, la capture suspend les nouvelles écritures d’événements et conserve les événements déjà enregistrés. Les événements refusés sont comptabilisés.
- La compilation GHCR de cette branche cible `linux/arm64` et `linux/amd64` et publie uniquement le tag `0.4.2`.

## Modifications
- Activation : le Hub envoie **uniquement le code d'activation**. NiuSmart genere/attribue `hub_identifier`, retrouve le site, et renvoie la cle API, l'identite et les options. Le PHP rejette les codes expires, inconnus et deja `redeemed`.
- Synchronisation : lit `/homeassistant/niusmart/hub_config.json` et met à jour les options dans `site_config`. Les anciens fichiers restent lisibles.
- Archivage : avant remplacement, copie binaire verifiee dans `/homeassistant/niusmart/archive/hub_hub_config.json` (une seule archive tournante). **L'archive manuelle n'est jamais modifiee.**
- Rotation : `key-update.php` conserve les etapes check/commit/ack. La rotation n'est pas une synchronisation ordinaire.
- Une fois le hub activé, le Supervisor détecte et démarre NetBird. Pour une installation neuve, Niu Hub utilise la clé fournie à l’activation, celle de la section `netbird` ou l’option `netbird_setup_key` de l’add-on. L’option `netbird_repository` permet de choisir le dépôt. Le démarrage du client et sa connexion au réseau NetBird sont deux états distincts.
- Pour configurer la lecture du QX210, ouvrir **Paramètres → Applications → Niu Hub Activation → Configuration**, afficher les options facultatives et saisir `router_username` et `router_password`. L’adresse `router_host` est facultative et utilise `192.168.1.1` par défaut. En l’absence de réglages du routeur dans ces options, l’add-on lit le fichier local `/config/niusmart/router_config.json` s’il existe. Les identifiants LuCI restent sur le hub.
- Le tableau de bord affiche les options NiuSmart et les datapoints reçus ou lus localement. Le suivi de l’énergie publie les mesures de tous les modules dont la description indique un statut électrique, une unité et une échelle. Le profil PJ1103B fournit ces informations lorsqu’elles manquent pour ce produit. NiuSmart associe ensuite les statuts aux fonctions du site.

## 0.3.21 — mesures solaires validées sur REM-0021

- La carte locale affiche les mesures validées, avec leur unité.
- La ligne 9 de L01 fournit les puissances PV et LOAD affichées en watts. La ligne 6 donne la tension LOAD. L’état LOAD provient de la ligne 30 de L02.
- La température de la sonde est publiée comme capteur MQTT.

## 0.3.18 — tableaux solaire et climatisation REM-0021

- La carte solaire affiche l’état LOAD, la température de la sonde et trois mesures dans chacun des groupes Panneau solaire, Batterie et Sortie LOAD.
- Les lectures probables sont signalées sur la carte et en diagnostics MQTT. La production candidate CHG reste une valeur brute. La puissance LOAD confirmée reste disponible en MQTT.
- La carte climatisation affiche une section pour chaque zone Dometic activée. L’état du hub affiche la dernière synchronisation NiuSmart réussie dans le fuseau horaire du site.
- Les lectures locales solaire et climatisation reprennent cinq secondes après la fin du cycle précédent. L’intervalle de synchronisation NiuSmart reste configurable.
- Le test sur le matériel du REM-0021 reste à effectuer.

## 0.3.17 — carte solaire REM-0021

- La carte ECO-WORTHY affiche dix lectures. Tension PV, tension batterie, courant LOAD et puissance LOAD proviennent de L01. Les six autres lectures affichent « À valider ».
- La découverte MQTT publie ces quatre mesures et la température de la sonde comme diagnostic. Le paquet s’installe comme mise à jour de Niu Hub Activation dans son dépôt existant.
- Le test sur le matériel du REM-0021 reste à effectuer.

## 0.3.16 — options et diagnostic REM-0021

- Installez ou mettez à jour Niu Hub Activation. L’application réutilise le service MQTT fourni par le Supervisor et peut demander l’installation de Mosquitto si aucun service ni aucune configuration MQTT existante n’est détecté.
- L’option solaire NiuSmart active le lecteur Bluetooth intégré lorsqu’aucune intégration ECO-WORTHY n’est installée. Sur REM-0021, lorsqu’une intégration est déjà en place, Niu Hub reprend ses mesures et sauvegarde automatiquement le fichier d’origine reconnu avant d’ajouter le diagnostic. Cette modification prend effet au prochain redémarrage de Home Assistant. Un fichier personnalisé différent reste en place.
- Sous **Solaire ECO-WORTHY → Registres Modbus**, le tableau reçoit les 30 valeurs brutes de la dernière lecture valide. Les numéros 01–15 correspondent à L01 et 16–30 à L02. Il n’est pas nécessaire de créer une carte Home Assistant.
- Le nombre de climatiseurs NiuSmart prépare Niu CAN et définit les zones exportées en MQTT. Niu Hub tente de créer l’entrée Niu CAN dès que Home Assistant la reconnaît. Les commandes Dometic passent par les thermostats Niu CAN de Home Assistant.
- La désactivation retire les annonces MQTT créées par Niu Hub pour l’option. Une réduction de deux climatiseurs à un retire R2. La réactivation republie les entités correspondantes. Les états de ces sections sont publiés sans rétention.
- Ce paquet est prévu pour le pilote REM-0021. Le provisionnement du Supervisor, le redémarrage et les lectures matérielles restent à confirmer sur le hub.

## 0.3.14 — pilote solaire ECO-WORTHY

- L’option de site **Panneaux solaires** lance la lecture Bluetooth sur un Hub activé. L’application détecte un adaptateur MPPT-BT02. Si plusieurs sont présents, renseigner son adresse dans l’option `solar_bluetooth_address` de l’application.
- Le broker MQTT du Supervisor reçoit quatre capteurs en lecture seule, avec découverte Home Assistant. La tension de sortie LOAD est lue au registre `0x0005`.
- Sur un Hub équipé de l’ancienne intégration `custom_components/eco_worthy`, le lecteur de l’application reste en pause pour éviter deux connexions concurrentes. Planifier le retrait de l’ancienne intégration et de son entrée YAML lors de la migration.
- Le pilote requiert un adaptateur Bluetooth local et le service MQTT du Supervisor. Valider la détection et les quatre capteurs sur le Hub pilote avant le déploiement.

## 0.3.13 — validation sur REM-0021

- Au démarrage ou avec **Redécouvrir les modules**, le hub récupère l’inventaire NiuSmart et cherche les modules autorisés sur le réseau local. Les options NiuSmart sont aussi vérifiées une fois par heure par défaut.
- Le hub vise une lecture locale par seconde et publie les changements dans MQTT. Après une première synchronisation réussie, il peut utiliser l’inventaire enregistré pendant une coupure Internet.
- Sur le PJ1103B, Home Assistant reçoit une précision d’une décimale pour les puissances en watts. Le sens du courant indique « Inconnu » si la lecture du compteur est disponible sans la valeur de direction. L’ancienne entité de test du DP 101 est retirée du broker.
- Les états Tuya sont publiés en lecture seule. La commande des relais depuis NiuSmart et la migration des scripts Dometic CAN restent à valider.

## IMPORTANT avant installation
1. Conserver la sauvegarde manuelle originale `/config/niusmart/archive/hub_config_avant_0.3.1_20261013.json` hors de portee de l'add-on.
2. Sur un Hub deja active, ne **pas** relancer l'activation : utiliser la synchronisation avec l'identite deja enregistree.
3. Sur un hub neuf, saisir le code d’activation. Si le fichier est absent, l’add-on le crée à partir de la réponse validée du serveur. Un ancien modèle compatible peut aussi être utilisé.
4. Verifier que le montage HA `/homeassistant` est reellement disponible en lecture/ecriture pour l'add-on; si absent, NE PAS installer pour ecriture.
5. Deployer `hub-activation.php` et l'add-on comme un ensemble coherent, seulement apres sauvegarde et verification de la version PHP. Ne pas deployer `key-update.php` si la version deja installee est identique.
6. Les tests fournis sont locaux et simules. Ils ne valident pas la base MySQL reelle, le reseau, le montage HA OS ou les integrations tierces.

## Limites connues
- Changement de serveur : non implemente, doit rester interdit.
- La récupération automatique exige les API 0.4.2 et une sauvegarde locale authentifiable.
- Les datapoints candidats au contrôle de relais sont signalés pour validation.
- Un Hub ancien sans identifiant `hub.hub_identifier` utilise son ancien identifiant persistant dans `/data/hub_identifier`.
- Pas de modification des secrets des integrations tierces par la synchronisation.

## Tests hors Hub
`python -m unittest discover -s . -p 'test_*.py' -v`
`php -l hub-activation.php`
`php -l key-update.php`
