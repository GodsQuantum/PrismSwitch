<p align="center"><img src="../assets/branding/banner.fr.svg" width="100%" alt="PrismSwitch"></p>

<h1 align="center">PrismSwitch</h1>
<p align="center"><strong>Deux entrées. Un écran.</strong><br>Redonnez une seconde vie à un iMac compatible comme moniteur DisplayPort sous Linux.</p>
<p align="center"><a href="../README.md">English</a> · <a href="README.fr.md">Français</a> · <a href="README.zh-CN.md">简体中文</a></p>

## Fonctionnalités

- Basculement matériel entre la carte graphique interne et une source Mini DisplayPort externe, sans streaming.
- Raccourcis personnalisables grâce à keyd, y compris sur l’écran verrouillé ou de connexion des systèmes qualifiés.
- Profils d'économie réversibles : plafond CPU, turbo, pause de services utilisateur choisis, extinction DPMS interne optionnelle.
- Réglages graphiques et assistant en terminal, récupération SSH, accès SMC sérialisés et restauration des paramètres.
- Contrôleur Rust natif et petit helper C SMC amont. Python/Tk est facultatif pour l’interface ; les outils de démarrage utilisent Python 3.
- Aucun compte, serveur, télémétrie ou boucle de surveillance.

## Compatibilité et preuves

| Modèle | État |
|---|---|
| iMac11,1, 27″ fin 2009 | Ancien déploiement validé visuellement en 2560 × 1440 ~60 Hz. Contrôleur Rust déployé : routage bidirectionnel, raccourcis keyd M/E, restauration CPU/DPMS et ventilation SMC automatique vérifiés sur la machine. Relais DP natif facultatif ajouté ; audition physique à confirmer. |
| iMac11,3, 27″ mi-2010 | Technique amont testée ; nouveau contrôleur expérimental sur activation explicite. |
| iMac10,1 | Expérimental ; uniquement si une dalle native 2560 × 1440 est détectée. |
| TDM Thunderbolt 2011–2014, 21,5″, Retina et ultérieurs | Non pris en charge par ce contrôleur. |

Linux x86-64, systemd, applesmc et son ABI d'indexation SMC, Rust 1.85+ (compilation uniquement), GCC et une source DisplayPort native compatible. DPMS : KDE Wayland avec kscreen-doctor ou X11 avec xset. Gardez un accès SSH pour la récupération. La forme Mini DisplayPort du connecteur ne garantit pas la compatibilité.

**Version de développement 0.5.3 :** le routage matériel et le démarrage/retour RAM ont été qualifiés sur un iMac11,1 de référence. Les tests du nouveau contrôleur et des outils Python passent sur Debian 13, Fedora 43 et Arch Linux ; cela ne certifie pas tous les démarrages natifs. L'appui physique Power et les mesures électriques restent à confirmer. Voir [Instant Monitor et la matrice de qualification](INSTANT_MONITOR.md).

## Installation

Installez Rust/Cargo, GCC, les outils systemd et util-linux, ainsi que [keyd](https://github.com/rvaiya/keyd) pour les raccourcis (paquet extra sous Arch/CachyOS).

```sh
git clone https://github.com/GodsQuantum/PrismSwitch.git
cd PrismSwitch
./install.sh
sudo prismswitch configure
```

La compilation s'effectue sans privilèges et produit un binaire natif et un reçu SHA-256. Pour un build existant : sudo ./install.sh --prebuilt. L'installation ne bascule pas l'écran, n'installe pas de paquets et préserve les préférences enregistrées. Sur un iMac qualifié avec keyd déjà installé, elle active automatiquement les raccourcis enregistrés (M/E/U sur une installation neuve) et active le service au démarrage. En présence d'autres fichiers keyd, utilisez configure --no-hotkeys et fusionnez manuellement la sortie de prismswitch keyd-config.

Pour éviter d'installer Rust sur l'iMac, télécharger l'artefact **prismswitch-linux-x86_64** d'un [test Linux réussi](https://github.com/GodsQuantum/PrismSwitch/actions) correspondant au même commit, extraire ses quatre fichiers dans `target/release/` de ce clone et utiliser `sudo ./install.sh --prebuilt`. La compilation utilise Ubuntu 24.04 ; une glibc x86-64 compatible est requise. L'installateur vérifie le reçu de compilation et les sommes SHA-256.

## Réglages graphiques

Ouvrir **Réglages PrismSwitch** dans le menu des applications, ou lancer `prismswitch-settings` sans sudo. L'interface facultative nécessite Python 3 avec Tkinter (`python3-tk` sous Debian/Ubuntu, `python3-tkinter` sous Fedora, `tk` sous Arch), pkexec et un agent d'autorisation graphique. Les réglages privilégiés nécessitent une authentification administrateur. Keyd est nécessaire pour les raccourcis globaux.

![Réglages PrismSwitch : raccourcis et démarrage](settings-screenshot.fr.png)

*Capture réelle de l'application avec une configuration de démonstration ; aucun réglage matériel n'a été changé.*

- **Power décoché :** démarrage Linux normal ; le raccourci Ultra Eco est indisponible.
- **Power coché, RAM décoché :** affichage externe avec Linux minimal sur disque ; un nouvel appui sur Power ouvre le bureau sans redémarrer.
- **Deux cases cochées :** après un arrêt propre, démarrage du moniteur en RAM ; le disque Linux reste démonté pendant l’utilisation en moniteur ; un nouvel appui sur Power ouvre Linux. U redémarre directement dans ce mode, même verrouillé. Si RAM est indisponible, le moniteur actuel sur disque reste le mode de secours.

Modifier ou désactiver chaque raccourci, y compris les profils personnalisés. Sur une installation Limine déjà qualifiée, choisir le parcours moniteur par défaut avec le bouton Power et la préférence Ultra Eco RAM après arrêt Linux propre. Désactiver ce parcours rétablit le démarrage Linux normal et conserve les entrées de récupération manuelles. Les réglages de démarrage s'appliquent au prochain boot ; enregistrer ne redémarre pas la machine. L'interface n'installe pas de backend de démarrage non qualifié. L'assistant en terminal reste disponible.

## Configuration initiale depuis l’iMac

![Réglages du son et des périphériques](peripherals-screenshot.fr.png)

1. Brancher le DisplayPort et relier les deux machines au même réseau local de confiance. Installer PrismSwitch uniquement sur l’iMac. Le partage de périphériques exige un serveur SSH fonctionnel sur les deux machines, contrairement à l’image et au son.
2. Dans **Son et périphériques**, choisir les haut-parleurs, le micro et la webcam. Indiquer le compte SSH de la source, par exemple `alex@192.0.2.10`. Avec une IPv4, l’éditeur suggère l’adresse de retour de l’iMac selon la route locale.
3. Au premier appairage, cliquer sur **Autoriser et préparer**. Les invites natives d’OpenSSH apparaissent dans le terminal de l’iMac, y compris les autorisations du compte distant et les éventuelles demandes administrateur. Vérifier les empreintes des hôtes. Les seuls utilitaires natifs manquants sont installés avec accord sur les distributions prises en charge ; les permissions caméra se limitent aux deux commandes iSight installées. Aucun sudo général sans mot de passe n’est ajouté. PrismSwitch ne transfère ni ne stocke les mots de passe ou clés privées.
4. Cliquer sur **Vérifier et appairer**. L’iMac transmet les scripts et le service utilisateur systemd existants par SSH. Pas de seconde interface, application complète ou service Internet. Le micro et la caméra apparaissent en mode moniteur puis se libèrent au retour ordinateur. Les périphériques par défaut ne sont pas imposés.
5. Sur un backend de démarrage déjà qualifié, sélectionner Power et RAM dans **Démarrage et raccourcis**. Une nouvelle intégration non qualifiée nécessite encore une préparation : aucun chargeur d’amorçage n’est configuré à l’aveugle.

Si aucun serveur SSH ne fonctionne sur la source, son activation initiale sur celle-ci (ou via un autre accès administrateur autorisé) est incontournable. Ensuite, toute cette configuration se pilote depuis l’iMac, y compris les autorisations administrateur distantes. Voir [Partage des périphériques](PERIPHERALS.md).

## Raccourcis

| Raccourci | Effet |
|---|---|
| Ctrl+Alt+M | Basculement normal, restauration préalable de tout profil éco. |
| Ctrl+Alt+E | Mode externe éco ; deuxième appui : retour interne et restauration. |
| Ctrl+Alt+U | Redémarrer directement vers Ultra Eco RAM qualifié, sans confirmation. |

Eco conserve le système installé et les applications ouvertes. Ultra Eco RAM est un démarrage distinct, pas un profil actif plus poussé : enregistrer le travail puis redémarrer normalement. Sur un système qualifié, le hook d'arrêt propre sélectionne l'entrée RAM au prochain boot. L’action U par défaut est `ultra-eco` ; elle refuse de redémarrer ou de modifier le firmware si le backend RAM n’est pas qualifié. Les trois raccourcis sont personnalisables et désactivables ; les mises à jour préservent les choix enregistrés. U déclenche un redémarrage propre via systemd-logind, même sur l’écran verrouillé ou de connexion, sans déverrouillage ni confirmation. Les inhibiteurs de redémarrage sont respectés. Enregistrer le travail auparavant : un redémarrage propre ne garantit pas la conservation de tous les documents non enregistrés. Aucun besoin de KDE/GNOME. En Instant Monitor, le bouton Power de l'iMac demande le retour au bureau installé. Les raccourcis M/E concernent le bureau en cours, pas l'appliance RAM. Voir la [matrice de qualification](INSTANT_MONITOR.md).

Les touches doivent parvenir au clavier de **l'iMac**, pas à celui de la source externe. L'assistant permet d'ajouter des profils et de choisir leurs raccourcis. Le pourcentage CPU exprime la plage de fréquence d'origine : 0 = minimum, 100 = plafond initial. L'état est temporairement conservé dans /run. Seuls les services d'un utilisateur non-root explicitement sélectionnés sont arrêtés. Le sommeil complet est inhibé pendant un profil.

Voir [l'exemple de configuration](../assets/config.example.json) et le [guide technique](TECHNICAL.md).

## Commandes (sudo)

| Commande | Action |
|---|---|
| prismswitch on / off / toggle | Entrée externe / interne / basculement normal |
| prismswitch profile eco | Basculer un profil nommé |
| prismswitch status | Lire la demande de routage et le profil |
| prismswitch kick | Réinitialiser la liaison par off / 3 s / on |
| prismswitch restore | Restaurer l'énergie sans changer l'entrée |
| prismswitch ultra-eco | Redémarrer directement vers RAM qualifié (respect des inhibiteurs) |
| prismswitch configure | Assistant interactif |
| prismswitch hotkeys-install | Appliquer les raccourcis enregistrés et validés |
| prismswitch validate | Valider la configuration |
| prismswitch keyd-config | Afficher les raccourcis générés |

### Relais audio DisplayPort facultatif (iMac11,1)

Installer `alsa-utils`. Une nouvelle installation active le relais si le codec qualifié et les outils ALSA sont détectés ; modifier ce choix dans **Son et périphériques**. Le codec CS4206 est détecté automatiquement. Le relais ALSA natif `alsaloop` tourne dans une unité systemd transitoire non privilégiée uniquement en mode écran externe (normal ou éco). Au retour en mode interne, il est arrêté et le réglage de capture IEC958 initial est restauré. `sudo prismswitch audio-sync` réconcilie le son sans basculer l'écran ; `status` indique l'état des périphériques, pas l'audition physique.

La voie testée est PCM stéréo 48 kHz. Sélectionner la sortie numérique de l'iMac côté source. Sous WirePlumber 0.5, le maintien de l'horloge PCM même sans lecture évite les parasites à l'arrêt du flux : voir la règle ciblant `Color LCD` dans le [README anglais](../README.md#optional-displayport-audio-relay-imac111). Les débranchements, redémarrages de la source, autres fréquences et autres modèles nécessitent des tests séparés. Les préférences déjà enregistrées sont conservées.

Désinstallation : sudo ./uninstall.sh. Les paquets système, les autres réglages keyd, l'entrée actuelle et la configuration PrismSwitch sont conservés.

## Développement

[Étude macOS et Windows](PLATFORMS.md) · [Changelog](../CHANGELOG.md). Les sources sont dans `src/`, les outils et tests dans `tools/`, les ressources dans `assets/` et les guides dans `docs/`. Les anciens utilitaires amont sont isolés dans `tools/legacy/`.

cargo test --locked et shellcheck build.sh install.sh uninstall.sh. Les tests matériels restent distincts des tests CI.

[Guide technique](TECHNICAL.md) · [Kit graphique](../assets/branding/PRESSKIT.md) · [README amont](UPSTREAM_README.md) · [Licences et crédits](../NOTICE.md)

Fork indépendant de floe/smc_util. Le nouveau contrôleur est GPL-2.0-only ; les fichiers d'origine conservent leurs licences respectives. Aucune affiliation Apple ni approbation de l'amont.

## Audio et périphériques (0.4.0)

Sur iMac11,1, installez `alsa-utils` et `swh-plugins`, puis activez les options `audio_passthrough` et `audio_dsp` dans l’assistant. Le profil ALSA quatre canaux s’inspire du layout AppleALC 81 ; retour stéréo si indisponible. Le rendu acoustique reste à valider. Le partage volontaire de l’iSight et du microphone via SSH est documenté dans [Peripheral sharing](PERIPHERALS.md). Aucun périphérique n’est exporté automatiquement.

En lecture locale sur le même iMac11,1 / CS4206 qualifié, `sudo prismswitch-local-audio --enable` ajoute un profil haut-parleurs natif PipeWire/WirePlumber ACP dérivé du même DSP (entrée stéréo, quatre canaux matériels, 48 kHz). Recharger WirePlumber hors lecture ou rouvrir la session. Les profils natifs casque/micro sont conservés ; la sélection normale respecte les choix déjà enregistrés. Désactivation : `sudo prismswitch-local-audio --disable`, puis rechargement. Aucun nouveau service ; les mises à jour régénèrent le profil géré. Éviter la lecture locale concurrente lors du passage en DisplayPort. Le branchement physique du casque et la calibration acoustique restent à qualifier.

**Appairage en ligne de commande :** après la préparation graphique, `prismswitch-pair-source SOURCE_SSH_ALIAS IMAC_SSH_ALIAS` installe le client sur une machine Linux de confiance. Webcam et micro suivent le mode moniteur, sans imposer le périphérique par défaut ; `--no-camera` et `--no-mic` permettent de les désactiver. Voir [périphériques](PERIPHERALS.md).
