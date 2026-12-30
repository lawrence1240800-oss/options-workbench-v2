"""Opt-in loopback-only Supabase PKCE trial. No sign-up, implicit tokens or dynamic redirects."""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
from datetime import timedelta
from uuid import UUID

from fastapi import HTTPException
from fastapi.responses import HTMLResponse
import requests

from . import auth_cloud as auth, pg_adapter as pg

ORIGIN = 'http://127.0.0.1:8765'
CALLBACK = '/auth/callback'
FINISH = '/api/auth/magic/finish'
COOKIE = 'wb_qa_pkce'
TTL = 600


def enabled():
    return os.environ.get('WORKBENCH_AUTH_METHOD', 'otp') == 'magic_link'


def _guard(request, write=True):
    if not enabled():
        raise HTTPException(404)
    pg.check_config()
    if (request.url.scheme != 'http' or request.headers.get('host') != ORIGIN[7:]
            or not request.client or request.client.host != '127.0.0.1'
            or (write and request.headers.get('origin') != ORIGIN)):
        raise HTTPException(403, '只限同一部電腦嘅指定測試網址')


def _box():
    from cryptography.fernet import Fernet
    key = hmac.digest(os.environ['WORKBENCH_SESSION_SECRET'].encode(), b'wb-qa-link-v1', 'sha256')
    return Fernet(base64.urlsafe_b64encode(key))


def _post(endpoint, params, data):
    url = os.environ['SUPABASE_URL'].rstrip('/') + '/auth/v1/' + endpoint
    try:
        response = requests.post(url, params=params, headers={'apikey': os.environ['SUPABASE_ANON_KEY']},
                                 json=data, timeout=10, allow_redirects=False)
    except requests.RequestException:
        raise HTTPException(502, '電郵服務未能連線') from None
    if response.status_code == 429:
        raise HTTPException(429, '電郵服務暫時限流，請稍後再試')
    if response.status_code < 200 or response.status_code >= 300:
        raise HTTPException(401 if endpoint == 'token' else 502, '電郵驗證未完成')
    return response


def start(conn, request, response, email, label):
    _guard(request)
    email = email.strip().lower()
    if not email or len(email) > 254 or email not in auth._configured_owner_and_invites()[1]:
        raise PermissionError('此電郵未獲邀請')
    conn.lock('login:' + email)
    conn.scope('login_email', email)
    auth._check_otp_rate_limit(conn, email)
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode('ascii')).digest()
    challenge = base64.urlsafe_b64encode(digest).decode('ascii').rstrip('=')
    cid = 'ml_' + secrets.token_hex(16)
    _post('otp', {'redirect_to': ORIGIN + CALLBACK}, {
        'email': email, 'create_user': False,
        'code_challenge': challenge, 'code_challenge_method': 's256',
    })
    now = auth._now_dt()
    conn.execute("""INSERT INTO otp_challenges (id,email,code_hash,expires_at,created_at)
                 VALUES (?,?,?,?,?)""", (cid, email, auth._sha256(cid + ':' + verifier),
                 auth._iso(now + timedelta(seconds=TTL)), auth._iso(now)))
    data = json.dumps([cid, email, verifier, label.strip()[:80] or 'Browser'],ensure_ascii=False)
    response.set_cookie(COOKIE, _box().encrypt(data.encode()).decode('ascii'), max_age=TTL,
                        path=FINISH, httponly=True, samesite='lax')
    return {'sent': True, 'magic_link': True,
            'message': '已申請登入連結。請喺同一部 Mac、同一個瀏覽器開最新電郵，然後確認登入。'}


def finish(conn, request, code):
    _guard(request)
    if not isinstance(code, str) or not re.fullmatch(r'[0-9A-Za-z._~-]{16,512}', code):
        raise PermissionError
    from cryptography.fernet import InvalidToken
    try:
        raw = _box().decrypt(request.cookies.get(COOKIE, '').encode(), ttl=TTL)
        cid, email, verifier, label = json.loads(raw)
    except (InvalidToken, TypeError, ValueError):
        raise PermissionError from None
    if email not in auth._configured_owner_and_invites()[1]:
        raise PermissionError
    conn.lock('login:' + email)
    conn.scope('login_email', email)
    row = conn.execute("""SELECT code_hash,expires_at FROM otp_challenges
                          WHERE id=? AND email=? AND consumed_at IS NULL FOR UPDATE""",
                       (cid, email)).fetchone()
    if (not row or auth._parse_iso(row['expires_at']) <= auth._now_dt()
            or not hmac.compare_digest(row['code_hash'], auth._sha256(cid + ':' + verifier))):
        raise PermissionError
    # Only a verified, confirmed, non-anonymous provider identity can open a ledger.
    result = _post('token', {'grant_type': 'pkce'}, {'auth_code': code, 'code_verifier': verifier})
    try:
        data = result.json()
        user = data['user']
        uid = str(UUID(user['id']))
        if (not data['access_token'] or user['is_anonymous'] is not False
                or not user['email_confirmed_at'] or user['email'].strip().lower() != email):
            raise PermissionError
    except (ValueError, KeyError, TypeError, AttributeError):
        raise PermissionError from None
    now = auth._iso(auth._now_dt())
    updated = conn.execute("""UPDATE otp_challenges SET consumed_at=?
                          WHERE id=? AND email=? AND consumed_at IS NULL AND expires_at>?""",
                          (now, cid, email, now))
    if updated.rowcount != 1:
        raise PermissionError
    identity = auth.ensure_invited_user(conn, email, external_user_id=uid)
    return auth.issue_session(conn, identity, 'supabase', label, request.headers.get('user-agent', ''))


def page(request):
    _guard(request, write=False)
    nonce = secrets.token_urlsafe(24)
    # No third-party resources. Remove sensitive URL components before any further requests.
    return HTMLResponse(_PAGE.replace('__NONCE__', nonce), headers={
        'Cache-Control': 'private, no-store', 'Referrer-Policy': 'no-referrer',
        'X-Frame-Options': 'DENY', 'X-Content-Type-Options': 'nosniff',
        'Content-Security-Policy': "default-src 'none'; script-src 'nonce-" + nonce +
            "'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
    })


_PAGE = """<!doctype html><html lang="zh-HK"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>私人登入 · 本機測試</title></head><body><main>
<h1>期權工作台 · 測試登入</h1><p id="status" role="status">正在核對登入連結…</p>
<button id="confirm" type="button" hidden>確認登入測試帳戶</button>
<p><a href="/">返回工作台</a></p></main>
<script nonce="__NONCE__">
(() => {
  const params = new URLSearchParams(location.search);
  const forbidden = !!location.hash || Array.from(params.keys()).some(k => k !== 'code');
  history.replaceState(null, '', '/auth/callback');
  const message = document.querySelector('#status');
  const submit = document.querySelector('#confirm');
  let code = params.get('code');
  if (forbidden || params.getAll('code').length !== 1 || !/^[a-zA-Z0-9._~-]{16,512}$/.test(code || '')) {
    message.textContent = '連結無效或格式不符。請由本機工作台重新開始，切勿分享網址。';
    return;
  }
  params.delete('code');
  message.textContent = '只喺你剛剛用呢個瀏覽器申請登入時，先撳確認。';
  submit.hidden = false;
  submit.onclick = async () => {
    if (submit.disabled) return;
    submit.disabled = true;
    message.textContent = '確認緊…';
    try {
      const result = await fetch('/api/auth/magic/finish', {method:'POST', credentials:'same-origin',
        redirect:'error', headers:{'Content-Type':'application/json'},body:JSON.stringify({code})});
      if (!result.ok || (await result.json()).authenticated !== true) throw new Error();
      location.replace('/');
    } catch {
      message.textContent = '未能登入。請用提出申請嗰部 Mac 同一個瀏覽器，核對連結有冇過期。';
    } finally { code = null; }
  };
})();
</script></body></html>"""
