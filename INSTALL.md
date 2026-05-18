# Guide de Déploiement - Portail MFA RDP

Ce guide explique comment redéployer entièrement la solution sur une nouvelle machine virtuelle Linux (basée sur Debian/Ubuntu) à partir de zéro.

## Prérequis
* Une VM Linux (Ubuntu 22.04/24.04 ou Debian 11/12) fraîchement installée.
* Un accès réseau depuis la VM vers les contrôleurs de domaine Active Directory (Port 389 ou 636).
* Les fichiers de l'application (`app.py`, `cleanup_sessions.py`, `translations.py`, le dossier `templates/` et le dossier `static/`).

---

## Étape 1 : Préparation du système et installation des dépendances système

Connectez-vous en SSH à la nouvelle VM et mettez à jour le système :

```bash
sudo apt update && sudo apt upgrade -y
```

Installez les paquets nécessaires (Python, Nginx pour le proxy web, et SQLite) :

```bash
sudo apt install -y python3 python3-pip python3-venv nginx sqlite3
```

---

## Étape 2 : Mise en place de l'application

1. Créez un répertoire pour l'application (par exemple `/opt/portail_mfa`) :
```bash
sudo mkdir -p /opt/portail_mfa
sudo chown $USER:$USER /opt/portail_mfa
cd /opt/portail_mfa
```

2. Transférez tous les fichiers du projet dans ce dossier (via SCP, SFTP, ou Git). Vous devriez avoir cette structure :
```text
/opt/portail_mfa/
├── app.py
├── cleanup_sessions.py
├── translations.py
├── static/
│   └── favicon.svg
└── templates/
    ├── admin.html
    ├── base.html
    ├── choose_pc.html
    ├── login.html
    └── mfa.html
```

---

## Étape 3 : Environnement Python et Librairies

Il est recommandé d'utiliser un environnement virtuel Python (venv) pour isoler les librairies.

1. Créez et activez l'environnement virtuel :
```bash
python3 -m venv venv
source venv/bin/activate
```

2. Installez les librairies requises :
```bash
pip install Flask ldap3 pyotp qrcode[pil] gunicorn Werkzeug
```

*Note : La base de données `mfa_secrets.db` sera créée automatiquement au premier lancement du script `app.py`.*

---

## Étape 4 : Création du Service Système (Gunicorn)

Pour que l'application tourne en permanence et redémarre toute seule au boot du serveur, nous allons créer un service `systemd`.

1. Créez un fichier de service :
```bash
sudo nano /etc/systemd/system/portail-mfa.service
```

2. Collez cette configuration (adaptez `User` si nécessaire) :
```ini
[Unit]
Description=Gunicorn instance pour le Portail MFA RDP
After=network.target

[Service]
User=root
Group=www-data
WorkingDirectory=/opt/portail_mfa
Environment="PATH=/opt/portail_mfa/venv/bin"
# Lance 4 workers, écoute sur le port 5000 en local
ExecStart=/opt/portail_mfa/venv/bin/gunicorn -w 4 -b 127.0.0.1:5000 app:app

[Install]
WantedBy=multi-user.target
```

3. Activez et démarrez le service :
```bash
sudo systemctl daemon-reload
sudo systemctl start portail-mfa
sudo systemctl enable portail-mfa
```

---

## Étape 5 : Configuration du Reverse Proxy (NGINX + HTTPS)

NGINX va servir de pare-feu frontal, gérer le HTTPS et rediriger les requêtes vers Gunicorn.

1. Transférez vos certificats SSL (`.crt` et `.key`) dans `/etc/ssl/certs/` et `/etc/ssl/private/`.

2. Créez la configuration NGINX :
```bash
sudo nano /etc/nginx/sites-available/portail-mfa
```

3. Collez la configuration :
```nginx
server {
    listen 80;
    server_name mfa.votre-domaine.com; # REMPLACER PAR LE VRAI DOMAINE
    return 301 https://$host$request_uri;
}

server {
    listen 443 ssl;
    server_name mfa.votre-domaine.com; # REMPLACER PAR LE VRAI DOMAINE

    ssl_certificate /etc/ssl/certs/votre-certificat.crt;
    ssl_certificate_key /etc/ssl/private/votre-cle.key;
    
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_ciphers HIGH:!aNULL:!MD5;

    location / {
        proxy_pass http://127.0.0.1:5000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

4. Activez le site :
```bash
sudo ln -s /etc/nginx/sites-available/portail-mfa /etc/nginx/sites-enabled/
sudo rm /etc/nginx/sites-enabled/default
sudo nginx -t
sudo systemctl restart nginx
```

---

## Étape 6 : Configuration du nettoyage (CRON)

Le script de nettoyage de l'Active Directory doit tourner régulièrement. Vous pouvez le configurer directement depuis l'interface d'administration web du portail (Section "Durée d'Accès Temporaire"), ou manuellement :

```bash
sudo crontab -e
```
Ajoutez :
```text
0 * * * * /opt/portail_mfa/venv/bin/python3 /opt/portail_mfa/cleanup_sessions.py >> /opt/portail_mfa/cleanup.log 2>&1
```

---

## Étape 7 : Rappel des actions Active Directory requises

1. **Groupes :**
   * S'assurer que le groupe "Source" (ex: `RDP_USERS`) existe et contient les employés.
   * Créer le groupe "Temporaire" (ex: `RDP_ACTIVE_SESSIONS`), vide par défaut.

2. **Droits du compte de service :**
   * Le compte `SSO AUTHENTICATION` **doit** avoir le droit de modifier les membres (Write Members) du groupe `RDP_ACTIVE_SESSIONS`.

3. **Passerelle RDS (RD Gateway) :**
   * Modifier la stratégie CAP/RAP pour autoriser uniquement le groupe `RDP_ACTIVE_SESSIONS`.
