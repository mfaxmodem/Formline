#!/usr/bin/env bash
# Security smoke checks for a deployed instance.
#
#   cd survey && bash security.sh            # uses the compose web container
#   BASE_URL=https://example.com bash security.sh <container-id>
#
# Checks security headers, CSP framing rules, the auth surface, CSRF, TRACE,
# path traversal, media file protection, error handling and session cookies.
set -u
B="${BASE_URL:-http://127.0.0.1:8090}"
B="${B%/}"
CID="${1:-$(docker compose ps -q web)}"
fail=0
ok() { printf '  ok   %-46s %s\n' "$1" "$2"; }
bad() { printf '  FAIL %-46s %s\n' "$1" "$2"; fail=1; }
expect() { if [ "$2" = "$3" ]; then ok "$1" "$2"; else bad "$1" "got=$2 want=$3"; fi; }
has_header() {
  if printf '%s' "$2" | grep -qi "^$1:"; then ok "$3" "present"; else bad "$3" "missing $1"; fi
}
no_header() {
  if printf '%s' "$2" | grep -qi "^$1:"; then bad "$3" "unexpected $1"; else ok "$3" "absent"; fi
}

echo "== headers =="
# sms-only deployments redirect /login to /login/sms, so follow one hop.
code=$(curl -sL -o /dev/null -w '%{http_code}' "$B/login")
expect "login page reachable" "$code" 200
H=$(curl -sL -D - -o /dev/null "$B/login")
has_header "x-content-type-options" "$H" "nosniff"
has_header "referrer-policy" "$H" "referrer policy"
has_header "permissions-policy" "$H" "permissions policy"
has_header "x-frame-options" "$H" "frame denied"
if printf '%s' "$H" | grep -qi "frame-ancestors 'none'"; then ok "csp frame-ancestors none" "present"; else bad "csp frame-ancestors none" "missing"; fi
if printf '%s' "$H" | grep -qi "object-src 'none'"; then ok "csp object-src none" "present"; else bad "csp object-src none" "missing"; fi
if printf '%s' "$B" | grep -qi '^https://'; then
  has_header "strict-transport-security" "$H" "HSTS on https"
else
  no_header "strict-transport-security" "$H" "no HSTS on plain http"
fi

echo "== public pages stay frameable =="
S=$(curl -s -D - -o /dev/null "$B/static/style.css")
no_header "x-frame-options" "$S" "static assets frameable"
if printf '%s' "$S" | grep -qi "frame-ancestors \\*"; then ok "csp allows embedding public form" "present"; else bad "csp allows embedding public form" "missing"; fi

echo "== auth surface =="
code=$(curl -s -o /dev/null -w '%{http_code}' -D /tmp/sec_admin.h "$B/forms/1")
expect "admin page asks for login" "$code" 303
if grep -qi "^location: /login" /tmp/sec_admin.h; then ok "redirect target /login" "ok"; else bad "redirect target /login" "$(grep -i '^location' /tmp/sec_admin.h)"; fi
code=$(curl -s -o /dev/null -w '%{http_code}' "$B/api/v1/forms/anything")
expect "api without token" "$code" 401
code=$(curl -s -o /dev/null -w '%{http_code}' "$B/docs")
expect "api docs disabled" "$code" 404
code=$(curl -s -o /dev/null -w '%{http_code}' "$B/openapi.json")
expect "openapi disabled" "$code" 404

echo "== csrf / methods / traversal =="
code=$(curl -s -o /dev/null -w '%{http_code}' -X POST -H 'Origin: https://evil.example' "$B/logout")
expect "cross-site POST rejected" "$code" 403
code=$(curl -s -o /dev/null -w '%{http_code}' -X TRACE "$B/")
expect "TRACE refused" "$code" 405
code=$(curl -s --path-as-is -o /dev/null -w '%{http_code}' "$B/static/../app/main.py")
if [ "$code" = "400" ] || [ "$code" = "404" ]; then ok "path traversal blocked" "$code"; else bad "path traversal blocked" "$code"; fi
code=$(curl -s -o /dev/null -w '%{http_code}' "$B/files/secret.png")
if [ "$code" = "403" ] || [ "$code" = "404" ]; then ok "media files require auth" "$code"; else bad "media files require auth" "$code"; fi
code=$(curl -s -o /tmp/sec_404.html -w '%{http_code}' "$B/f/does-not-exist-xyz")
expect "unknown form is 404" "$code" 404
if grep -qi "traceback\|stack trace" /tmp/sec_404.html; then bad "no traceback in 404" "leaked"; else ok "no traceback in 404" "clean"; fi
if grep -qi "<!doctype html" /tmp/sec_404.html; then ok "unknown URL is an HTML page" "yes"; else bad "unknown URL is an HTML page" "raw response"; fi
code=$(curl -s -o /dev/null -w '%{http_code}' "$B/favicon.ico")
expect "favicon served" "$code" 200
code=$(curl -s -o /dev/null -w '%{http_code}' "$B/%2e%2e/%2e%2e/etc/passwd")
if [ "$code" = "400" ] || [ "$code" = "404" ]; then ok "encoded traversal blocked" "$code"; else bad "encoded traversal blocked" "$code"; fi

echo "== session cookie flags =="
cookies=$(docker exec -e PYTHONPATH=/code "$CID" python -c "
import http.cookiejar, os, urllib.error, urllib.parse, urllib.request

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

jar = http.cookiejar.CookieJar()
op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar), NoRedirect)
data = urllib.parse.urlencode({'username': 'admin', 'password': os.environ.get('ADMIN_PASSWORD','')}).encode()
try:
    op.open(urllib.request.Request('http://127.0.0.1:8000/login', data=data), timeout=10)
    print('NO-SET-COOKIE')
except urllib.error.HTTPError as error:
    print(' | '.join(error.headers.get_all('set-cookie') or []))
")
echo "  set-cookie: $cookies"
if printf '%s' "$cookies" | grep -qi "httponly"; then ok "session cookie httpOnly" "yes"; else bad "session cookie httpOnly" "$cookies"; fi
if printf '%s' "$cookies" | grep -qi "samesite=lax"; then ok "session cookie SameSite" "lax"; else bad "session cookie SameSite" "$cookies"; fi
if printf '%s' "$B" | grep -qi '^https://'; then
  if printf '%s' "$cookies" | grep -qi "; secure"; then ok "Secure cookie on https" "present"; else bad "Secure cookie on https" "missing"; fi
else
  if printf '%s' "$cookies" | grep -qi "; secure"; then bad "no Secure on plain http" "present"; else ok "no Secure on plain http" "absent"; fi
fi

echo "-----------------------------------------"
if [ "$fail" = "0" ]; then echo "ALL SECURITY CHECKS PASSED"; else echo "SECURITY CHECKS FAILED"; fi
rm -f /tmp/sec_admin.h /tmp/sec_404.html
exit "$fail"
