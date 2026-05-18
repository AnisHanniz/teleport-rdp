# Présentation Architecture : Portail d'Accès RDP Sécurisé (MFA)

## 1. Résumé Exécutif (Business Value)
Afin de répondre aux exigences croissantes en matière de cybersécurité (ex: directives NIS2, assurances cyber) et de protéger notre infrastructure interne contre les accès non autorisés, nous avons mis en place un **Portail d'Accès RDP Sécurisé avec Double Authentification (MFA)**.

Ce portail garantit que **seuls les utilisateurs légitimes et formellement authentifiés** (Mot de passe + Code à usage unique) peuvent initier une connexion Bureau à Distance (RDP) vers le réseau de l'entreprise.

### Bénéfices clés :
* **Sécurité renforcée (Zero Trust / JIT) :** L'accès à la passerelle RDP est fermé par défaut. Il n'est ouvert que de façon **temporaire** (Just-In-Time) après une validation MFA réussie.
* **Transparence pour l'utilisateur :** L'utilisateur conserve son application d'authentification habituelle (Google/Microsoft Authenticator). Le fichier de connexion RDP est généré automatiquement et prêt à l'emploi.
* **Gouvernance et Auditabilité :** Toutes les connexions, tentatives échouées et actions d'administration sont historisées (Logs). Un tableau de bord permet à l'équipe informatique de monitorer et révoquer les accès en temps réel.
* **Architecture légère et autonome :** La solution s'intègre nativement avec notre Active Directory existant, sans nécessiter d'infrastructures cloud tierces lourdes ou coûteuses.

---

## 2. Architecture Technique

Le système repose sur une architecture en couches, isolant l'exposition publique des systèmes critiques (Active Directory et Passerelle RDP).

### Schéma Logique

```mermaid
sequenceDiagram
    autonumber
    actor U as Utilisateur
    participant RP as Reverse Proxy (NGINX)<br/>[HTTPS]
    participant App as Portail MFA (Flask)<br/>[Serveur Web]
    participant DB as Base de données<br/>(SQLite)
    participant AD as Active Directory<br/>[LDAP]
    participant RDG as RD Gateway / NPS<br/>(Passerelle RDP)
    participant PC as Poste Cible<br/>(Réseau Interne)

    U->>RP: 1. Accès au portail Web (Login)
    RP->>App: Requête chiffrée
    App->>AD: 2. Validation Identifiant + Mot de passe
    AD-->>App: Succès & Vérification groupe (RDP_USERS)
    App->>DB: 3. Récupération secret MFA
    App-->>U: Demande de code OTP
    U->>App: 4. Saisie du code à 6 chiffres
    App->>App: Validation du code OTP
    App->>AD: 5. Ajout au groupe temporaire (RDP_ACTIVE_SESSIONS)
    App-->>U: 6. Téléchargement du fichier .rdp personnalisé
    
    Note over U, PC: --- Phase de Connexion Bureau à Distance ---
    
    U->>RDG: 7. Lancement du fichier .rdp
    RDG->>AD: 8. Vérification des droits (NPS)
    AD-->>RDG: Validation (Membre de RDP_ACTIVE_SESSIONS)
    RDG->>PC: 9. Ouverture de la session RDP
    
    Note over App, AD: --- Nettoyage Automatique (Tâche Cron) ---
    loop Toutes les X heures
        App->>AD: 10. Vidage complet du groupe RDP_ACTIVE_SESSIONS
    end
```

---

## 3. Composants de la Solution

1. **Interface Utilisateur (Frontend) :** 
   * Développée en HTML5/CSS3 avec le framework **Bootstrap 5**.
   * Design moderne, responsive et multilingue (FR/EN).
2. **Moteur d'Application (Backend) :**
   * Développé en **Python (Framework Flask)**, exécuté via un serveur WSGI performant (**Gunicorn**).
   * Gestion de la cryptographie MFA via la bibliothèque standard `pyotp`.
3. **Stockage Local (SQLite) :**
   * Base de données légère stockant de manière sécurisée les secrets MFA et les préférences utilisateurs (Dernier PC utilisé).
4. **Intégration Active Directory (LDAP) :**
   * Authentification primaire (Vérification des mots de passe).
   * **Provisionnement JIT (Just-In-Time) :** Ajout de l'utilisateur au groupe de sécurité `RDP_ACTIVE_SESSIONS` uniquement si le MFA est valide.
5. **Passerelle RDS (RD Gateway) / Serveur NPS :**
   * Le point d'entrée Microsoft standard. La stratégie d'accès (CAP/RAP) a été modifiée pour n'autoriser **que** les membres du groupe `RDP_ACTIVE_SESSIONS`.
6. **Reverse Proxy (NGINX) :**
   * Assure la terminaison SSL/TLS (HTTPS) pour protéger les identifiants transitant sur internet.

---

## 4. Console d'Administration et Audits

Une interface web d'administration sécurisée (réservée aux membres de l'OU `Administrators`) a été intégrée pour le service informatique. Elle permet :
* **Visibilité en temps réel :** Visualisation des sessions RDP actuellement autorisées.
* **Révocation instantanée :** Bouton "Éjecter" pour retirer immédiatement un utilisateur du groupe AD autorisé.
* **Gestion du cycle de vie MFA :** Possibilité de réinitialiser le MFA d'un utilisateur en cas de perte de son smartphone (ré-enrôlement au prochain login).
* **Configuration à chaud :** Ajustement de la durée de vie des sessions (fréquence de nettoyage de l'AD) directement depuis l'interface web, sans toucher aux serveurs.
* **Traçabilité :** Affichage en direct des journaux d'événements (Logs) incluant les succès, échecs et actions d'administration.

---

## 5. Annexe : Comprendre le code MFA (TOTP) simplement

*Note : Cette section peut être utilisée pour la communication vers les utilisateurs.*

Le principe repose sur une technologie appelée **TOTP** (Time-Based One-Time Password), que l'on peut comparer à un **coffre-fort synchronisé**.

1. **Le Secret Partagé :** Lors de l'enrôlement, votre téléphone scanne un QR Code qui contient une "clé secrète". Cette clé est stockée uniquement sur votre téléphone et notre serveur sécurisé.
2. **L'Ingrédient Temps :** L'application sur votre téléphone mélange la clé secrète avec l'heure exacte (à la seconde près) pour générer un code à 6 chiffres. Ce code change toutes les 30 secondes.
3. **La Validation :** Lorsque vous tapez le code sur le site, notre serveur fait le même mélange mathématique de son côté avec l'heure actuelle. Si les résultats correspondent, le serveur sait avec une certitude absolue que vous possédez le téléphone physique contenant le secret.

**Sécurité :** Le code ne transite jamais par SMS ou internet vers le téléphone. Même si un pirate intercepte un code, celui-ci expire automatiquement 30 secondes plus tard. Seule la clé secrète (scannée une seule fois au début) permet de générer des codes valides.

