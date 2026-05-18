import os
from ldap3 import Server, Connection, ALL, SUBTREE
import sys

LDAP_SERVER   = os.environ.get('LDAP_SERVER',   'ldap://dc.example.com:389')
LDAP_BASE_DN  = os.environ.get('LDAP_BASE_DN',  'DC=example,DC=com')
LDAP_BIND_DN  = os.environ.get('LDAP_BIND_DN',  f'CN=svc-teleport,OU=ServiceAccounts,{os.environ.get("LDAP_BASE_DN","DC=example,DC=com")}')
LDAP_BIND_PASS = os.environ.get('LDAP_BIND_PASS', '')
TEST_USERNAME  = os.environ.get('TEST_USERNAME', 'testuser')

server = Server(LDAP_SERVER, get_info=ALL)
try:
    conn = Connection(server, user=LDAP_BIND_DN, password=LDAP_BIND_PASS, auto_bind=True)

    conn.search(LDAP_BASE_DN, f'(sAMAccountName={TEST_USERNAME})', SUBTREE)
    for entry in conn.entries:
        print(f"User DN: {entry.entry_dn}")

    conn.search(LDAP_BASE_DN, '(name=Administrators)', SUBTREE)
    for entry in conn.entries:
        print(f"Administrators Object: {entry.entry_dn} - Type: {entry.objectClass}")

    conn.unbind()
except Exception as e:
    print(f"Erreur: {e}")
