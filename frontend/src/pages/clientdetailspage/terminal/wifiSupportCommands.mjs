// Admin-only ClientFlow network helpers. The profile setup deliberately never activates WiFi.
export const WIFI_DIAGNOSTICS_COMMAND = `cat <<'CLIENTFLOW_WIFI_DIAGNOSTICS' | sudo bash
set -uo pipefail

echo "=== ClientFlow WiFi / netværk (kun læsning) ==="
if ! command -v nmcli >/dev/null 2>&1; then
  echo "NetworkManager / nmcli findes ikke."
  exit 1
fi

echo
 echo "== NetworkManager =="
nmcli -f RUNNING,STATE,CONNECTIVITY general status 2>&1 || true
 echo "== Radio =="
nmcli radio wifi 2>&1 || true
 echo "== Enheder =="
nmcli -f DEVICE,TYPE,STATE,CONNECTION device status 2>&1 || true
 echo "== Aktive forbindelser (ingen secrets) =="
nmcli -f NAME,UUID,TYPE,DEVICE connection show --active 2>&1 || true
 echo "== Gemte WiFi-profiler (ingen secrets) =="
nmcli -f NAME,UUID,TYPE,AUTOCONNECT connection show 2>&1 | grep -E '^(NAME|.*wifi.*|.*802-11-wireless.*)' || true
 echo "== Kendte WiFi-netværk (ingen tvungen rescan) =="
nmcli -f IN-USE,SSID,SIGNAL,SECURITY device wifi list --rescan no 2>&1 || true
 echo "== IP og routing =="
ip -br address show 2>&1 || true
ip route show default 2>&1 || true
ip -6 route show default 2>&1 || true
 echo "== DNS =="
resolvectl dns 2>&1 || true
 echo "== NetworkManager status =="
systemctl is-active NetworkManager.service 2>&1 || true
 echo "WIFI_DIAGNOSTICS=COMPLETE"
CLIENTFLOW_WIFI_DIAGNOSTICS`;

export const WIFI_STAGE_PROFILE_COMMAND = `cat <<'CLIENTFLOW_WIFI_STAGE' | sudo bash
set -euo pipefail
set +x
umask 077
export LC_ALL=C

echo '=== ClientFlow: opret WiFi-profil uden forbindelsesskift ==='
echo 'Der oprettes en gemt WPA2/WPA3-profil; aktivt netværk, routing og autoconnect ændres ikke.'
echo 'WiFi-omkobling kræver en særskilt plan med sikker rollback eller fysisk adgang.'

if [[ "$(id -u)" -ne 0 ]]; then
  echo 'FEJL: Kræver autoriseret Admin-terminal/root.'
  exit 1
fi
if ! command -v nmcli >/dev/null 2>&1 || ! command -v install >/dev/null 2>&1; then
  echo 'FEJL: NetworkManager/nmcli eller install mangler.'
  exit 1
fi
if [[ "$(nmcli -g RUNNING general status 2>/dev/null | head -1)" != 'running' ]]; then
  echo 'FEJL: NetworkManager er ikke aktiv.'
  exit 1
fi
if [[ ! -d /etc/NetworkManager/system-connections ]]; then
  echo 'FEJL: NetworkManagers systemprofilmappe mangler.'
  exit 1
fi
if [[ ! -r /dev/tty ]]; then
  echo 'FEJL: Interaktiv TTY kræves. Adgangskoden må ikke indgå i en kommando.'
  exit 1
fi

nmcli -f DEVICE,TYPE,STATE,CONNECTION device status
printf '\\n'
read -r -p 'WiFi-interface (fx wlp2s0): ' iface </dev/tty
if [[ -z "$iface" ]] || ! nmcli -t -f DEVICE,TYPE device status | grep -Fxq "$iface:wifi"; then
  echo 'FEJL: Vælg et eksisterende WiFi-interface.'
  exit 1
fi
IFS= read -r -p 'WiFi-SSID (netværksnavn): ' ssid </dev/tty
if [[ -z "$ssid" || "$ssid" == *$'\\r'* || "$ssid" == *$'\\n'* ]] || (( \${#ssid} > 32 )); then
  echo 'FEJL: SSID skal være 1–32 bytes og uden linjeskift.'
  exit 1
fi
read -r -p 'Skjult SSID? [j/N]: ' hidden </dev/tty
case "$hidden" in ''|n|N|j|J) ;; *) echo 'FEJL: Svar j eller n.'; exit 1 ;; esac
read -r -p 'Sikkerhed (1=WPA2/WPA3-overgang, 2=WPA3 SAE) [1]: ' security </dev/tty
case "$security" in
  ''|1) key_mgmt='wpa-psk' ;;
  2) key_mgmt='sae' ;;
  *) echo 'FEJL: Vælg 1 eller 2.'; exit 1 ;;
esac
IFS= read -r -s -p 'WiFi-adgangskode (vises ikke): ' psk </dev/tty
printf '\\n'
if [[ "$psk" == *$'\\r'* || "$psk" == *$'\\n'* ]]; then
  unset psk
  echo 'FEJL: Adgangskoden må ikke indeholde linjeskift.'
  exit 1
fi
if [[ "$key_mgmt" == 'wpa-psk' ]]; then
  if (( \${#psk} < 8 || \${#psk} > 63 )) && ! { (( \${#psk} == 64 )) && [[ "$psk" =~ ^[0-9a-fA-F]{64}$ ]]; }; then
    unset psk
    echo 'FEJL: WPA2 kræver 8–63 bytes eller 64 hex-tegn.'
    exit 1
  fi
elif [[ -z "$psk" || \${#psk} -gt 63 ]]; then
  unset psk
  echo 'FEJL: WPA3-adgangskode skal være 1–63 bytes.'
  exit 1
fi
read -r -p 'Skriv OPRET for kun at gemme profilen: ' approval </dev/tty
if [[ "$approval" != 'OPRET' ]]; then
  unset psk
  echo 'AFBRUDT: Ingen ændringer.'
  exit 0
fi

# Use bash builtins and a root-only /run keyfile; NEVER pass the secret in process argv.
# The persistent NetworkManager profile must hold the PSK for later activation.
uuid="$(cat /proc/sys/kernel/random/uuid)"
profile="ClientFlow WiFi - $uuid"
stage_dir="$(mktemp -d /run/clientflow-wifi-stage.XXXXXXXX)"
stage_path="$stage_dir/profile.nmconnection"
target="/etc/NetworkManager/system-connections/clientflow-$uuid.nmconnection"
installed=0
cleanup() {
  if [[ "$installed" == 1 ]]; then
    nmcli connection delete uuid "$uuid" >/dev/null 2>&1 || true
    rm -f -- "$target"
    echo 'Ufuldstændig WiFi-profil: oprydning forsøgt.'
  fi
  rm -f -- "$stage_path" 2>/dev/null || true
  rmdir -- "$stage_dir" 2>/dev/null || true
  unset psk escaped_psk
}
trap cleanup EXIT
trap 'exit 1' INT TERM HUP
if [[ -e "$target" ]]; then
  echo 'FEJL: Den genererede profil findes allerede.'
  exit 1
fi

# GLib keyfile strings use backslash escapes. Never interpolate raw newlines.
escaped_ssid="\${ssid//\\\\/\\\\\\\\}"
escaped_psk="\${psk//\\\\/\\\\\\\\}"
# Escape whitespace after backslashes so GLib does not trim keyfile values.
escaped_ssid="\${escaped_ssid// /\\\\s}"
escaped_psk="\${escaped_psk// /\\\\s}"
escaped_ssid="\${escaped_ssid//$'\\t'/\\\\t}"
escaped_psk="\${escaped_psk//$'\\t'/\\\\t}"
{
  printf '%s\\n' '[connection]'
  printf 'id=%s\\n' "$profile"
  printf 'uuid=%s\\n' "$uuid"
  printf '%s\\n' 'type=wifi' "interface-name=$iface" 'autoconnect=false' ''
  printf '%s\\n' '[wifi]' 'mode=infrastructure'
  printf 'ssid=%s\\n' "$escaped_ssid"
  printf 'hidden=%s\\n' "$( [[ "$hidden" == 'j' || "$hidden" == 'J' ]] && echo true || echo false )"
  printf '%s\\n' 'security=802-11-wireless-security' '' '[wifi-security]'
  printf 'key-mgmt=%s\\n' "$key_mgmt"
  printf 'psk=%s\\n' "$escaped_psk"
  printf '%s\\n' '' '[ipv4]' 'method=auto' 'route-metric=600' '' '[ipv6]' 'method=auto' 'route-metric=600'
} > "$stage_path"
unset psk escaped_psk
chmod 0600 "$stage_path"
active_before="$(nmcli -t -f UUID,DEVICE connection show --active)"
install -m 0600 -- "$stage_path" "$target"
installed=1
nmcli connection load "$target" >/dev/null
if [[ "$(nmcli -g connection.autoconnect connection show uuid "$uuid")" != 'no' ]]; then
  echo 'FEJL: Ny profil er ikke markeret som inaktiv.'
  exit 1
fi
if [[ "$(nmcli -t -f UUID,DEVICE connection show --active)" != "$active_before" ]]; then
  echo 'FEJL: Aktiv forbindelse blev ændret; undersøges straks.'
  exit 1
fi
installed=0
printf '%s\\n' 'WIFI_PROFILE_STAGED=PASS' "PROFILE_UUID=$uuid" 'AUTOCONNECT=no' 'ACTIVE_CONNECTION_UNCHANGED=yes'
echo 'WiFi er IKKE aktiveret. Planlæg omkobling med rollback før netværksskift.'
CLIENTFLOW_WIFI_STAGE`;


// Explicit opt-in connectivity test. NetworkManager owns the rollback timer;
// the terminal connection is not needed for rollback if the uplink disappears.
export const WIFI_CHECKPOINT_TEST_COMMAND = `cat <<'CLIENTFLOW_WIFI_CHECKPOINT' | sudo bash
set -euo pipefail
set +x
export LC_ALL=C

echo '=== ClientFlow: WiFi-test med automatisk rollback ==='
echo 'Kræver en allerede gemt ClientFlow WiFi-profil og fysisk fallback ved første test.'
echo 'NetworkManager gendanner netværket efter 120 sekunder, medmindre du skriver Yes.'
if [[ "$(id -u)" -ne 0 || ! -r /dev/tty ]]; then
  echo 'FEJL: Autoriseret Admin-terminal med interaktiv TTY kræves.'
  exit 1
fi
if ! command -v nmcli >/dev/null 2>&1; then
  echo 'FEJL: nmcli mangler.'
  exit 1
fi
if ! nmcli device checkpoint --help 2>&1 | grep -q -- '--timeout'; then
  echo 'FEJL: NetworkManager understøtter ikke den nødvendige checkpoint/rollback.'
  exit 1
fi
echo '== Gemte profiler (ingen hemmeligheder) =='
nmcli -f NAME,UUID,TYPE,DEVICE,AUTOCONNECT connection show
read -r -p 'UUID for ClientFlow WiFi-profil: ' uuid </dev/tty
if [[ ! "$uuid" =~ ^[0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$ ]]; then
  echo 'FEJL: Ugyldig UUID.'
  exit 1
fi
profile_name="$(nmcli -g connection.id connection show uuid "$uuid" 2>/dev/null)"
profile_type="$(nmcli -g connection.type connection show uuid "$uuid" 2>/dev/null)"
autoconnect="$(nmcli -g connection.autoconnect connection show uuid "$uuid" 2>/dev/null)"
if [[ "$profile_name" != 'ClientFlow WiFi - '* || "$profile_type" != '802-11-wireless' || "$autoconnect" != 'no' ]]; then
  echo 'FEJL: Kun oprettede, inaktive ClientFlow WiFi-profiler kan testes.'
  exit 1
fi
read -r -p 'WiFi-interface (fx wlp2s0): ' iface </dev/tty
if [[ -z "$iface" ]] || ! nmcli -t -f DEVICE,TYPE device status | grep -Fxq "$iface:wifi"; then
  echo 'FEJL: Interface findes ikke eller er ikke WiFi.'
  exit 1
fi
read -r -p 'Skriv TEST for at starte en netværkstest med automatisk rollback: ' approval </dev/tty
if [[ "$approval" != 'TEST' ]]; then
  echo 'AFBRUDT: Ingen ændringer.'
  exit 0
fi
# A genuine NetworkManager checkpoint (not a shell sleep/revert promise).
# Explicit </dev/tty is essential: the support-command wrapper consumes stdin.
# NetworkManager itself asks for 'Yes' to commit, otherwise rolls back.
echo 'NetworkManager spørger efter Yes, hvis forbindelsen kan bekræftes.'
nmcli device checkpoint --timeout 120 "$iface" -- nmcli connection up uuid "$uuid" ifname "$iface" </dev/tty
echo 'WiFi-test afsluttet. Kontroller forbindelse og routing med netværksdiagnosen.'
CLIENTFLOW_WIFI_CHECKPOINT`;


export const WIFI_RECOVERY_AUDIT_COMMAND = `cat <<'CLIENTFLOW_WIFI_RECOVERY' | sudo bash
set -uo pipefail

echo "=== ClientFlow WiFi: hændelser / recovery (kun læsning) ==="
echo "== Aktuel uplink =="
nmcli -f RUNNING,STATE,CONNECTIVITY general status 2>&1 || true
nmcli -f DEVICE,TYPE,STATE,CONNECTION device status 2>&1 || true
ip route show default 2>&1 || true

echo
 echo "== NetworkManager / WiFi radio / DNS =="
for unit in NetworkManager.service systemd-resolved.service wpa_supplicant.service; do
  printf '%s: ' "$unit"
  systemctl is-active "$unit" 2>&1 || true
done

echo
 echo "== Netværkshændelser seneste 30 minutter =="
# Filter by event names, not by arbitrary journal messages: raw journals may
# contain URLs and secrets from third-party processes. Do not display PSK.
journalctl -b --since '30 minutes ago' --no-pager -o json \
  -u NetworkManager.service -u systemd-resolved.service -u wpa_supplicant.service 2>/dev/null | python3 -c '
import json, re, sys
wanted = re.compile(r"state change:|CTRL-EVENT-(DISCONNECTED|CONNECTED|AUTH-REJECT)|rfkill:|radio-control|CONNECTED_GLOBAL|DISCONNECTED|new lease|DNS server list", re.I)
sensitive = re.compile(r"(?i)(psk|password|secret|token|authorization|cookie)(\s*[:=]\s*)([^\s,]+)")
rows = []
for raw in sys.stdin:
    try:
        row = json.loads(raw)
        msg = str(row.get("MESSAGE", ""))
        if not wanted.search(msg):
            continue
        msg = sensitive.sub(lambda match: match.group(1) + match.group(2) + "[REDACTED]", msg)
        rows.append(msg[:450])
    except (ValueError, TypeError):
        continue
for msg in rows[-80:]:
    print(msg)
' || true

echo "WIFI_RECOVERY_AUDIT=COMPLETE"
CLIENTFLOW_WIFI_RECOVERY`;
