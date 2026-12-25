#!/usr/bin/env python3
"""Is there a release of valinet's that this app cannot install yet? For the owner of the app, not part of it.

    python installer/check_upstream.py            the answer, in words
    python installer/check_upstream.py --github   also the files a GitHub workflow reads (upstream-watch.yml)

The app looks for releases by itself each time somebody clicks "Get newest version", so a new release that comes with an
nbt_aa_installer.py it knows needs nothing at all. Work is only needed when that file changed: docs/companion/UPDATING.md.
Only reads valinet's public release page.
"""
import hashlib
import io
import json
import os
import sys
import urllib.request
import zipfile

import nbt_easy as easy

TODO = 'Until then the app keeps offering the release above, so nobody gets stuck. What to do: docs/companion/UPDATING.md'


def ask(url):
    """As easy.fetch, but known to GitHub where it runs there: machines without a name are often turned away."""
    token = os.environ.get('GITHUB_TOKEN')
    if not token or not url.startswith('https://api.github.com/'):      # only there, never to a download page
        return easy.fetch(url)
    question = urllib.request.Request(url, headers={'User-Agent': 'nbt-easy-installer', 'Authorization': 'Bearer ' + token})
    with urllib.request.urlopen(question, timeout=30) as answer:
        return answer.read()


def look(fetch=ask):
    """(title or None when nothing is to be done, the report as Markdown)"""
    releases = [r for r in easy.ask_github(easy.RELEASES, fetch) if isinstance(r, dict) and not r.get('draft')
                and easy.version_key(str(r.get('tag_name', '')))]
    newest = max(releases, key=lambda r: easy.version_key(r['tag_name']))
    tag, usable = newest['tag_name'], easy.list_releases(fetch)
    lines = ['Newest release of valinet: **%s**%s, %s' % (tag, ' (marked as a test version)' if newest.get('prerelease') else '',
                                                          str(newest.get('published_at', ''))[:10]),
             'The app installs: **%s**' % (easy.recommended(usable)['tag_name'] if usable else 'none')]
    package = next((a for a in newest.get('assets', []) if str(a.get('name', '')).endswith('-python.zip')), None)
    if not package:
        return 'valinet %s has no -python.zip' % tag, '\n\n'.join(lines + ['The app cannot use a release without it.'])
    data = fetch(easy.DOWNLOADS + tag + '/' + package['name'])
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = [n for n in archive.namelist() if 'payload/' not in n and n.endswith('nbt_aa_installer.py')]
            known = bool(names) and hashlib.sha256(archive.read(names[0]).replace(b'\r\n', b'\n')).hexdigest() in easy.INSTALLERS
            manifest = json.loads(archive.read([n for n in archive.namelist() if n.endswith('payload/manifest.json')][0]))
        outside = [f['target'] for f in manifest['files']
                   if not f['target'].startswith(('{slot}/', easy.RT_DIR + '/', easy.engine.PLUGIN_DIR + '/'))]
    except (zipfile.BadZipFile, ValueError, LookupError, TypeError, AttributeError) as exc:
        return 'valinet %s is packed in a new way' % tag, '\n\n'.join(lines + [
            'This check cannot read it (%s: %s), so the app cannot either.' % (type(exc).__name__, exc), TODO])
    lines += ['Its nbt_aa_installer.py: %s' % ('known to the app' if known else '**new**, not in `INSTALLERS`'),
              'Files for places the app does not know: %s' % (', '.join('`%s`' % t for t in outside) or 'none')]
    if known and not outside and easy.fits(tag):
        return None, '\n\n'.join(lines + ['Nothing to do.'])
    if known and not outside:
        lines.append('The installer did not change: raising `NEWEST` in `installer/nbt_easy.py` is enough.')
    return 'valinet %s needs a look before the app can install it' % tag, '\n\n'.join(lines + [TODO])


def main():
    title, report = look()
    print(report.replace('**', ''))
    if '--github' in sys.argv:
        with open('report.md', 'w', encoding='utf-8') as file:
            file.write(report + '\n')
        with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as file:
            file.write('title=%s\n' % (title or ''))
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as file:
            file.write('## %s\n\n%s\n' % (title or 'Nothing to do', report))


if __name__ == '__main__':
    main()
