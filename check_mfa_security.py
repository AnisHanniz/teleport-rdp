#!/usr/bin/env python3
import os
import sys
import datetime
from pathlib import Path

# Chemin vers le log. Si le script est exécuté par Checkmk (ex: /usr/lib/check_mk_agent/local),
# il faut mettre le chemin absolu vers le log.
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
LOG_FILE = "/opt/portail/mfa_security.log" 
MINUTES_WINDOW = 4320

def get_log_stats():
    if not os.path.exists(LOG_FILE):
        return 0, 0

    now = datetime.datetime.now()
    threshold_time = now - datetime.timedelta(minutes=MINUTES_WINDOW)

    wrong_pass_count = 0
    wrong_mfa_count = 0

    try:
        with open(LOG_FILE, 'r', encoding='utf-8') as f:
            for line in f:
                # Format attendu : 2023-10-25 15:30:45,123 - LEVEL - Message
                parts = line.split(' - ')
                if len(parts) >= 3:
                    date_str = parts[0].split(',')[0]
                    try:
                        log_time = datetime.datetime.strptime(date_str, "%Y-%m-%d %H:%M:%S")
                        if log_time >= threshold_time:
                            if "Échec d'authentification AD pour l'utilisateur" in line:
                                wrong_pass_count += 1
                            elif "Code MFA INVALIDE pour l'utilisateur" in line:
                                wrong_mfa_count += 1
                    except ValueError:
                        continue
    except Exception as e:
        print(f"3 MFA_Security - Erreur de lecture du log: {e}")
        sys.exit(0)

    return wrong_pass_count, wrong_mfa_count

def main():
    wrong_pass_count, wrong_mfa_count = get_log_stats()

    # 0=OK, 1=WARNING, 2=CRITICAL
    status = 0
    status_text = f"OK - {wrong_pass_count} echecs mot de passe AD, {wrong_mfa_count} echecs MFA (sur {MINUTES_WINDOW} min)"

    if wrong_mfa_count >= 3:
        status = 2
        status_text = f"CRITICAL - {wrong_mfa_count} tentatives MFA invalides en {MINUTES_WINDOW} min (>= 3)"
    elif wrong_pass_count >= 5:
        status = 1
        status_text = f"WARNING - {wrong_pass_count} echecs mot de passe AD en {MINUTES_WINDOW} min (>= 5)"

    # Format Checkmk: STATUS ITEM_NAME PERF_DATA OUTPUT
    print(f"{status} MFA_Security ad_failures={wrong_pass_count}|mfa_failures={wrong_mfa_count} {status_text}")

if __name__ == '__main__':
    main()
