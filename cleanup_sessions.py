import time
import sqlite3
import os
from ldap3 import Server, Connection, ALL, SUBTREE, MODIFY_DELETE

# ==========================================
# CONFIGURATION LDAP
# ==========================================
import os as _os
LDAP_SERVER      = _os.environ.get('LDAP_SERVER',   'ldap://dc.example.com:389')
LDAP_BASE_DN     = _os.environ.get('LDAP_BASE_DN',  'DC=example,DC=com')
LDAP_BIND_DN     = _os.environ.get('LDAP_BIND_DN',  f'CN=svc-teleport,OU=ServiceAccounts,{_os.environ.get("LDAP_BASE_DN","DC=example,DC=com")}')
LDAP_BIND_PASS   = _os.environ.get('LDAP_BIND_PASS', '')
GROUP_RDP_ACTIVE = _os.environ.get('GROUP_RDP_ACTIVE', 'RDP_ACTIVE_SESSIONS')

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'mfa_secrets.db')

# ==========================================
# FONCTIONS DB
# ==========================================
def get_session_duration():
    try:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute("SELECT value FROM config WHERE key='session_duration'")
        result = c.fetchone()
        conn.close()
        return int(result[0]) if result else 28800
    except Exception:
        return 28800

def get_connected_at(username):
    try:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute("SELECT connected_at FROM users WHERE username=?", (username,))
        result = c.fetchone()
        conn.close()
        return result[0] if result and result[0] else None
    except Exception:
        return None

# ==========================================
# NETTOYAGE PAR EXPIRY INDIVIDUELLE
# ==========================================
def cleanup_active_group():
    duration = get_session_duration()
    now = time.time()
    h, m = divmod(duration // 60, 60)
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] Démarrage nettoyage — durée de session : {h}h{m:02d}m")

    server = Server(LDAP_SERVER, get_info=ALL)
    try:
        conn = Connection(server, user=LDAP_BIND_DN, password=LDAP_BIND_PASS, auto_bind=True)

        conn.search(LDAP_BASE_DN, f'(sAMAccountName={GROUP_RDP_ACTIVE})', SUBTREE, attributes=['member'])
        if not conn.entries:
            print(f"Erreur : Groupe {GROUP_RDP_ACTIVE} introuvable.")
            return

        group = conn.entries[0]
        group_dn = group.entry_dn

        if 'member' not in group or not group.member.values:
            print("Groupe vide, rien à faire.")
            conn.unbind()
            return

        to_remove = []
        kept = 0

        for member_dn in group.member.values:
            try:
                conn.search(member_dn, '(objectClass=*)', SUBTREE, attributes=['sAMAccountName'])
                if not conn.entries:
                    to_remove.append(member_dn)
                    print(f"  → DN introuvable dans AD, retiré : {member_dn}")
                    continue

                username = conn.entries[0].sAMAccountName.value
                connected_at = get_connected_at(username)

                if connected_at is None:
                    # Pas de timestamp (session antérieure à la mise à jour) — retirer
                    to_remove.append(member_dn)
                    print(f"  → {username}: aucun timestamp de connexion, retiré (session legacy)")
                else:
                    elapsed = now - connected_at
                    remaining = duration - elapsed
                    if elapsed > duration:
                        to_remove.append(member_dn)
                        eh, em = divmod(int(elapsed) // 60, 60)
                        print(f"  → {username}: expiré ({eh}h{em:02d}m écoulées > {h}h{m:02d}m), retiré")
                    else:
                        kept += 1
                        rh, rm = divmod(int(remaining) // 60, 60)
                        print(f"  ✓ {username}: valide, expire dans {rh}h{rm:02d}m")
            except Exception as e:
                print(f"  Erreur pour DN {member_dn}: {e}")

        if to_remove:
            success = conn.modify(group_dn, {'member': [(MODIFY_DELETE, to_remove)]})
            if success:
                print(f"[OK] {len(to_remove)} session(s) expirée(s) retirée(s), {kept} conservée(s).")
            else:
                print(f"[ERREUR] Échec LDAP modify : {conn.result}")
        else:
            print(f"[OK] Aucune session expirée. {kept} session(s) active(s).")

        conn.unbind()
    except Exception as e:
        print(f"Erreur critique lors du nettoyage : {e}")

if __name__ == "__main__":
    cleanup_active_group()
