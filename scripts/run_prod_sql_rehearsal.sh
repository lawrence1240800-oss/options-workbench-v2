#!/bin/zsh -f
set -euo pipefail
umask 077
cd "${0:A:h}/.."
export PATH="/usr/bin:/bin:/usr/sbin:/sbin"

[[ "$OSTYPE" == darwin* && -x /usr/bin/python3 ]] || { print -u2 "STOP: macOS + /usr/bin/python3 required"; exit 1; }

work=$(/usr/bin/mktemp -d /tmp/wb-prod-sql-rehearsal.XXXXXXXX)
cleanup_rehearsal() {
  if [[ -n "$work" && "$work" == /tmp/wb-prod-sql-rehearsal.???????? && -d "$work" && ! -L "$work" ]]; then
    /bin/rm -rf -- "$work"
  fi
}
trap cleanup_rehearsal EXIT
/bin/mkdir -m 700 "$work/home" "$work/tmp" "$work/bin"

clean_env() {
  /usr/bin/env -i PATH="$PATH" HOME="$work/home" TMPDIR="$work/tmp" LANG=en_US.UTF-8 \
    XDG_DATA_HOME="$work/home/data" XDG_CONFIG_HOME="$work/home/config" \
    UV_CACHE_DIR="$work/cache" UV_PYTHON_INSTALL_DIR="$work/python" \
    UV_PYTHON_BIN_DIR="$work/bin" UV_NO_PROGRESS=1 "$@"
}

print "Production SQL Rehearsal: bootstrapping isolated uv + Python 3.12.16 in /tmp..."
clean_env /usr/bin/python3 -I -S -B - "$work" <<'PYUV'
import hashlib, json, platform, shutil, subprocess, sys, zipfile
from pathlib import Path
from urllib.parse import urlsplit

UV = '0.13.15'
WHEELS = {
    'arm64': ('macosx_11_0_arm64', 'ad07db18d9b73584fdd080232756121175c8444f09a1c2198c5652f5ff28a796'),
    'x86_64': ('macosx_10_12_x86_64', 'c3ca48aa0e7c8a9af3af6317f4e9c7be139df337a0bb3c6259512cc650f18680'),
}
work = Path(sys.argv[1]).resolve(strict=True)
tag, pin = WHEELS[platform.machine()]
wheel_name = f'uv-{UV}-py3-none-{tag}.whl'
meta = work / 'meta.json'
whl = work / 'uv.whl'
subprocess.run(['/usr/bin/curl', '-q', '--proto', '=https', '--fail', '--silent', '--show-error',
                '--connect-timeout', '15', '--max-time', '60', '--retry', '2', '--output', str(meta), '--url', f'https://pypi.org/pypi/uv/{UV}/json'], check=True)
row = [r for r in json.loads(meta.read_bytes())['urls'] if r['filename'] == wheel_name][0]
assert row['digests']['sha256'] == pin and urlsplit(row['url']).netloc == 'files.pythonhosted.org'
subprocess.run(['/usr/bin/curl', '-q', '--proto', '=https', '--fail', '--silent', '--show-error',
                '--connect-timeout', '15', '--max-time', '90', '--retry', '2', '--output', str(whl), '--url', row['url']], check=True)
assert hashlib.sha256(whl.read_bytes()).hexdigest() == pin
with zipfile.ZipFile(whl) as z:
    with z.open(f'uv-{UV}.data/scripts/uv') as src, (work / 'uv').open('xb') as dst:
        shutil.copyfileobj(src, dst)
(work / 'uv').chmod(0o700)
print(f'PASS • uv {UV} ({platform.machine()}) SHA-256 verified', flush=True)
PYUV

exe="$work/env/bin/python"
clean_env "$work/uv" --no-config venv --no-project --managed-python --python cpython-3.12.16 "$work/env"
clean_env "$work/uv" --no-config pip install --python "$exe" --only-binary :all: \
  --default-index https://pypi.org/simple \
  fastapi==0.168.4 uvicorn==0.58.0 pydantic==2.14.4 tzdata==2026.6 \
  requests==2.34.2 cryptography==46.0.7 psycopg==3.3.10 psycopg-binary==3.3.10 \
  pgserver==0.1.4 httpx==0.28.1

print "Running Production SQL Rehearsal (01_PRODUCTION_INIT.sql + 02_PRODUCTION_VERIFY.sql + Full App E2E)..."
clean_env "$exe" -I -B -u scripts/run_prod_sql_rehearsal.py
