"""Check that workbench gateways serve the same freshly built web release."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import gzip
import json
from pathlib import Path
import sys
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen
from uuid import uuid4


class VerificationError(Exception):
    pass


def get(origin, path, expected_status=200, **headers):
    request = Request(origin + path, headers=headers)
    try:
        response = urlopen(request, timeout=10)
    except HTTPError as error:
        response = error
    with response:
        if response.status != expected_status:
            raise VerificationError(f'{path}: expected HTTP {expected_status}, got {response.status}')
        return response.headers, response.read()


def check_cache(path, headers, expected):
    directives = {part.strip().lower() for header in headers.get_all('Cache-Control', [])
                  for part in header.split(',')}
    if not expected <= directives:
        raise VerificationError(f'{path}: expected cache directives {sorted(expected)}, got {sorted(directives)}')
    if ({'no-cache', 'no-store'} & expected) and ({'immutable', 'public'} & directives):
        raise VerificationError(f'{path}: unexpectedly cacheable response')


def verify_asset(origin, dist, file):
    path = '/' + quote(file.relative_to(dist).as_posix(), safe='/')
    expected = file.read_bytes()
    cache = {'public', 'max-age=31536000', 'immutable'}
    headers, body = get(origin, path, **{'Accept-Encoding': 'identity'})
    check_cache(path, headers, cache)
    if headers.get('Content-Encoding') or body != expected:
        raise VerificationError(f'{path}: original asset differs from the build')

    compressed = file.with_name(file.name + '.gz')
    if not compressed.is_file():
        return 0, 0
    headers, body = get(origin, path, **{'Accept-Encoding': 'gzip'})
    check_cache(path, headers, cache)
    varies = {part.strip().lower() for header in headers.get_all('Vary', []) for part in header.split(',')}
    if headers.get('Content-Encoding') != 'gzip' or 'accept-encoding' not in varies:
        raise VerificationError(f'{path}: gzip variant or Vary header is missing')
    if body != compressed.read_bytes() or gzip.decompress(body) != expected:
        raise VerificationError(f'{path}: gzip variant differs from the build')
    return 1, len(body)


def verify(origin, dist):
    html = (dist / 'index.html').read_bytes()
    path = '/research'
    headers, body = get(origin, path)
    check_cache(path, headers, {'no-cache'})
    if body != html or not headers.get('ETag'):
        raise VerificationError(f'{path}: entry differs from the build or has no ETag')
    headers, body = get(origin, path, expected_status=304, **{'If-None-Match': headers['ETag']})
    check_cache(path, headers, {'no-cache'})
    if body:
        raise VerificationError(f'{path}: a 304 response returned a body')

    path = f'/assets/missing-release-check-{uuid4().hex}.js'
    headers, _ = get(origin, path, expected_status=404)
    check_cache(path, headers, {'no-store'})
    headers, _ = get(origin, '/api/session')
    check_cache('/api/session', headers, {'no-store'})
    headers, _ = get(origin, '/api/research', expected_status=401)
    check_cache('/api/research', headers, {'no-store'})
    headers, body = get(origin, '/readyz')
    check_cache('/readyz', headers, {'no-store'})
    ready = json.loads(body)
    if not all(ready.get(key) is True for key in ('ok', 'database', 'model')):
        raise VerificationError('/readyz: application, database or model is unavailable')

    assets = sorted(file for file in (dist / 'assets').iterdir() if file.is_file() and file.suffix != '.gz')
    if not assets:
        raise VerificationError('build contains no assets')
    with ThreadPoolExecutor(max_workers=4) as executor:
        results = list(executor.map(lambda file: verify_asset(origin, dist, file), assets))
    gzip_count = sum(count for count, _ in results)
    if not gzip_count:
        raise VerificationError('build contains no precompressed assets')
    gzip_bytes = sum(size for _, size in results)
    print(f'{origin}  {len(assets)} original assets, {gzip_count} exact gzip variants ({gzip_bytes:,} bytes), '
          'HTTP 304, 404 and API cache policy verified', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dist', type=Path, required=True, help='Path to a fresh Vite production build')
    parser.add_argument('origins', nargs='+', help='Workbench origins, such as http://127.0.0.1:8080')
    args = parser.parse_args()
    for origin in args.origins:
        try:
            verify(origin.rstrip('/'), args.dist)
        except (OSError, ValueError, VerificationError) as error:
            print(f'{origin}  {error}', file=sys.stderr)
            return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
