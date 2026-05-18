from flask import Flask, render_template, request, redirect, url_for, session, send_file, flash, jsonify
from ldap3 import Server, Connection, ALL, SUBTREE, MODIFY_ADD, MODIFY_DELETE
import pyotp
import qrcode
import io
import sqlite3
import base64
import logging
from logging.handlers import RotatingFileHandler
import os
import subprocess
import random
import string
import time
from captcha.image import ImageCaptcha
import smtplib
from email.message import EmailMessage
from translations import TRANSLATIONS
from werkzeug.middleware.proxy_fix import ProxyFix

app = Flask(__name__)
# Application derrière un reverse proxy (ex: Nginx en HTTPS)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

# Clé secrète fournie
app.secret_key = 'FWdBvSeW1E0CZFgeTxntZDLGxRAZW4GkqEVwhdpGOqC2TjaBLNvTN91VCFrjvCDmKmkvXgSYLmOUodECUgiU4f8YihmKi2FvDhWBhe64pJXCCOCvAZgb0gd5w82sXfso'

def t(key, **kwargs):
    lang = session.get('lang', 'fr')
    text = TRANSLATIONS.get(lang, TRANSLATIONS['fr']).get(key, key)
    if kwargs:
        text = text.format(**kwargs)
    return text

@app.context_processor
def inject_translator():
    return dict(t=t)

@app.route('/set_lang/<lang>')
def set_lang(lang):
    if lang in ['fr', 'en']:
        session['lang'] = lang
    return redirect(request.referrer or url_for('login'))

@app.before_request
def restrict_admin_ip():
    if not ADMIN_IP_RESTRICTION_ENABLED:
        return
    if request.path.startswith('/admin'):
        client_ip = request.remote_addr or ''
        allowed = any(client_ip == ip.strip() or client_ip.startswith(ip.strip()) for ip in ADMIN_ALLOWED_IPS)
        if not allowed:
            app.logger.warning(f"Admin access denied for IP: {client_ip}")
            if 'username' in session:
                flash(t('access_denied_admin'), 'danger')
                return redirect(url_for('choose_pc'))
            return redirect(url_for('login'))

# Configuration des logs
log_formatter = logging.Formatter('%(asctime)s - %(levelname)s - %(message)s')
log_file = 'mfa_security.log'
file_handler = RotatingFileHandler(log_file, maxBytes=10*1024*1024, backupCount=5)
file_handler.setFormatter(log_formatter)
file_handler.setLevel(logging.INFO)

app.logger.setLevel(logging.INFO)
app.logger.addHandler(file_handler)
app.logger.info("Démarrage de l'application Teleport MFA")

def get_recent_logs(lines=100):
    try:
        if not os.path.exists(log_file):
            return ["Aucun log disponible pour le moment."]
        with open(log_file, 'r', encoding='utf-8') as f:
            content = f.readlines()
            return content[-lines:]
    except Exception as e:
        return [f"Erreur lors de la lecture des logs: {e}"]

def get_current_cron_interval():
    """Lit le crontab et retourne l'expression cron actuelle pour le nettoyage."""
    try:
        result = subprocess.run(['crontab', '-l'], capture_output=True, text=True)
        if result.returncode == 0:
            lines = result.stdout.split('\n')
            for line in lines:
                # On cherche la ligne active (non commentée)
                if not line.strip().startswith('#') and 'cleanup_sessions.py' in line:
                    parts = line.split()
                    if len(parts) >= 5:
                        return " ".join(parts[:5])
    except Exception as e:
        app.logger.error(f"Erreur lecture crontab: {e}")
    return None

def update_cron_interval(cron_expression):
    """Met à jour le crontab avec la nouvelle expression."""
    try:
        result = subprocess.run(['crontab', '-l'], capture_output=True, text=True)
        lines = []
        if result.returncode == 0:
            lines = result.stdout.split('\n')

        new_lines = []
        # Filtrer toutes les anciennes lignes de nettoyage
        for line in lines:
            if 'cleanup_sessions.py' not in line and line.strip() != "":
                new_lines.append(line)

        script_path = os.path.abspath(os.path.join(os.path.dirname(__file__), 'cleanup_sessions.py'))
        log_path = os.path.abspath(os.path.join(os.path.dirname(__file__), 'cleanup.log'))

        new_lines.append(f"# Nettoyage MFA généré par le portail admin")
        new_lines.append(f"{cron_expression} /usr/bin/python3 {script_path} >> {log_path} 2>&1")

        new_cron = "\n".join(new_lines) + "\n"

        process = subprocess.Popen(['crontab', '-'], stdin=subprocess.PIPE, text=True)
        process.communicate(new_cron)

        return process.returncode == 0
    except Exception as e:
        app.logger.error(f"Erreur modif crontab: {e}")
        return False

# ==========================================
# CONFIGURATION — variables d'environnement
# ==========================================
LDAP_SERVER   = os.environ.get('LDAP_SERVER',   'ldap://dc.example.com:389')
LDAP_BASE_DN  = os.environ.get('LDAP_BASE_DN',  'DC=example,DC=com')
LDAP_ROOT_DN  = os.environ.get('LDAP_ROOT_DN',  f'OU=Users,{os.environ.get("LDAP_BASE_DN","DC=example,DC=com")}')
LDAP_BIND_DN  = os.environ.get('LDAP_BIND_DN',  f'CN=svc-teleport,OU=ServiceAccounts,{os.environ.get("LDAP_BASE_DN","DC=example,DC=com")}')
LDAP_BIND_PASS = os.environ.get('LDAP_BIND_PASS', '')
GROUP_RDP_USERS  = os.environ.get('GROUP_RDP_USERS',  'RDP_USERS')
GROUP_RDP_ACTIVE = os.environ.get('GROUP_RDP_ACTIVE', 'RDP_ACTIVE_SESSIONS')

AD_DOMAIN        = os.environ.get('AD_DOMAIN', 'example.com')
RDP_GATEWAY_HOST = os.environ.get('RDP_GATEWAY_HOST', 'rdgateway.example.com')
RDP_DOMAIN_PREFIX = os.environ.get('RDP_DOMAIN_PREFIX', '')

# Restriction IP sur /admin (désactivée par défaut)
ADMIN_IP_RESTRICTION_ENABLED = os.environ.get('ADMIN_IP_RESTRICTION', 'false').lower() == 'true'
ADMIN_ALLOWED_IPS = [ip.strip() for ip in os.environ.get('ADMIN_ALLOWED_IPS', '127.0.0.1').split(',') if ip.strip()]

# ==========================================
# BASE DE DONNÉES MFA (Stockage des secrets et config)
# ==========================================
def init_db():
    conn = sqlite3.connect('mfa_secrets.db')
    c = conn.cursor()
    c.execute('''CREATE TABLE IF NOT EXISTS users (username TEXT PRIMARY KEY, secret TEXT)''')
    for col in [("last_pc", "TEXT"), ("connected_at", "REAL")]:
        try:
            c.execute(f"ALTER TABLE users ADD COLUMN {col[0]} {col[1]}")
        except sqlite3.OperationalError:
            pass
    c.execute('''CREATE TABLE IF NOT EXISTS config (key TEXT PRIMARY KEY, value TEXT)''')
    c.execute("INSERT OR IGNORE INTO config (key, value) VALUES ('session_duration', '28800')")
    conn.commit()
    conn.close()

def get_user_secret(username):
    conn = sqlite3.connect('mfa_secrets.db')
    c = conn.cursor()
    c.execute("SELECT secret FROM users WHERE username=?", (username,))
    result = c.fetchone()
    conn.close()
    return result[0] if result else None

def save_user_secret(username, secret):
    conn = sqlite3.connect('mfa_secrets.db')
    c = conn.cursor()
    c.execute("REPLACE INTO users (username, secret) VALUES (?, ?)", (username, secret))
    conn.commit()
    conn.close()

def get_last_pc(username):
    conn = sqlite3.connect('mfa_secrets.db')
    c = conn.cursor()
    # Gestion du cas où la colonne pourrait ne pas être remplie
    try:
        c.execute("SELECT last_pc FROM users WHERE username=?", (username,))
        result = c.fetchone()
        conn.close()
        return result[0] if result and result[0] else ""
    except Exception:
        conn.close()
        return ""

def save_last_pc(username, pc_name):
    conn = sqlite3.connect('mfa_secrets.db')
    c = conn.cursor()
    c.execute("UPDATE users SET last_pc=? WHERE username=?", (pc_name, username))
    conn.commit()
    conn.close()

def get_all_mfa_users():
    conn = sqlite3.connect('mfa_secrets.db')
    c = conn.cursor()
    c.execute("SELECT username, last_pc FROM users")
    result = c.fetchall()
    conn.close()
    return [{'username': row[0], 'last_pc': row[1]} for row in result]

def delete_user_secret(username):
    conn = sqlite3.connect('mfa_secrets.db')
    c = conn.cursor()
    c.execute("DELETE FROM users WHERE username=?", (username,))
    conn.commit()
    conn.close()

def save_connected_at(username):
    conn = sqlite3.connect('mfa_secrets.db')
    c = conn.cursor()
    c.execute("UPDATE users SET connected_at=? WHERE username=?", (time.time(), username))
    conn.commit()
    conn.close()

def get_connected_at(username):
    conn = sqlite3.connect('mfa_secrets.db')
    c = conn.cursor()
    try:
        c.execute("SELECT connected_at FROM users WHERE username=?", (username,))
        result = c.fetchone()
        conn.close()
        return result[0] if result and result[0] else None
    except Exception:
        conn.close()
        return None

def get_session_duration():
    conn = sqlite3.connect('mfa_secrets.db')
    c = conn.cursor()
    c.execute("SELECT value FROM config WHERE key='session_duration'")
    result = c.fetchone()
    conn.close()
    return int(result[0]) if result else 28800

def set_session_duration(seconds):
    conn = sqlite3.connect('mfa_secrets.db')
    c = conn.cursor()
    c.execute("INSERT OR REPLACE INTO config (key, value) VALUES ('session_duration', ?)", (str(seconds),))
    conn.commit()
    conn.close()

init_db()

# ==========================================
# FONCTIONS LDAP
# ==========================================
def ad_authenticate_and_get_dn(username, password):
    """Vérifie le mot de passe AD et retourne le DN et l'email de l'utilisateur."""
    server = Server(LDAP_SERVER, get_info=ALL)
    # 1. Connexion avec le compte de service
    try:
        conn = Connection(server, user=LDAP_BIND_DN, password=LDAP_BIND_PASS, auto_bind=True)
    except Exception as e:
        print(f"Erreur de connexion au compte de service LDAP: {e}")
        return False, None, None

    # 2. Recherche de l'utilisateur (on peut chercher dans tout l'AD ou dans la racine spécifique)
    search_filter = f'(sAMAccountName={username})'
    conn.search(LDAP_ROOT_DN, search_filter, SUBTREE, attributes=['mail'])

    if len(conn.entries) == 0:
        return False, None, None

    user_entry = conn.entries[0]
    user_dn = user_entry.entry_dn
    user_mail = user_entry.mail.value if 'mail' in user_entry else None

    # 3. Vérification du mot de passe de l'utilisateur (Bind avec ses identifiants)
    try:
        user_conn = Connection(server, user=user_dn, password=password, auto_bind=True)
        user_conn.unbind()
        return True, user_dn, user_mail
    except Exception:
        return False, None, None

def check_user_in_rdp_group(user_dn):
    """Vérifie si le DN de l'utilisateur est dans le groupe RDP_USERS."""
    server = Server(LDAP_SERVER, get_info=ALL)
    try:
        conn = Connection(server, user=LDAP_BIND_DN, password=LDAP_BIND_PASS, auto_bind=True)

        # Trouver le groupe RDP_USERS et récupérer ses membres
        conn.search(LDAP_BASE_DN, f'(sAMAccountName={GROUP_RDP_USERS})', SUBTREE, attributes=['member'])
        if len(conn.entries) == 0:
            print(f"Erreur : Groupe {GROUP_RDP_USERS} introuvable dans l'AD.")
            return False

        group = conn.entries[0]
        # Vérifier si l'utilisateur est dans les membres (insensible à la casse)
        is_member = False
        if 'member' in group:
            for member_dn in group.member.values:
                if member_dn.lower() == user_dn.lower():
                    is_member = True
                    break

        conn.unbind()
        return is_member
    except Exception as e:
         print(f"Erreur lors de la vérification du groupe : {e}")
         return False

def add_user_to_active_group(user_dn):
    """Ajoute le DN de l'utilisateur au groupe RDP_ACTIVE_SESSIONS."""
    server = Server(LDAP_SERVER, get_info=ALL)
    try:
        conn = Connection(server, user=LDAP_BIND_DN, password=LDAP_BIND_PASS, auto_bind=True)

        # Trouver le DN du groupe RDP_ACTIVE_SESSIONS
        conn.search(LDAP_BASE_DN, f'(sAMAccountName={GROUP_RDP_ACTIVE})', SUBTREE, attributes=['member'])
        if len(conn.entries) == 0:
            app.logger.error(f"Erreur : Groupe {GROUP_RDP_ACTIVE} introuvable dans l'AD.")
            return False

        group_entry = conn.entries[0]
        group_dn = group_entry.entry_dn

        # Vérification si l'utilisateur y est déjà
        is_member = False
        if 'member' in group_entry:
            for member_dn in group_entry.member.values:
                if member_dn.lower() == user_dn.lower():
                    is_member = True
                    break

        if is_member:
            app.logger.info(f"Information : L'utilisateur {user_dn} est déjà dans le groupe {GROUP_RDP_ACTIVE}.")
            conn.unbind()
            return True

        # Ajouter l'utilisateur au groupe
        success = conn.modify(group_dn, {'member': [(MODIFY_ADD, [user_dn])]})

        if not success:
            result = conn.result
            if result['description'] == 'attributeOrValueExists':
                app.logger.info(f"Information : L'utilisateur est déjà dans le groupe {GROUP_RDP_ACTIVE} (confirmé par l'erreur).")
                success = True
            else:
                app.logger.error(f"Détail de l'erreur LDAP (Ajout groupe) : {result}")
                # Parfois AD renvoie une erreur différente même si ça passe
                # On va vérifier si l'utilisateur est effectivement dans le groupe maintenant

        conn.unbind()
        return success
    except Exception as e:
         app.logger.error(f"Erreur lors de l'ajout au groupe actif : {e}")
         return False

def is_user_admin(user_dn):
    """Vérifie si le DN de l'utilisateur est dans l'OU Administrateurs."""
    if not user_dn:
        return False
    # Vérification si le DN contient l'OU Administrators
    return "OU=ADMINISTRATORS," in user_dn.upper()

def _fmt_time(ts):
    return time.strftime('%H:%M', time.localtime(ts)) if ts else '?'

def _fmt_remaining(secs):
    if secs is None:
        return '?'
    if secs <= 0:
        return 'Expiré'
    h, m = divmod(int(secs) // 60, 60)
    return f"{h}h{m:02d}m"

def get_active_sessions():
    """Récupère la liste des utilisateurs dans le groupe RDP_ACTIVE_SESSIONS."""
    server = Server(LDAP_SERVER, get_info=ALL)
    active_users = []
    duration = get_session_duration()
    now = time.time()
    try:
        conn = Connection(server, user=LDAP_BIND_DN, password=LDAP_BIND_PASS, auto_bind=True)
        conn.search(LDAP_BASE_DN, f'(sAMAccountName={GROUP_RDP_ACTIVE})', SUBTREE, attributes=['member'])
        if len(conn.entries) > 0:
            group = conn.entries[0]
            if 'member' in group:
                for member_dn in group.member.values:
                    try:
                        conn.search(member_dn, '(objectClass=*)', SUBTREE, attributes=['sAMAccountName'])
                        if len(conn.entries) > 0:
                            username = conn.entries[0].sAMAccountName.value
                            connected_at = get_connected_at(username)
                            expires_at = connected_at + duration if connected_at else None
                            remaining = (expires_at - now) if expires_at else None
                            active_users.append({
                                'dn': member_dn,
                                'username': username,
                                'connected_str': _fmt_time(connected_at),
                                'expires_str': _fmt_time(expires_at),
                                'remaining_str': _fmt_remaining(remaining),
                                'is_expired': remaining is not None and remaining <= 0,
                            })
                    except Exception as loop_e:
                        print(f"Erreur extraction nom depuis DN {member_dn} : {loop_e}")
        conn.unbind()
        return active_users
    except Exception as e:
        print(f"Erreur get_active_sessions : {e}")
        return []

def remove_user_from_active_group(user_dn):
    """Retire le DN de l'utilisateur du groupe RDP_ACTIVE_SESSIONS."""
    server = Server(LDAP_SERVER, get_info=ALL)
    try:
        conn = Connection(server, user=LDAP_BIND_DN, password=LDAP_BIND_PASS, auto_bind=True)
        conn.search(LDAP_BASE_DN, f'(sAMAccountName={GROUP_RDP_ACTIVE})', SUBTREE)
        if len(conn.entries) > 0:
            group_dn = conn.entries[0].entry_dn
            success = conn.modify(group_dn, {'member': [(MODIFY_DELETE, [user_dn])]})
            conn.unbind()
            return success
        conn.unbind()
        return False
    except Exception as e:
         print(f"Erreur remove_user : {e}")
         return False

def get_pc_from_ad(username):
    """Recherche un ordinateur dans l'AD qui contient le username dans son nom."""
    server = Server(LDAP_SERVER, get_info=ALL)
    try:
        conn = Connection(server, user=LDAP_BIND_DN, password=LDAP_BIND_PASS, auto_bind=True)
        search_filter = f'(&(objectClass=computer)(name=*{username}*))'
        conn.search(LDAP_BASE_DN, search_filter, SUBTREE, attributes=['name'])
        
        ad_pc = None
        if len(conn.entries) > 0:
            # On prend le premier PC trouvé
            ad_pc = str(conn.entries[0].name.value)
        conn.unbind()
        return ad_pc
    except Exception as e:
        app.logger.error(f"Erreur lors de la recherche du PC AD pour {username}: {e}")
    return None

# ==========================================
# ROUTES WEB (L'interface)
# ==========================================

@app.route('/', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        username = request.form.get('username')
        password = request.form.get('password')
        captcha = request.form.get('captcha')

        if not username or not password or not captcha:
             session['login_username'] = username or ''
             flash(t('fill_fields'), 'danger')
             return redirect(url_for('login'))

        # Vérification du Captcha
        expected_captcha = session.get('captcha_answer')
        if not expected_captcha or str(captcha).upper() != str(expected_captcha).upper():
            session['login_username'] = username
            flash(t('invalid_captcha'), 'danger')
            return redirect(url_for('login'))

        # Authentification AD
        app.logger.info(f"Tentative de connexion AD pour l'utilisateur: {username}")
        is_valid, user_dn, user_mail = ad_authenticate_and_get_dn(username, password)

        if is_valid:
            app.logger.info(f"Mot de passe valide pour l'utilisateur: {username}")
            if check_user_in_rdp_group(user_dn):
                app.logger.info(f"Utilisateur {username} vérifié dans le groupe {GROUP_RDP_USERS}.")
                session['username'] = username
                session['user_dn'] = user_dn
                if user_mail:
                    session['user_mail'] = user_mail
                return redirect(url_for('mfa'))
            else:
                app.logger.warning(f"Accès refusé pour {username} : non membre du groupe {GROUP_RDP_USERS}.")
                session['login_username'] = username
                flash(t('not_authorized'), 'danger')
                return redirect(url_for('login'))
        else:
            app.logger.warning(f"Échec d'authentification AD pour l'utilisateur: {username}")
            session['login_username'] = username
            flash(t('wrong_creds'), 'danger')
            return redirect(url_for('login'))

    # Génération du Captcha (Image)
    captcha_text = ''.join(random.choices(string.ascii_uppercase + string.digits, k=5))
    session['captcha_answer'] = captcha_text

    image = ImageCaptcha(width=280, height=90)
    data = image.generate(captcha_text)
    captcha_b64 = base64.b64encode(data.getvalue()).decode('utf-8')

    last_username = session.pop('login_username', '')
    return render_template('login.html', captcha_b64=captcha_b64, last_username=last_username)

@app.route('/captcha/refresh')
def captcha_refresh():
    captcha_text = ''.join(random.choices(string.ascii_uppercase + string.digits, k=5))
    session['captcha_answer'] = captcha_text
    image = ImageCaptcha(width=280, height=90)
    data = image.generate(captcha_text)
    captcha_b64 = base64.b64encode(data.getvalue()).decode('utf-8')
    return jsonify({'captcha_b64': captcha_b64})

SMTP_SERVER = os.environ.get('SMTP_SERVER', 'smtp.example.com')
SMTP_PORT   = int(os.environ.get('SMTP_PORT', '25'))
SMTP_USER   = os.environ.get('SMTP_USER') or None
SMTP_PASS   = os.environ.get('SMTP_PASS') or None
SMTP_FROM   = os.environ.get('SMTP_FROM', 'teleport@example.com')

def send_verification_email(to_email, code):
    try:
        msg = EmailMessage()
        msg.set_content(f"Votre code de vérification pour l'enrôlement MFA est : {code}\n\nCe code expirera dans quelques minutes.")
        msg['Subject'] = "Code de vérification MFA - Teleport"
        msg['From'] = SMTP_FROM
        msg['To'] = to_email

        s = smtplib.SMTP(SMTP_SERVER, SMTP_PORT, timeout=10)
        if SMTP_USER and SMTP_PASS:
            s.starttls()
            s.login(SMTP_USER, SMTP_PASS)
        s.send_message(msg)
        s.quit()
        return True
    except Exception as e:
        app.logger.error(f"Erreur d'envoi d'email à {to_email}: {e}")
        return False

@app.route('/verify_email', methods=['GET', 'POST'])
def verify_email():
    if 'username' not in session:
        return redirect(url_for('login'))

    username = session['username']
    user_mail = session.get('user_mail')

    if not user_mail:
        flash(t('no_email_ad'), 'danger')
        return redirect(url_for('login'))

    if request.method == 'POST':
        if 'send_code' in request.form:
            code = ''.join(random.choices(string.digits, k=6))
            session['email_code'] = code
            session['email_code_expires'] = time.time() + 600
            if send_verification_email(user_mail, code):
                flash(t('email_sent', email=user_mail), 'success')
            else:
                flash(t('email_error'), 'danger')
            return redirect(url_for('verify_email'))

        if 'verify_code' in request.form:
            code_input = request.form.get('code')
            expected_code = session.get('email_code')
            if time.time() > session.get('email_code_expires', 0):
                session.pop('email_code', None)
                session.pop('email_code_expires', None)
                flash(t('code_expired'), 'danger')
                return redirect(url_for('verify_email'))
            if expected_code and str(code_input) == str(expected_code):
                session['email_verified'] = True
                app.logger.info(f"Email vérifié pour le nouvel enrôlement de {username}")
                return redirect(url_for('mfa'))
            else:
                flash(t('invalid_email_code'), 'danger')

    expires_at = session.get('email_code_expires')
    return render_template('verify_email.html', email=user_mail, code_sent='email_code' in session, expires_at=expires_at)

@app.route('/mfa', methods=['GET', 'POST'])
def mfa():
    if 'username' not in session:
        return redirect(url_for('login'))

    username = session['username']
    secret = get_user_secret(username)
    is_new_enrollment = False

    # --- PHASE D'ENRÔLEMENT (Première connexion) ---
    if not secret:
        if not session.get('email_verified'):
            return redirect(url_for('verify_email'))

        if 'pending_secret' in session:
            secret = session['pending_secret']
        else:
            secret = pyotp.random_base32()
            session['pending_secret'] = secret
        is_new_enrollment = True

    totp = pyotp.TOTP(secret)

    if request.method == 'POST':
        code = request.form.get('code')
        # --- PHASE DE VÉRIFICATION ---
        if totp.verify(code):
            # Le code est bon !
            app.logger.info(f"Code MFA valide pour l'utilisateur: {username}")
            if is_new_enrollment:
                app.logger.info(f"Nouvel enrôlement MFA complété pour: {username}")
                save_user_secret(username, secret)
                session.pop('pending_secret', None)

            # Enregistrement du timestamp de connexion pour expiry individuelle
            save_connected_at(username)

            # Ajout au groupe AD Temporaire !
            if add_user_to_active_group(session['user_dn']):
                app.logger.info(f"Utilisateur {username} ajouté au groupe {GROUP_RDP_ACTIVE} avec succès.")
            else:
                app.logger.error(f"Échec d'ajout de {username} au groupe {GROUP_RDP_ACTIVE}.")

            session['mfa_authenticated'] = True
            return redirect(url_for('choose_pc'))
        else:
            app.logger.warning(f"Code MFA INVALIDE pour l'utilisateur: {username}")
            flash(t('invalid_mfa'), 'danger')

    # Génération du QR Code pour l'affichage
    provisioning_uri = totp.provisioning_uri(name=username, issuer_name="Teleport - RDP Secure")
    img = qrcode.make(provisioning_uri)
    buffered = io.BytesIO()
    img.save(buffered, format="PNG")
    qr_code_b64 = base64.b64encode(buffered.getvalue()).decode('utf-8')

    return render_template('mfa.html', qr_code=qr_code_b64, secret=secret, is_new_enrollment=is_new_enrollment)

@app.route('/choose_pc', methods=['GET', 'POST'])
def choose_pc():
    if not session.get('mfa_authenticated'):
        return redirect(url_for('login'))

    username = session['username']

    if request.method == 'POST':
        pc_name = request.form.get('pc_name', '').strip()
        if not pc_name:
            flash(t('enter_pc'), 'danger')
            return redirect(url_for('choose_pc'))

        # Mémoriser le nom du PC pour la prochaine fois
        save_last_pc(username, pc_name)

        domain_suffix = f'.{AD_DOMAIN}' if AD_DOMAIN else ''
        if domain_suffix and not pc_name.endswith(domain_suffix):
            pc_target = f"{pc_name}{domain_suffix}"
        else:
            pc_target = pc_name

        rdp_user = f"{RDP_DOMAIN_PREFIX}\\{username}" if RDP_DOMAIN_PREFIX else username
        rdp_content = f"""full address:s:{pc_target}
username:s:{rdp_user}
gatewayhostname:s:{RDP_GATEWAY_HOST}
gatewayusagemethod:i:1
gatewaycredentialssource:i:4
gatewayprofileusagemethod:i:1
prompt for credentials:i:0
promptcredentialonce:i:0
use multimon:i:1
audiomode:i:0
audiocapturemode:i:1
camerastoredirect:s:*
redirectprinters:i:0
redirectclipboard:i:0
redirectsmartcards:i:0
redirectposdevices:i:0
redirectcomports:i:0
drivestoredirect:s:
"""
        app.logger.info(f"Fichier RDP généré pour l'utilisateur: {username}, cible: {pc_target}")

        return send_file(
            io.BytesIO(rdp_content.encode('utf-8')),
            mimetype='application/x-rdp',
            as_attachment=True,
            download_name=f'Connexion_{pc_name}.rdp'
        )

    # Récupérer le dernier PC utilisé
    last_pc = get_last_pc(username)

    # Si vide, on cherche d'abord dans l'AD, sinon on propose par défaut L + le nom de famille ou sAMAccountName
    if not last_pc:
         ad_pc = get_pc_from_ad(username)
         if ad_pc:
             last_pc = ad_pc
         else:
             last_pc = f"L{username.upper()}"

    is_admin = is_user_admin(session['user_dn'])
    is_new_enrollment = bool(session.get('email_verified'))

    return render_template('choose_pc.html', last_pc=last_pc, is_admin=is_admin, is_new_enrollment=is_new_enrollment)

@app.route('/admin')
def admin():
    if 'username' not in session:
         return redirect(url_for('login'))

    if not is_user_admin(session['user_dn']):
         app.logger.warning(f"Tentative d'accès non autorisé à l'admin par: {session['username']}")
         flash(t('access_denied_admin'), "danger")
         return redirect(url_for('choose_pc'))

    active_sessions = get_active_sessions()
    mfa_users = get_all_mfa_users()
    logs = get_recent_logs(50)
    current_cron = get_current_cron_interval()
    session_duration = get_session_duration()

    app.logger.info(f"Interface d'administration consultée par: {session['username']}")
    return render_template('admin.html', active_sessions=active_sessions, mfa_users=mfa_users, logs=logs, current_cron=current_cron, session_duration=session_duration)

@app.route('/admin/set_timer', methods=['POST'])
def set_timer():
    if 'username' not in session or not is_user_admin(session['user_dn']):
        flash(t('access_denied'), "danger")
        return redirect(url_for('login'))

    cron_expr = request.form.get('cron_expr')
    if cron_expr:
        if update_cron_interval(cron_expr):
            app.logger.warning(f"ACTION ADMIN: {session['username']} a modifié le délai de session à : {cron_expr}")
            flash(t('timer_success'), "success")
        else:
            flash(t('timer_error'), "danger")

    return redirect(url_for('admin'))

@app.route('/admin/set_duration', methods=['POST'])
def set_duration():
    if 'username' not in session or not is_user_admin(session['user_dn']):
        flash(t('access_denied'), "danger")
        return redirect(url_for('login'))

    duration = request.form.get('duration')
    if duration and duration.isdigit() and int(duration) > 0:
        set_session_duration(int(duration))
        app.logger.warning(f"ACTION ADMIN: {session['username']} a modifié la durée de session à {duration}s ({int(duration)//3600}h)")
        flash(t('duration_set_success'), "success")
    else:
        flash(t('timer_error'), "danger")

    return redirect(url_for('admin'))

@app.route('/admin/reset_mfa/<username>', methods=['POST'])
def reset_mfa(username):
    if 'username' not in session or not is_user_admin(session['user_dn']):
        flash(t('access_denied'), "danger")
        return redirect(url_for('login'))

    delete_user_secret(username)
    app.logger.warning(f"ACTION ADMIN: L'administrateur {session['username']} a réinitialisé le MFA de: {username}")
    flash(t('mfa_reset_success', username=username), "success")
    return redirect(url_for('admin'))

@app.route('/admin/kick_user', methods=['POST'])
def kick_user():
    if 'username' not in session or not is_user_admin(session['user_dn']):
        flash(t('access_denied'), "danger")
        return redirect(url_for('login'))

    user_dn = request.form.get('user_dn')
    if user_dn:
        if remove_user_from_active_group(user_dn):
            app.logger.warning(f"ACTION ADMIN: L'administrateur {session['username']} a déconnecté le DN: {user_dn} du groupe actif.")
            flash(t('kick_success'), "success")
        else:
            app.logger.error(f"ACTION ADMIN ÉCHOUÉE: Impossible pour {session['username']} de déconnecter le DN: {user_dn}.")
            flash(t('kick_error'), "danger")

    return redirect(url_for('admin'))

@app.route('/logout')
def logout():
    username = session.get('username', 'Inconnu')
    app.logger.info(f"Déconnexion de l'utilisateur: {username}")
    session.clear()
    return redirect(url_for('login'))

if __name__ == '__main__':
    # Mode Production : Pour plus de performances, utilisez un vrai serveur WSGI
    # Commande recommandée : gunicorn -w 4 -b 0.0.0.0:5000 app:app
    app.run(debug=False, host='0.0.0.0', port=5000)
