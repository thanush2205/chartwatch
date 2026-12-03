#!/usr/bin/env python3
"""Install/remove a per-user daily scheduler; never contains credentials."""
import argparse
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
LABEL = 'com.musiccharts.daily-validation'


def deploy_macos():
    """Documents is privacy-protected from launchd; install a separate private runtime."""
    runtime = Path.home() / '.local/share/music-chart-validation'
    runtime.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(runtime, 0o700)
    if runtime.resolve() != ROOT:
        for name in ['validate_charts.py', 'source_fetcher.py', 'direct_sources.py',
                     'run_daily.sh', 'requirements.txt', '.env.example', 'sources.json']:
            shutil.copy2(ROOT / name, runtime / name)
        if (ROOT / '.env').exists():
            shutil.copy2(ROOT / '.env', runtime / '.env')
            os.chmod(runtime / '.env', 0o600)
        # Preserve today's once-only marker if the setup run already attempted it.
        if (ROOT / 'reports').exists():
            (runtime / 'reports').mkdir(exist_ok=True)
            for marker in (ROOT / 'reports').glob('.attempted-*'):
                shutil.copy2(marker, runtime / 'reports' / marker.name)
    python = runtime / '.venv/bin/python'
    if not python.exists():
        subprocess.run([os.getenv('MUSIC_INSTALL_PYTHON', sys.executable), '-m', 'venv', str(runtime / '.venv')], check=True)
    subprocess.run([str(python), '-m', 'pip', 'install', '-r', str(runtime / 'requirements.txt')], check=True)
    subprocess.run([str(python), '-m', 'playwright', 'install', 'chromium'], check=True)
    return runtime


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--remove', action='store_true')
    args = parser.parse_args()
    if sys.platform == 'darwin':
        folder = Path.home() / 'Library/LaunchAgents'
        target = folder / (LABEL + '.plist')
        domain = 'gui/' + str(os.getuid())
        subprocess.run(['launchctl', 'bootout', domain + '/' + LABEL], capture_output=True)
        if args.remove:
            target.unlink(missing_ok=True)
            print('Daily validation scheduler removed.')
            return
        runtime = deploy_macos()
        folder.mkdir(parents=True, exist_ok=True)
        logs = runtime / 'reports'
        logs.mkdir(exist_ok=True)
        config = {'Label': LABEL, 'ProgramArguments': ['/bin/bash', str(runtime / 'run_daily.sh'), '--scheduled'],
                  'WorkingDirectory': str(runtime), 'StartInterval': 60,
                  'StandardOutPath': str(logs / 'scheduler.log'),
                  'StandardErrorPath': str(logs / 'scheduler-error.log'),
                  'ProcessType': 'Background', 'RunAtLoad': False}
        target.write_bytes(plistlib.dumps(config))
        subprocess.run(['launchctl', 'bootstrap', domain, str(target)], check=True)
        print('Installed:', target)
        print('Daily validation at/after 10:00 AM Asia/Kolkata; once-only gate checked each minute.')
    else:
        # cron's host timezone is irrelevant: the Python runner gates on India time.
        existing = subprocess.run(['crontab', '-l'], text=True, capture_output=True)
        if existing.returncode and 'no crontab' not in existing.stderr.lower():
            raise RuntimeError('Cannot read existing crontab: ' + existing.stderr)
        marker = '# ' + LABEL
        lines = [s for s in existing.stdout.splitlines() if marker not in s]
        if not args.remove:
            import shlex
            lines.append('* * * * * /bin/bash ' + shlex.quote(str(ROOT / 'run_daily.sh'))
                         + ' --scheduled >> ' + shlex.quote(str(ROOT / 'daily.log')) + ' 2>&1 ' + marker)
        subprocess.run(['crontab', '-'], input='\n'.join(lines) + '\n', text=True, check=True)
        print('Daily validation scheduler ' + ('removed.' if args.remove else 'installed for 10:00 AM India time.'))


if __name__ == '__main__':
    main()
