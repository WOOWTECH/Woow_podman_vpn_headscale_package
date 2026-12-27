#!/usr/bin/env python3
"""The app settings contract (protocol v2) of this package, checked without podman, systemd or a real install.

The Cockpit page (Tools > Applications > <app> > Settings) runs scripts/settings.py, a stub that only runs the shared
engine vendored at scripts/lib/woow_app_settings.py, against config/settings.json. This test:

  pins     the engine to the pinned 2.0.8 SHA-256 and the stub to the canonical one (Woow_cockpit app-settings/)
  checks   config/settings.json with the engine's own validation
  runs     the real commands in a throwaway HOME with fake systemctl, systemd-run and podman on PATH:
             get     a fresh HOME holding only the example env file(s): ok, schema 2, every field, no problem
             apply   values are stored (env files stay 0600) and handed to `systemd-run --user ... -I <engine> run`;
                     a secret reaches podman on stdin only and is never in argv, logs or state files
             run     in a copy of the package whose installer/action scripts are recorders, the background run
                     executes the declared installer and try-restarts the declared units that are running

Run: python3 tests/test-app-settings.py  (stdlib only; also collected by python3 -m unittest / pytest)
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True  # importing the engine must not leave scripts/lib/__pycache__ in the checkout
REPO = Path(__file__).resolve().parent.parent
ENGINE = REPO / 'scripts/lib/woow_app_settings.py'
STUB = REPO / 'scripts/settings.py'
MANIFEST = REPO / 'config/settings.json'
# Woow_cockpit app-settings/VERSIONS: "2.0.8  <sha256>". Upgrading the engine = copy both files again and update
# these two lines together.
ENGINE_VERSION = '2.0.8'
ENGINE_SHA256 = 'eedf65b0c7780d705c83f6e82c69f56951fe3caf6cc9ff4de63cdc309004e59f'
STUB_SHA256 = '5c7bd0a37490c10aa7caccb4b031130f44470ad69c2fc964aa977aef7e020ee7'

# ---- this package -------------------------------------------------------------------------------------------------
APP = 'headscale'
# home-relative env file -> the repo file a fresh install starts from
ENV_FILES = {'.config/headscale/headscale.env': 'config/headscale.env.example'}
# one apply per entry: (field values to set, {home-relative env file: {KEY: expected text}}, confirm keys)
INSTALL_CASE = ({'log_level': 'debug', 'magic_dns': False, 'dns_nameservers': 'quad9'},
                {'.config/headscale/headscale.env': {'HEADSCALE_LOG_LEVEL': 'debug', 'HEADSCALE_MAGIC_DNS': 'false',
                                                     'HEADSCALE_DNS_NAMESERVERS': 'quad9'}},
                ['magic_dns'])
# the only runtime field is the ngrok token (a podman secret): no env file changes, three units to try-restart
RUNTIME_CASE = ({'ngrok_authtoken': 'fake-runtime-value-for-tests'}, {}, [])
SECRET_CASE = ('ngrok_authtoken', 'headscale-ngrok-authtoken')
# The package-relative installer argv the background run executes for INSTALL_CASE (after the engine's own handling).
INSTALL_ARGV = ['scripts/install.sh']
# Units the fake systemctl reports as loaded and running (try-restart only touches those).
# ngrok is off by default: its unit is not installed, so only these two are running
RUNNING_UNITS = ['headscale.service', 'headplane.service']
# -------------------------------------------------------------------------------------------------------------------

FAKE_SECRET = 'fake-value-for-tests-7f3a'  # never a real credential; must never show up in argv, logs or state

SHIM = r'''#!{python} -I
"""Fake {tool} for tests/test-app-settings.py: records argv (never stdin), answers from $SHIM_STATE."""
import json, os, sys
tool, argv = {tool!r}, sys.argv[1:]
data = sys.stdin.read() if (tool == 'podman' and argv[:2] == ['secret', 'create']) else ''
with open(os.environ['SHIM_LOG'], 'a', encoding='utf-8') as log:
    log.write(json.dumps({{'tool': tool, 'argv': argv, 'stdin_len': len(data)}}) + '\n')
with open(os.environ['SHIM_STATE'], encoding='utf-8') as handle:
    state = json.load(handle)
if tool == 'systemctl':
    unit = argv[-1] if argv else ''
    if 'is-active' in argv:
        sys.exit(0 if unit in state['active'] else 3)
    if 'show' in argv:
        if '--property=LoadState' in argv and '--property=ActiveState' in argv:
            if state.get('show_exit'):
                sys.exit(state['show_exit'])
            unit = argv[argv.index('show') + 1]
            active = unit in state['active']
            print('LoadState=' + ('loaded' if active else 'not-found'))
            print('ActiveState=' + ('active' if active else 'inactive'))
            sys.exit(0)
        if '--property=LoadState' in argv:
            print('loaded' if unit in state['loaded'] else 'not-found')
        elif '--property=ActiveState' in argv:
            print('active' if unit in state['active'] else 'inactive')
        sys.exit(0)
    sys.exit(0)
if tool == 'podman' and argv[:2] == ['secret', 'inspect']:
    labels = state['secrets'].get(argv[-1])
    if labels is None:
        print('Error: no secret with name or id: no such secret', file=sys.stderr)
        sys.exit(125)
    print(json.dumps([{{'Spec': {{'Name': argv[-1], 'Labels': labels}}}}]))
    sys.exit(0)
if tool == 'podman' and argv[:2] == ['secret', 'create']:
    labels, rest, i = {{}}, argv[2:], 0
    while i < len(rest):
        if rest[i] == '--label':
            key, _, value = rest[i + 1].partition('=')
            labels[key] = value
            i += 2
        elif rest[i].startswith('--'):
            i += 1
        else:
            break
    # podman 4.9.3 (Ubuntu 24.04): --replace of a missing secret and a plain create of an existing one both fail
    if ('--replace' in argv) != (rest[i] in state['secrets']):
        print('Error: deleting secret : : no secret data with ID' if '--replace' in argv
              else f'Error: {{rest[i]}}: secret name in use', file=sys.stderr)
        sys.exit(125)
    state['secrets'][rest[i]] = labels
    with open(os.environ['SHIM_STATE'], 'w', encoding='utf-8') as handle:
        json.dump(state, handle)
    sys.exit(0 if data else 1)
sys.exit(0)
'''

RECORDER_SH = '''#!/bin/bash
# Recorder standing in for a package script in tests/test-app-settings.py.
{
  printf 'SCRIPT=%s\\n' "$0"
  printf 'CHANGES=%s\\n' "${WOOW_SETTINGS_CHANGES-}"
  if (($#)); then printf 'ARG=%s\\n' "$@"; fi
  printf 'END\\n'
} >>"$RECORD_FILE"
exit "${RECORDER_EXIT:-0}"
'''

RECORDER_PY = '''import os, sys
with open(os.environ['RECORD_FILE'], 'a', encoding='utf-8') as out:
    out.write('SCRIPT=%s\\nCHANGES=%s\\n' % (sys.argv[0], os.environ.get('WOOW_SETTINGS_CHANGES', '')))
    out.write(''.join('ARG=%s\\n' % arg for arg in sys.argv[1:]) + 'END\\n')
sys.exit(int(os.environ.get('RECORDER_EXIT', '0')))
'''


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_engine():
    spec = importlib.util.spec_from_file_location('woow_app_settings_under_test', ENGINE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def records(path):
    """[{'script', 'changes', 'args'}] written by the recorders."""
    out, current = [], None
    if not Path(path).exists():
        return out
    for line in Path(path).read_text(encoding='utf-8').splitlines():
        key, _, value = line.partition('=')
        if key == 'SCRIPT':
            current = {'script': value, 'changes': '', 'args': []}
        elif key == 'CHANGES':
            current['changes'] = value
        elif key == 'ARG':
            current['args'].append(value)
        elif line == 'END':
            out.append(current)
    return out


class Sandbox:
    """A throwaway HOME with the example env files, fake tools on PATH and an optional copy of the package."""

    def __init__(self, test, *, installed=True, fake_package=False):
        self.root = Path(tempfile.mkdtemp(prefix='app-settings-test.'))
        test.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.home = self.root / 'home'
        self.bin = self.root / 'bin'
        self.log = self.root / 'shim.log'
        self.state = self.root / 'shim-state.json'
        self.record = self.root / 'record.txt'
        self.bin.mkdir(parents=True)
        for tool in ('systemctl', 'systemd-run', 'podman'):
            path = self.bin / tool
            path.write_text(SHIM.format(python=sys.executable, tool=tool), encoding='utf-8')
            path.chmod(0o755)
        self.write_state(active=list(RUNNING_UNITS), loaded=list(RUNNING_UNITS), secrets={})
        for rel, example in ENV_FILES.items():
            target = self.home / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(REPO / example, target)
            target.chmod(0o600)
        manifest = json.loads(MANIFEST.read_text(encoding='utf-8'))
        if installed:
            quadlet = self.home / '.local/state/woow-quadlet' / manifest.get('quadlet_app', manifest['app'])
            quadlet.mkdir(parents=True)
            (quadlet / 'manifest').write_text('installed by the test\n', encoding='utf-8')
        self.package = REPO
        if fake_package:
            self.package = self.root / 'package'
            self.copy_package(manifest)

    def write_state(self, **state):
        self.state.write_text(json.dumps(state), encoding='utf-8')

    def copy_package(self, manifest):
        """The engine, stub, manifest and documents of the package; every script the manifest runs is a recorder."""
        for rel in ('scripts/settings.py', 'scripts/lib/woow_app_settings.py', 'config/settings.json'):
            (self.package / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(REPO / rel, self.package / rel)
        for rel in list(manifest.get('docs', {}).values()) + [v for s in manifest.get('version', [])
                                                                for k, v in s.items() if k != 'git']:
            if not rel.startswith('https://') and (REPO / rel).is_file():
                (self.package / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(REPO / rel, self.package / rel)
        scripts = [manifest['install']['argv'][0]] if 'install' in manifest else []
        scripts += [action['argv'][0] for action in manifest.get('actions', [])]
        for rel in scripts:
            path = self.package / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(RECORDER_PY if rel.endswith('.py') else RECORDER_SH, encoding='utf-8')
            path.chmod(0o755)

    def env(self, **extra):
        env = {'HOME': str(self.home), 'PATH': f'{self.bin}:/usr/bin:/bin', 'LANG': 'C.UTF-8',
               'SHIM_LOG': str(self.log), 'SHIM_STATE': str(self.state), 'RECORD_FILE': str(self.record),
               'XDG_RUNTIME_DIR': str(self.root / 'run')}
        env.update(extra)
        return env

    def settings(self, *args, stdin=None, **extra):
        """(exit code, the last stdout line as JSON, the whole stdout) of scripts/settings.py."""
        result = subprocess.run([sys.executable, '-I', str(self.package / 'scripts/settings.py'), *args],
                                input=(stdin if stdin is not None else '').encode('utf-8'), capture_output=True,
                                env=self.env(**extra), cwd=str(self.root), timeout=120)
        out = result.stdout.decode('utf-8')
        lines = out.strip().splitlines()
        return result.returncode, (json.loads(lines[-1]) if lines else None), out + result.stderr.decode('utf-8')

    def run_background(self, **extra):
        """What the transient unit runs: <python> -I <engine> run."""
        result = subprocess.run([sys.executable, '-I', str(self.package / 'scripts/lib/woow_app_settings.py'),
                                 'run'], stdin=subprocess.DEVNULL, capture_output=True, env=self.env(**extra),
                                cwd=str(self.root), timeout=300)
        lines = result.stdout.decode('utf-8').strip().splitlines()
        return result.returncode, (json.loads(lines[-1]) if lines else None)

    def calls(self, tool=None):
        if not self.log.exists():
            return []
        entries = [json.loads(line) for line in self.log.read_text(encoding='utf-8').splitlines()]
        return [entry for entry in entries if tool is None or entry['tool'] == tool]

    def env_text(self, rel):
        return (self.home / rel).read_text(encoding='utf-8')

    def everything_written(self):
        """Every byte the commands left behind: shim log, recorder output, state dir, env files."""
        chunks = [self.log, self.record]
        chunks += [p for p in (self.home / '.local/state').rglob('*') if p.is_file()]
        chunks += [self.home / rel for rel in ENV_FILES]
        return '\n'.join(p.read_text(encoding='utf-8', errors='replace') for p in chunks if p.is_file())


def apply_request(values, confirm=()):
    return json.dumps({'set': values, 'confirm': list(confirm)})


def env_value(text, key):
    value = None
    for line in text.splitlines():
        if line.startswith(key + '='):
            value = line[len(key) + 1:]
    return value


class EngineFiles(unittest.TestCase):
    def test_engine_is_the_released_version(self):
        self.assertEqual(sha256(ENGINE), ENGINE_SHA256, 'scripts/lib/woow_app_settings.py is not the released '
                         f'engine {ENGINE_VERSION}: copy it again from Woow_cockpit app-settings/, do not edit it')
        self.assertIn(f"ENGINE_VERSION = '{ENGINE_VERSION}'", ENGINE.read_text(encoding='utf-8'))

    def test_stub_is_unchanged(self):
        self.assertEqual(sha256(STUB), STUB_SHA256, 'scripts/settings.py must be Woow_cockpit settings-stub.py as is')
        self.assertTrue(os.access(STUB, os.X_OK), 'scripts/settings.py must be executable')

    def test_manifest_passes_the_engine_validation(self):
        engine = load_engine()
        data = engine.strict_json(MANIFEST.read_text(encoding='utf-8'))
        manifest = engine.validate_manifest(data)  # raises Refusal('manifest-invalid', ...) on any problem
        self.assertEqual(manifest['app'], APP)
        for name in ('guide', 'changelog'):
            self.assertIn(name, manifest['docs'], f'docs.{name} is missing')
            self.assertTrue((REPO / manifest['docs'][name]).is_file(), manifest['docs'][name])
        self.assertTrue(manifest['docs'].get('homepage', '').startswith('https://github.com/WOOWTECH/'))
        for field in manifest['fields']:
            self.assertTrue(field['description'], f'{field["key"]} has no description')
        for rel in ([manifest['install']['argv'][0]] if manifest['install'] else []) + \
                [action['argv'][0] for action in manifest['actions']]:
            self.assertTrue((REPO / rel).is_file(), f'{rel} (run by the manifest) is missing')


class Commands(unittest.TestCase):
    def test_get_in_a_fresh_home(self):
        box = Sandbox(self, installed=False)
        code, answer, out = box.settings('get')
        self.assertEqual(code, 0, out)
        self.assertTrue(answer['ok'], answer)
        self.assertEqual((answer['schema'], answer['engine'], answer['app']), (2, ENGINE_VERSION, APP))
        self.assertEqual(answer.get('problems', {}), {}, 'the example env file has values the manifest refuses')
        manifest = json.loads(MANIFEST.read_text(encoding='utf-8'))
        self.assertEqual([f['key'] for f in answer['fields']], [f['key'] for f in manifest['fields']])
        self.assertEqual(set(answer['values']), {f['key'] for f in manifest['fields']})
        for field in manifest['fields']:
            if field['type'] == 'password':
                self.assertEqual(answer['values'][field['key']], {'set': False}, field['key'])
        self.assertTrue(answer['package_version'], 'no package version found')
        self.assertEqual(set(answer['docs']), {'guide', 'changelog', 'homepage'})
        self.assertEqual(answer['apply']['state'], 'idle')
        for name in ('guide', 'changelog'):
            code, doc, out = box.settings('doc', name)
            self.assertEqual(code, 0, out)
            self.assertTrue(doc['ok'] and doc['markdown'].strip(), name)
        # get never touches systemd-run, never creates or reads a secret value
        self.assertEqual(box.calls('systemd-run'), [])
        self.assertFalse([c for c in box.calls('podman') if c['argv'][:2] == ['secret', 'create']])

    def test_get_without_an_install(self):
        box = Sandbox(self, installed=False)
        for rel in ENV_FILES:
            (box.home / rel).unlink()
        code, answer, out = box.settings('get')
        self.assertEqual((code, answer['ok'], answer['code']), (1, False, 'not-installed'), out)

    def _apply(self, box, case):
        values, expected, confirm = case
        code, answer, out = box.settings('apply', stdin=apply_request(values, confirm))
        self.assertEqual(code, 0, out)
        self.assertTrue(answer['ok'] and answer['started'], answer)
        self.assertEqual(sorted(answer['changes']), sorted(values))
        for rel, keys in expected.items():
            text = box.env_text(rel)
            for key, value in keys.items():
                self.assertEqual(env_value(text, key), value, f'{rel}: {key}')
            self.assertEqual(stat.S_IMODE((box.home / rel).stat().st_mode), 0o600, rel)
        runs = box.calls('systemd-run')
        self.assertEqual(len(runs), 1, runs)
        manifest = json.loads((box.package / 'config/settings.json').read_text(encoding='utf-8'))
        argv = runs[0]['argv']
        self.assertEqual(argv[:5], ['--user', '--quiet', '--collect', f'--unit={APP}-settings-apply.service',
                                    f'--property=RuntimeMaxSec={manifest.get("apply_timeout", 1800)}'])
        self.assertTrue(argv[5].startswith(f'--description=Apply {APP} settings ('), argv)
        self.assertEqual(argv[6:], ['--', sys.executable, '-I',
                                    str((box.package / 'scripts/lib/woow_app_settings.py').resolve()), 'run'])
        return answer

    @unittest.skipIf(INSTALL_CASE is None, 'no install field')
    def test_apply_an_install_field(self):
        box = Sandbox(self)
        answer = self._apply(box, INSTALL_CASE)
        self.assertTrue(answer['install'])

    @unittest.skipIf(RUNTIME_CASE is None, 'no runtime field')
    def test_apply_a_runtime_field(self):
        box = Sandbox(self)
        answer = self._apply(box, RUNTIME_CASE)
        self.assertFalse(answer['install'])
        self.assertTrue(answer['restart'])

    @unittest.skipIf(SECRET_CASE is None, 'no podman secret field')
    def test_a_secret_goes_to_podman_on_stdin_only(self):
        key, name = SECRET_CASE
        box = Sandbox(self)
        code, answer, out = box.settings('apply', stdin=apply_request({key: FAKE_SECRET}, self._confirm(key)))
        self.assertEqual(code, 0, out)
        creates = [c for c in box.calls('podman') if c['argv'][:2] == ['secret', 'create']]
        self.assertEqual(len(creates), 1, creates)
        self.assertEqual(creates[0]['argv'][-2:], [name, '-'])
        # a fresh install has no ngrok secret: podman 4.9 refuses --replace for it (stg 2026-12-24, H-3)
        self.assertNotIn('--replace', creates[0]['argv'])
        self.assertIn(f'io.woowtech.app={APP}', creates[0]['argv'])
        self.assertEqual(creates[0]['stdin_len'], len(FAKE_SECRET))
        self.assertNotIn(FAKE_SECRET, out)
        self.assertNotIn(FAKE_SECRET, box.everything_written())
        code, answer, out = box.settings('get')
        self.assertEqual(answer['values'][key], {'set': True}, out)
        # clearing never deletes the secret: it becomes a new placeholder, which get reports as not set
        if self._field(key).get('clearable'):
            code, answer, out = box.settings('apply', stdin=json.dumps({'clear': [key], 'confirm': self._confirm(key)}))
            self.assertEqual(code, 0, out)
            code, answer, out = box.settings('get')
            self.assertEqual(answer['values'][key], {'set': False}, out)
            creates = [c for c in box.calls('podman') if c['argv'][:2] == ['secret', 'create']]
            self.assertIn('--replace', creates[-1]['argv'])  # the secret exists now: replaced in place

    @unittest.skipIf(INSTALL_CASE is None, 'no install field')
    def test_the_background_run_executes_the_installer(self):
        box = Sandbox(self, fake_package=True)
        self._apply(box, INSTALL_CASE)
        code, answer = box.run_background()
        self.assertEqual((code, answer['state']), (0, 'succeeded'), answer)
        runs = records(box.record)
        self.assertEqual(len(runs), 1, runs)
        self.assertEqual(Path(runs[0]['script']).resolve(), (box.package / INSTALL_ARGV[0]).resolve())
        self.assertEqual(runs[0]['args'], INSTALL_ARGV[1:])
        self.assertEqual(sorted(runs[0]['changes'].split(',')), sorted(INSTALL_CASE[0]))
        code, answer, out = box.settings('get')
        self.assertEqual(answer['apply']['state'], 'succeeded', out)

    @unittest.skipIf(RUNTIME_CASE is None, 'no runtime field')
    def test_the_background_run_restarts_only_running_declared_units(self):
        box = Sandbox(self, fake_package=True)
        answer = self._apply(box, RUNTIME_CASE)
        code, result = box.run_background()
        self.assertEqual((code, result['state']), (0, 'succeeded'), result)
        restarts = [c['argv'] for c in box.calls('systemctl') if 'try-restart' in c['argv']]
        expected = [u for u in answer['restart'] if u in RUNNING_UNITS]
        self.assertEqual(restarts, [['--user', 'try-restart', *expected]] if expected else [])
        self.assertFalse([c for c in box.calls('systemctl') if {'start', 'restart'} & set(c['argv'])],
                         'the engine must never start or restart, only try-restart')

    def _field(self, key):
        return next(f for f in json.loads(MANIFEST.read_text(encoding='utf-8'))['fields'] if f['key'] == key)

    def _confirm(self, key):
        return [key] if 'confirm_change' in self._field(key) else []


FAKE_PODMAN_SECRET = '''#!/bin/bash
# podman secret exists/inspect for app_secret_is_set: FAKE_LABEL unset = no secret, "true" = placeholder
case "$1 $2" in
  "secret exists") if [[ -n ${FAKE_LABEL+x} ]]; then exit 0; fi; exit 1 ;;
  "secret inspect") printf '%s\\n' "${FAKE_LABEL-}" ;;
esac
'''


# The ngrok domain follows the PaaS service settings (format "domain", cloud_app_template.parse_domain): at least two DNS
# labels of 1-63 letters, digits or '-' (not starting or ending with '-'), at most 253 characters, the last label not
# all digits; no scheme, port, path or blanks. PaaS also takes a trailing "." (and drops it); the page does not, because
# the installer compares HEADSCALE_SERVER_URL with https://<domain> as typed.
NGROK_DOMAIN_OK = ('hs.example.ngrok.app', 'xxx.ngrok-free.app', 'VPN.Example.NET', 'a.b', 'a1.b-2.c3', '1.2.3.a',
                   ('a' * 63 + '.') * 3 + 'a' * 61)
NGROK_DOMAIN_BAD = ('localhost', 'vpn', '1.2.3.4', 'a.b.1', 'a..b', '.a.b', 'a.b.', '-a.b', 'a-.b', 'a.-b', 'a_b.c',
                    'a' * 64 + '.b', ('a' * 63 + '.') * 3 + 'a' * 62, 'https://x.ngrok.app', 'x.ngrok.app:443',
                    'x.ngrok.app/', 'user@x.ngrok.app', '*.ngrok.app', 'x .ngrok.app', 'ｘ.ngrok.app')

# The MagicDNS domain follows the rule shared with the HA add-on (cont-init, magic-dns-domain.sh) and the PaaS service
# settings (checked when saved): at least two DNS labels of 1-63 letters, digits or '-' (not starting or ending with
# '-'), at most 253 characters, the last label not all digits, no trailing dot; blanks around it are dropped, empty is
# refused. The old page pattern also took labels longer than 63 characters and an all-digit last label ("10.0.0.1").
MAGIC_DNS_DOMAIN_OK = ('ts.local', 'tailnet.internal', 'Corp.Example.COM', 'a.b', '1password.example', 'ts.10.example',
                       'xn--fiqs8s.example', 'a' * 63 + '.example', ('a' * 63 + '.') * 3 + 'a' * 61)
MAGIC_DNS_DOMAIN_BAD = ('local', 'ts', 'ts.local.', '.ts.local', 'x..y', '-x.y', 'x-.y', 'x_y.z', '10.0.0.1', 'ts.123',
                        'https://ts.local', 'ts.local:443', '*.ts.local', 'ts local.x', 'bücher.example',
                        'a' * 64 + '.example', ('a' * 63 + '.') * 3 + 'a' * 62)


class HeadscaleRules(unittest.TestCase):
    """What scripts/install.sh and scripts/render-args.sh would refuse is refused before anything is stored."""

    def manifest(self):
        return {f['key']: f for f in json.loads(MANIFEST.read_text(encoding='utf-8'))['fields']}

    def installer_checks(self):
        """{ENV KEY: regex} of every `ql_assert_match KEY "$value" 'regex'` in scripts/render-args.sh."""
        import re
        text = (REPO / 'scripts/render-args.sh').read_text(encoding='utf-8')
        return dict(re.findall(r"""ql_assert_match (\w+) "[^"]*" '([^']*)'""", text))

    def test_manifest_accepts_exactly_what_the_installer_accepts(self):
        import re
        checks, fields = self.installer_checks(), self.manifest()
        seen = set()
        for key, field in fields.items():
            env = field.get('env')
            if env not in checks:
                continue
            seen.add(env)
            installer = re.compile(checks[env])
            if field['type'] == 'select':
                values = [o['value'] for o in field['options']]
                self.assertTrue(all(installer.fullmatch(v) for v in values), key)
                if '[' not in checks[env]:  # a plain alternation: the same choices on both sides
                    self.assertEqual(sorted(values), sorted(checks[env].split('|')), key)
            elif field['type'] == 'boolean':
                self.assertTrue(installer.fullmatch('true') and installer.fullmatch('false'), key)
            elif env == 'HEADSCALE_BASE_DOMAIN':  # the page is stricter (the shared rule); the installer lowercases
                page = re.compile(field['pattern'])  # before its check and warns on the rest
                for sample in MAGIC_DNS_DOMAIN_OK + MAGIC_DNS_DOMAIN_BAD:
                    if page.fullmatch(sample):
                        self.assertTrue(installer.fullmatch(sample.lower()), sample)
            elif env == 'HEADSCALE_NGROK_DOMAIN':  # the page is stricter (the PaaS rule); the installer warns on the rest
                page = re.compile(field['pattern'])
                for sample in NGROK_DOMAIN_OK + NGROK_DOMAIN_BAD:
                    if page.fullmatch(sample):
                        self.assertTrue(installer.fullmatch(sample), sample)
            else:
                self.assertEqual(field['pattern'], checks[env], key)
            if 'default' in field and field['default'] != '':
                default = field['default']
                default = ('true' if default else 'false') if isinstance(default, bool) else default
                self.assertTrue(installer.fullmatch(str(default).lower()), f'{key} default')
        self.assertGreaterEqual(seen, {'HEADSCALE_SERVER_URL', 'HEADSCALE_BASE_DOMAIN', 'HEADSCALE_IPV4_PREFIX',
                                       'HEADSCALE_IPV6_PREFIX', 'HEADSCALE_LOG_LEVEL', 'HEADSCALE_MAGIC_DNS',
                                       'HEADSCALE_DNS_NAMESERVERS', 'HEADSCALE_NODE_EXPIRY',
                                       'HEADSCALE_NGROK_ENABLED', 'HEADSCALE_NGROK_MODE'})

    def test_example_defaults_are_the_manifest_defaults(self):
        example = (REPO / 'config/headscale.env.example').read_text(encoding='utf-8')
        for key, field in self.manifest().items():
            if 'env' not in field:
                continue
            default = field['default']
            text = ('true' if default else 'false') if isinstance(default, bool) else str(default)
            self.assertEqual(env_value(example, field['env']), text, key)

    def test_the_ngrok_domain_follows_the_paas_rule(self):
        engine = load_engine()
        field = next(f for f in engine.validate_manifest(json.loads(MANIFEST.read_text(encoding='utf-8')))['fields']
                     if f['key'] == 'ngrok_domain')
        self.assertEqual(field['default'], '')
        for value in NGROK_DOMAIN_OK + ('', ' ', ' hs.example.ngrok.app '):
            with self.subTest(value=value):
                self.assertEqual(engine.normalize(field, value, reserved=frozenset(), outside=frozenset()),
                                 value.strip())
        for value in NGROK_DOMAIN_BAD:
            with self.subTest(value=value):
                with self.assertRaises(engine.Refusal):
                    engine.normalize(field, value, reserved=frozenset(), outside=frozenset())
        # scripts/render-args.sh applies the same rule to what is already stored (_ra_domain_ok) ...
        probe = 'REPO=$1; shift; . "$REPO/scripts/render-args.sh"\nfor v in "$@"; do if _ra_domain_ok "$v"; ' \
                'then echo "ok $v"; else echo "bad $v"; fi; done\n'
        samples = [v for v in NGROK_DOMAIN_OK + NGROK_DOMAIN_BAD if ' ' not in v]
        out = subprocess.run(['bash', '-c', probe, 'probe', str(REPO), *samples], capture_output=True, text=True,
                             timeout=30, check=True).stdout.splitlines()
        self.assertEqual(out, [('ok ' if v in NGROK_DOMAIN_OK else 'bad ') + v for v in samples])

    def test_the_magic_dns_domain_follows_the_shared_rule(self):
        engine = load_engine()
        field = next(f for f in engine.validate_manifest(json.loads(MANIFEST.read_text(encoding='utf-8')))['fields']
                     if f['key'] == 'magic_dns_base_domain')
        self.assertEqual(field['default'], 'ts.local')
        self.assertTrue(field['required'])
        for value in MAGIC_DNS_DOMAIN_OK + (' ts.local ',):
            with self.subTest(value=value):
                self.assertEqual(engine.normalize(field, value, reserved=frozenset(), outside=frozenset()),
                                 value.strip())
        for value in MAGIC_DNS_DOMAIN_BAD + ('', '  '):
            with self.subTest(value=value):
                with self.assertRaises(engine.Refusal):
                    engine.normalize(field, value, reserved=frozenset(), outside=frozenset())
        # scripts/render-args.sh applies the same rule to what is already stored (_ra_domain_ok, on the lowercased value)
        probe = 'REPO=$1; shift; . "$REPO/scripts/render-args.sh"\nfor v in "$@"; do if _ra_domain_ok "$v"; ' \
                'then echo "ok $v"; else echo "bad $v"; fi; done\n'
        samples = [v.lower() for v in MAGIC_DNS_DOMAIN_OK + MAGIC_DNS_DOMAIN_BAD if ' ' not in v and v.isascii()]
        out = subprocess.run(['bash', '-c', probe, 'probe', str(REPO), *samples], capture_output=True, text=True,
                             timeout=30, check=True).stdout.splitlines()
        ok = {v.lower() for v in MAGIC_DNS_DOMAIN_OK}
        self.assertEqual(out, [('ok ' if v in ok else 'bad ') + v for v in samples])

    def test_a_stored_magic_dns_domain_the_page_now_refuses_still_installs(self):
        # ... but only warns: a value stored before the page checked the shared rule never fails an install or upgrade.
        box = Sandbox(self)
        work = box.root / 'legacy-base'
        work.mkdir()
        example = (REPO / 'config/headscale.env.example').read_text(encoding='utf-8')
        probe = ('set -euo pipefail\nREPO=$1\n. "$REPO/scripts/lib/quadlet-lib.sh"\n. "$REPO/scripts/render-args.sh"\n'
                 'ql_env_load "$2"\nrender_args "$2"\nprintf "%s\\n" "${RENDER_ARGS[@]}"\n')
        (work / 'probe.sh').write_text(probe, encoding='utf-8')
        for domain, warned in (('ts.example.net', False), ('Ts.Local', False), ('10.0.0.1', True),
                               ('a' * 64 + '.example', True)):
            with self.subTest(domain=domain):
                text = '\n'.join(f'HEADSCALE_BASE_DOMAIN={domain}' if line.startswith('HEADSCALE_BASE_DOMAIN=')
                                 else line for line in example.splitlines()) + '\n'
                (work / 'env').write_text(text, encoding='utf-8')
                result = subprocess.run(['bash', str(work / 'probe.sh'), str(REPO), str(work / 'env')],
                                        capture_output=True, text=True, timeout=30, env=box.env())
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual('breaks the MagicDNS domain rule' in result.stderr, warned, result.stderr)
        # What the installer refused before (one label, '_', a trailing dot) it still refuses.
        for domain in ('local', 'x_y.z', 'ts.local.'):
            with self.subTest(domain=domain):
                text = '\n'.join(f'HEADSCALE_BASE_DOMAIN={domain}' if line.startswith('HEADSCALE_BASE_DOMAIN=')
                                 else line for line in example.splitlines()) + '\n'
                (work / 'env').write_text(text, encoding='utf-8')
                result = subprocess.run(['bash', str(work / 'probe.sh'), str(REPO), str(work / 'env')],
                                        capture_output=True, text=True, timeout=30, env=box.env())
                self.assertNotEqual(result.returncode, 0, domain)
                self.assertIn('HEADSCALE_BASE_DOMAIN', result.stderr)

    def test_a_stored_ngrok_domain_the_page_now_refuses_still_installs(self):
        # ... but only warns: a value stored before the page checked the PaaS rule never fails an install or upgrade.
        box = Sandbox(self)
        work = box.root / 'legacy'
        work.mkdir()
        example = (REPO / 'config/headscale.env.example').read_text(encoding='utf-8')
        probe = ('set -euo pipefail\nREPO=$1\n. "$REPO/scripts/lib/quadlet-lib.sh"\n. "$REPO/scripts/render-args.sh"\n'
                 'ql_env_load "$2"\nrender_args "$2"\nprintf "%s\\n" "${RENDER_ARGS[@]}"\n')
        (work / 'probe.sh').write_text(probe, encoding='utf-8')
        for domain, warned in (('vpn.example.net', False), ('vpn', True), ('a.-b', True), ('1.2.3.4', True)):
            with self.subTest(domain=domain):
                text = example
                for key, value in (('HEADSCALE_SERVER_URL', f'https://{domain}'), ('HEADSCALE_NGROK_ENABLED', 'true'),
                                   ('HEADSCALE_NGROK_DOMAIN', domain)):
                    text = '\n'.join(f'{key}={value}' if line.startswith(key + '=') else line
                                     for line in text.splitlines()) + '\n'
                (work / 'env').write_text(text, encoding='utf-8')
                result = subprocess.run(['bash', str(work / 'probe.sh'), str(REPO), str(work / 'env')],
                                        capture_output=True, text=True, timeout=30, env=box.env())
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f'HEADSCALE_NGROK_EXEC=http headscale-entrance:8081 --url https://{domain} --log stdout '
                              '--inspect=false', result.stdout.splitlines())
                self.assertEqual('is not a full domain name' in result.stderr, warned, result.stderr)

    def test_bad_values_are_refused_before_anything_is_stored(self):
        box = Sandbox(self)
        before = box.env_text('.config/headscale/headscale.env')
        cases = [('server_url', 'https://hs.example.com/path', 'pattern'),
                 ('server_url', 'ftp://hs.example.com', 'pattern'),
                 ('server_url', 'https://user@hs.example.com', 'pattern'),
                 ('magic_dns_base_domain', 'local', 'pattern'),
                 ('ipv4_prefix', '100.64.0.0', 'pattern'),
                 ('ngrok_domain', 'https://x.ngrok.app', 'pattern'),
                 ('node_expiry', '30d', 'not-an-option'),
                 ('log_level', 'verbose', 'not-an-option'),
                 ('log_level', 'trace', 'not-an-option')]
        for key, value, code in cases:
            confirm = [key] if 'confirm_change' in self.manifest()[key] else []
            rc, answer, out = box.settings('apply', stdin=apply_request({key: value}, confirm))
            self.assertEqual((rc, answer['code'], answer.get('field')), (1, code, key), out)
        self.assertEqual(box.env_text('.config/headscale/headscale.env'), before)
        self.assertEqual(box.calls('systemd-run'), [])

    def test_trace_is_not_offered_and_a_stored_trace_is_shown_as_a_problem(self):
        # At trace headscale writes the pre-auth key a device logs in with into its log: the page offers what PaaS
        # does, and a trace stored by an older package reads as a problem until scripts/install.sh saves debug.
        self.assertEqual([o['value'] for o in self.manifest()['log_level']['options']],
                         ['debug', 'info', 'warn', 'error'])
        box = Sandbox(self)
        rel = '.config/headscale/headscale.env'
        stored = ''.join(('HEADSCALE_LOG_LEVEL=trace' if line.startswith('HEADSCALE_LOG_LEVEL=') else line) + '\n'
                         for line in box.env_text(rel).splitlines())
        (box.home / rel).write_text(stored, encoding='utf-8')
        rc, answer, out = box.settings('get')
        self.assertEqual(rc, 0, out)
        self.assertEqual(answer['values']['log_level'], 'trace')
        self.assertEqual(answer.get('problems', {}).get('log_level'), 'not-an-option', out)
        self.assertEqual(box.env_text(rel), stored, 'get rewrote the env file')

    def test_prefixes_are_editable_only_before_install(self):
        prefixes = {'ipv4_prefix': '100.100.0.0/16', 'ipv6_prefix': 'fd7a:115c:a1e0:1234::/64'}
        for installed in (False, True):
            box = Sandbox(self, installed=installed)
            rc, answer, out = box.settings('get')
            self.assertEqual(rc, 0, out)
            fields = {f['key']: f for f in answer['fields']}
            for key in prefixes:
                self.assertEqual(fields[key]['readonly'], installed, key)
                self.assertEqual(fields[key]['apply'], 'first', key)
        rel = '.config/headscale/headscale.env'
        before = box.env_text(rel)
        for key, value in prefixes.items():
            for confirm in ([], [key]):
                rc, answer, out = box.settings('apply', stdin=apply_request(
                    {'log_level': 'debug', key: value}, confirm))
                self.assertEqual((rc, answer['code'], answer.get('field')), (1, 'first-only', key), out)
                self.assertEqual(box.env_text(rel), before)
                self.assertEqual(box.calls('systemd-run'), [])

    def test_damaged_install_does_not_reopen_prefixes(self):
        prefixes = {'ipv4_prefix': '100.100.0.0/16', 'ipv6_prefix': 'fd7a:115c:a1e0:1234::/64'}
        rel = '.config/headscale/headscale.env'
        for case in ('empty', 'link', 'directory', 'pointer'):
            with self.subTest(case=case):
                box = Sandbox(self, installed=False)
                marker = box.home / '.local/state/woow-quadlet/headscale/manifest'
                marker.parent.mkdir(parents=True, exist_ok=True)
                if case == 'empty':
                    marker.touch()
                elif case == 'link':
                    marker.symlink_to('missing')
                elif case == 'directory':
                    marker.mkdir()
                else:
                    (box.home / '.config/headscale/package-dir').write_text('/old/package\n', encoding='utf-8')
                before = box.env_text(rel)
                rc, answer, out = box.settings('get')
                self.assertEqual(rc, 0, out)
                fields = {f['key']: f for f in answer['fields']}
                for key, value in prefixes.items():
                    self.assertTrue(fields[key]['readonly'], key)
                    rc, answer, out = box.settings('apply', stdin=apply_request(
                        {'log_level': 'debug', key: value}, [key]))
                    self.assertEqual((rc, answer['code'], answer.get('field')), (1, 'first-only', key), out)
                    self.assertEqual(box.env_text(rel), before)
                    self.assertEqual(box.calls('systemd-run'), [])

    def test_login_address_changes_need_confirmation(self):
        box = Sandbox(self)
        for key, value in (('server_url', 'https://hs.example.com'),
                           ('ngrok_enabled', True), ('ngrok_domain', 'hs.example.ngrok.app'),
                           ('magic_dns_base_domain', 'corp.internal')):
            rc, answer, out = box.settings('apply', stdin=apply_request({key: value}))
            self.assertEqual((rc, answer['code']), (1, 'confirm-required'), out)
        rc, answer, out = box.settings('apply', stdin=apply_request({'server_url': 'https://hs.example.com'},
                                                                     ['server_url']))
        self.assertEqual(rc, 0, out)
        self.assertEqual(env_value(box.env_text('.config/headscale/headscale.env'), 'HEADSCALE_SERVER_URL'),
                         'https://hs.example.com')

    def test_a_cleared_token_is_not_a_token_for_the_installer(self):
        """app_secret_is_set (install.sh's ngrok check, backup.sh, uninstall.sh) ignores the page's placeholder."""
        box = Sandbox(self)
        podman = box.bin / 'podman'
        podman.write_text(FAKE_PODMAN_SECRET, encoding='utf-8')
        probe = box.root / 'probe.sh'
        probe.write_text('set -euo pipefail\nREPO=$1\n. "$REPO/scripts/common.sh"\n'
                         'app_secret_is_set headscale-ngrok-authtoken\n', encoding='utf-8')
        for label, expected in ((None, 1), ('true', 1), ('', 0), ('false', 0)):
            env = box.env()
            env.pop('FAKE_LABEL', None)
            if label is not None:
                env['FAKE_LABEL'] = label
            rc = subprocess.run(['bash', str(probe), str(REPO)], env=env, capture_output=True, timeout=30).returncode
            self.assertEqual(rc, expected, f'label={label!r}')
        install = (REPO / 'scripts/install.sh').read_text(encoding='utf-8')
        self.assertIn('app_secret_is_set "$SECRET_NGROK_TOKEN"', install)
        for script in ('scripts/backup.sh', 'scripts/uninstall.sh'):
            self.assertIn('app_secret_is_set "$s"', (REPO / script).read_text(encoding='utf-8'), script)

    def test_install_registers_the_checkout_for_cockpit(self):
        install = (REPO / 'scripts/install.sh').read_text(encoding='utf-8')
        ensure = install.index('ql_env_ensure "$ENV_EXAMPLE" "$ENV_FILE"')
        write = install.index('>"$HOME/.config/$APP/package-dir.tmp"')
        self.assertLess(ensure, write)
        self.assertIn('umask 077', install[ensure:write])
        self.assertIn('if ! dry; then', install[ensure:write])


if __name__ == '__main__':
    unittest.main(verbosity=2)
