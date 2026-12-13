import test from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import { WIFI_DIAGNOSTICS_COMMAND, WIFI_STAGE_PROFILE_COMMAND, WIFI_CHECKPOINT_TEST_COMMAND, WIFI_RECOVERY_AUDIT_COMMAND } from '../src/pages/clientdetailspage/terminal/wifiSupportCommands.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const dialog = readFileSync(path.join(HERE, '../src/pages/clientdetailspage/terminal/ClientTerminalDialog.jsx'), 'utf8');

function requireValidScript(command, marker) {
  assert.match(command.split('\n')[0], new RegExp(`^cat <<'${marker}' \\| sudo bash$`));
  const wrapper = spawnSync('bash', ['-n'], { input: command, encoding: 'utf8' });
  assert.equal(wrapper.status, 0, wrapper.stderr);
  const lines = command.trim().split('\n');
  assert.equal(lines.at(-1), marker);
  const body = spawnSync('bash', ['-n'], { input: lines.slice(1, -1).join('\n'), encoding: 'utf8' });
  assert.equal(body.status, 0, body.stderr);
}

test('WiFi helpers are valid bash and available only as Admin support commands', () => {
  requireValidScript(WIFI_DIAGNOSTICS_COMMAND, 'CLIENTFLOW_WIFI_DIAGNOSTICS');
  requireValidScript(WIFI_STAGE_PROFILE_COMMAND, 'CLIENTFLOW_WIFI_STAGE');
  assert.match(dialog, /label: "WiFi \/ NetworkManager diagnose", command: WIFI_DIAGNOSTICS_COMMAND, adminOnly: true/);
  assert.match(dialog, /label: "Tilføj WiFi-profil \(uden aktivering\)", command: WIFI_STAGE_PROFILE_COMMAND, adminOnly: true/);
  assert.match(dialog, /const itemDisabled = terminalDisabled \|\| \(item\.adminOnly && !isAdminMode\)/);
});

test('diagnostics are read-only and omit secrets and active rescans', () => {
  assert.match(WIFI_DIAGNOSTICS_COMMAND, /nmcli .*wifi list --rescan no/);
  assert.match(WIFI_DIAGNOSTICS_COMMAND, /nmcli .*connection show --active/);
  assert.doesNotMatch(WIFI_DIAGNOSTICS_COMMAND, /nmcli\s+(?:device\s+disconnect|connection\s+(?:up|down|modify|add|delete|load)|radio\s+wifi\s+on)/);
  assert.doesNotMatch(WIFI_DIAGNOSTICS_COMMAND, /--show-secrets|journalctl/);
});

test('profile setup stages a protected NetworkManager keyfile and never changes active connection', () => {
  assert.match(WIFI_STAGE_PROFILE_COMMAND, /read -r -s -p .* psk <\/dev\/tty/);
  assert.match(WIFI_STAGE_PROFILE_COMMAND, /approval.*OPRET/);
  assert.match(WIFI_STAGE_PROFILE_COMMAND, /umask 077/);
  assert.match(WIFI_STAGE_PROFILE_COMMAND, /set \+x/);
  assert.match(WIFI_STAGE_PROFILE_COMMAND, /\/run\/clientflow-wifi-stage/);
  assert.match(WIFI_STAGE_PROFILE_COMMAND, /install -m 0600/);
  assert.match(WIFI_STAGE_PROFILE_COMMAND, /nmcli connection load "\$target"/);
  assert.match(WIFI_STAGE_PROFILE_COMMAND, /autoconnect=false/);
  assert.match(WIFI_STAGE_PROFILE_COMMAND, /active_before=/);
  assert.match(WIFI_STAGE_PROFILE_COMMAND, /ACTIVE_CONNECTION_UNCHANGED=yes/);
  assert.match(WIFI_STAGE_PROFILE_COMMAND, /trap cleanup EXIT/);
  assert.match(WIFI_STAGE_PROFILE_COMMAND, /WIFI_PROFILE_STAGED=PASS/);
  assert.doesNotMatch(WIFI_STAGE_PROFILE_COMMAND, /nmcli\s+connection\s+(?:up|down|modify)|nmcli\s+device\s+(?:connect|disconnect)|nmcli\s+radio\s+wifi\s+on/);
  assert.doesNotMatch(WIFI_STAGE_PROFILE_COMMAND, /connection\.autoconnect yes|autoconnect=true/);
});

test('PSK is not supplied in argv, environment, logging or the rendered support-command preview', () => {
  assert.match(WIFI_STAGE_PROFILE_COMMAND, /printf 'psk=%s\\n' "\$escaped_psk"/);
  assert.doesNotMatch(WIFI_STAGE_PROFILE_COMMAND, /nmcli[^\n]*\b(?:psk|password)\b/i);
  assert.doesNotMatch(WIFI_STAGE_PROFILE_COMMAND, /export\s+(?:psk|password)|echo[^\n]*\$psk|set -x/);
  assert.match(dialog, /guide\?\.purpose \|\| item\.description/);
  assert.match(dialog, /WIFI_STAGE_PROFILE_COMMAND.*description: "Interaktiv/);
});

test('all 15 original specialized support commands remain available', () => {
  const labels = [
    'ClientFlow samlet status', 'Display / kiosk browser', 'Aktiv release / updater',
    'Livestream v2 status', 'Terminal status', 'Remote Desktop status',
    'Aktive ClientFlow units', 'Ubuntu / APT health', 'Disk, RAM og oppetid',
    'Netværk, DNS, tid og backend', 'Display/browser logs', 'Status/System logs',
    'Livestream logs', 'Terminal logs', 'Remote Desktop logs',
  ];
  for (const label of labels) assert.ok(dialog.includes(`label: "${label}"`), `Missing existing command: ${label}`);
});

test('safe remote WiFi test requires NetworkManager checkpoint and a human confirmation', () => {
  requireValidScript(WIFI_CHECKPOINT_TEST_COMMAND, 'CLIENTFLOW_WIFI_CHECKPOINT');
  assert.match(dialog, /label: "Test gemt WiFi \(auto-rollback\)".*adminOnly: true/);
  assert.match(WIFI_CHECKPOINT_TEST_COMMAND, /device checkpoint --timeout 120/);
  assert.match(WIFI_CHECKPOINT_TEST_COMMAND, /nmcli connection up uuid "\$uuid" ifname "\$iface" <\/dev\/tty/);
  assert.match(WIFI_CHECKPOINT_TEST_COMMAND, /autoconnect.*'no'/);
  assert.match(WIFI_CHECKPOINT_TEST_COMMAND, /approval.*'TEST'/);
  assert.doesNotMatch(WIFI_CHECKPOINT_TEST_COMMAND, /(?:show-password|show-secrets|connection modify|nmcli connection delete|nmcli radio wifi)/);
  assert.doesNotMatch(WIFI_CHECKPOINT_TEST_COMMAND, /--timeout 0/);
});


test('WiFi recovery audit is read-only and never dumps unfiltered logs', () => {
  requireValidScript(WIFI_RECOVERY_AUDIT_COMMAND, 'CLIENTFLOW_WIFI_RECOVERY');
  assert.match(dialog, /label: "WiFi udfald og recovery".*adminOnly: true/);
  assert.match(WIFI_RECOVERY_AUDIT_COMMAND, /journalctl -b --since/);
  assert.match(WIFI_RECOVERY_AUDIT_COMMAND, /re\.compile/);
  assert.doesNotMatch(WIFI_RECOVERY_AUDIT_COMMAND, /(?:--show-secrets|show-password|connection up|connection down|device disconnect|radio wifi)/);
});


test('WiFi staging preserves literal leading/trailing spaces, tabs and backslashes', () => {
  const lines = WIFI_STAGE_PROFILE_COMMAND.split('\n');
  const reads = ['ssid', 'psk'].map(name => {
    const line = lines.find(value => value.endsWith(' ' + name + ' </dev/tty'));
    assert.ok(line, 'missing interactive read for ' + name);
    return line.replace(' </dev/tty', '');
  });
  const escaping = lines.filter(value => /^escaped_(ssid|psk)=/.test(value));
  const result = spawnSync('bash', ['-euc', [
    ...reads,
    ...escaping,
    "printf '%s\\n' \"$escaped_ssid\" \"$escaped_psk\"",
  ].join('\n')], {
    input: '  test\\s\t \n  abc\\def  \n',
    encoding: 'utf8',
  });
  assert.equal(result.status, 0, result.stderr);
  assert.equal(result.stdout, '\\s\\stest\\\\s\\t\\s\n\\s\\sabc\\\\def\\s\\s\n');
});
