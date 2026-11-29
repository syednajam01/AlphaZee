"""Scan the same local images used by packaging and release publication."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

TRIVY = 'aquasec/trivy:0.76.2@sha256:8f6bb947dbc528902e11f2f5be52f7b519f6a39d5d148f41166f2040499768fb'


def scanner_command(work):
    user = ['--user', f'{os.getuid()}:{os.getgid()}'] if os.name == 'posix' else []
    return ['docker', 'run', '--rm', '--read-only', '--cap-drop', 'ALL',
            '--security-opt', 'no-new-privileges', *user,
            '--mount', f'type=bind,source={work},target=/scan', '--env', 'TMPDIR=/scan/tmp',
            TRIVY, 'image', '--cache-dir', '/scan/cache', '--timeout', '10m',
            '--no-progress', '--disable-telemetry']


def scan(image, work):
    archive = work / 'image.tar'
    report = work / 'report.json'
    report.unlink(missing_ok=True)
    subprocess.run(['docker', 'image', 'save', '--output', str(archive), image], check=True)
    subprocess.run(scanner_command(work) + ['--skip-db-update', '--input', '/scan/image.tar',
                   '--scanners', 'vuln', '--severity', 'HIGH,CRITICAL', '--format', 'json',
                   '--output', '/scan/report.json'], check=True)
    archive.unlink()
    results = json.loads(report.read_text(encoding='utf-8'))['Results']
    if not any(result.get('Class') == 'os-pkgs' for result in results):
        raise RuntimeError(f'Trivy could not identify the OS packages in {image}')
    matches = {(entry['VulnerabilityID'], entry['PkgName'], entry['Severity'],
                entry['InstalledVersion'], entry.get('FixedVersion') or '')
               for result in results for entry in result.get('Vulnerabilities', [])}
    for advisory, package, severity, installed, fixed in sorted(matches):
        print(f'{image} {severity} {advisory} {package} {installed} '
              f'{"fixed in " + fixed if fixed else "no fix reported"}')
    fixable = sum(bool(match[-1]) for match in matches)
    print(f'{image} has {len(matches)} high or critical package matches, {fixable} with a reported fix')
    return fixable


def main():
    images = sys.argv[1:] or ['alphazee-ci-api', 'alphazee-ci-web']
    with TemporaryDirectory() as temporary:
        work = Path(temporary).resolve()
        (work / 'tmp').mkdir()
        subprocess.run(scanner_command(work) + ['--download-db-only'], check=True)
        fixable = sum(scan(image, work) for image in images)
    if fixable:
        raise SystemExit('Fixable high or critical image advisories found')


if __name__ == '__main__':
    main()
