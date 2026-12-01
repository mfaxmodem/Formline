#!/bin/bash
# SMS-only login end-to-end test. Uses the gateway in DRY-RUN: no real SMS.
cd /opt/survey || exit 1
set -u

B=http://127.0.0.1:8090
ADMIN=/tmp/cj-sms-admin.txt
LOGIN=/tmp/cj-sms-login.txt
PHONE=09120041833
rm -f "$ADMIN" "$LOGIN" /tmp/sms-*.html
fail=0
psql_q() { docker compose exec -T db psql -U survey -d survey -tAc "$1" | tr -d '[:space:]'; }
expect() {
  if [ "$2" = "$3" ]; then printf '  ok   %-32s %s\n' "$1" "$2"; else printf '  FAIL %-32s got=%s want=%s\n' "$1" "$2" "$3"; fail=1; fi
}
has() {
  if grep -q "$2" "$3"; then printf '  ok   %-32s contains\n' "$1"; else printf '  FAIL %-32s missing text\n' "$1"; fail=1; fi
}
wait_web() {
  for _ in $(seq 1 45); do
    [ "$(curl -s -o /dev/null -w '%{http_code}' "$B/health")" = "200" ] && return 0
    sleep 1
  done
  return 1
}
external_probe() {
  docker compose exec -T -e ADMIN_PASSWORD="$ADMIN_PASSWORD" gateway python - <<"PY" | tr -d '\r'
import os, urllib.request, urllib.error, urllib.parse
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None
op = urllib.request.build_opener(NoRedirect)
def probe(method, path, data=None):
    req = urllib.request.Request("http://web:8000" + path, data=data, method=method)
    try:
        r = op.open(req, timeout=5)
        return str(r.status) + " " + str(r.headers.get("Location"))
    except urllib.error.HTTPError as e:
        return str(e.code) + " " + str(e.headers.get("Location"))
print(probe("GET", "/login"))
body = urllib.parse.urlencode({"username": "admin", "password": os.environ["ADMIN_PASSWORD"]}).encode()
print(probe("POST", "/login", body))
PY
}

echo "=== 1. sms-only policy (default mode)"
expect "login mode" "$(docker compose exec -T web printenv LOGIN_MODE | tr -d '\r')" sms
RES=$(external_probe)
expect "external /login -> sms" "$(echo "$RES" | sed -n 1p)" "303 /login/sms"
expect "external password blocked" "$(echo "$RES" | sed -n 2p)" "303 /login/sms"
if grep -q "ورود با رمز عبور" /tmp/sms-public-login.html 2>/dev/null; then :; fi
code=$(curl -s -o /tmp/sms-public-login.html -w '%{http_code}' "$B/login/sms")
expect "sms login page" "$code" 200
if grep -q 'href="/login"' /tmp/sms-public-login.html; then
  printf '  FAIL %-32s password link shown\n' "password link hidden"; fail=1
else
  printf '  ok   %-32s hidden\n' "password link hidden"
fi

echo "=== 2. break-glass for admin tests"
LOGIN_MODE=both docker compose up -d --force-recreate web >/dev/null 2>&1
wait_web
code=$(curl -s -c "$ADMIN" -b "$ADMIN" -o /dev/null -w '%{http_code}' --data-urlencode "username=admin" --data-urlencode "password=${ADMIN_PASSWORD:?set ADMIN_PASSWORD}" "$B/login")
expect "break-glass password" "$code" 303
code=$(curl -s -b "$ADMIN" -o /tmp/sms-account.html -w '%{http_code}' "$B/account")
expect "account page" "$code" 200
has "account shows phone" "$PHONE" /tmp/sms-account.html

code=$(curl -s -b "$ADMIN" -o /dev/null -w '%{http_code}' --data-urlencode "username=no-phone" --data-urlencode "password=Secret123" --data-urlencode "role=viewer" "$B/users")
expect "user without phone rejected" "$code" 400
code=$(curl -s -b "$ADMIN" -o /dev/null -w '%{http_code}' --data-urlencode "username=phone-user" --data-urlencode "password=Secret123" --data-urlencode "role=viewer" --data-urlencode "phone=09121112233" "$B/users")
expect "user with phone accepted" "$code" 303
psql_q "delete from users where username='phone-user'" >/dev/null
curl -s -b "$ADMIN" -o /dev/null --data-urlencode "phone=" "$B/account/phone"
expect "cannot clear own phone" "$(psql_q "select phone from users where username='admin'")" "$PHONE"

echo "=== 3. sms login (dry-run)"
SMS_DRY_RUN=1 docker compose up -d --force-recreate gateway >/dev/null 2>&1
ready=no
for _ in $(seq 1 30); do
  ready=$(docker compose exec -T web python -c "import urllib.request,json;d=json.load(urllib.request.urlopen('http://gateway:8080/health',timeout=3));print('yes' if d.get('dry_run') else 'no')" 2>/dev/null | tr -d '\r')
  [ "$ready" = "yes" ] && break
  sleep 1
done
expect "gateway in dry-run" "${ready:-no}" yes

code=$(curl -s -c "$LOGIN" -b "$LOGIN" -o /tmp/sms-page.html -w '%{http_code}' "$B/login/sms")
expect "sms page" "$code" 200
code=$(curl -s -c "$LOGIN" -b "$LOGIN" -o /dev/null -w '%{http_code}' --data-urlencode "phone=$PHONE" "$B/login/sms")
expect "request code" "$code" 303
code=$(curl -s -c "$LOGIN" -b "$LOGIN" -o /tmp/sms-code.html -w '%{http_code}' "$B/login/sms")
expect "code page" "$code" 200
has "masked phone" "0912\*\*\*833" /tmp/sms-code.html

OTP=$(docker compose logs --no-log-prefix --tail 300 gateway 2>/dev/null | grep -o 'otp=[0-9]\{6\}' | tail -1 | cut -d= -f2)
expect "code in log" "${#OTP}" 6

code=$(curl -s -b "$LOGIN" -c "$LOGIN" -o /tmp/sms-wrong.html -w '%{http_code}' --data-urlencode "code=000001" "$B/login/sms/verify")
expect "wrong code rejected" "$code" 400
has "wrong code message" "درست نیست" /tmp/sms-wrong.html

code=$(curl -s -b "$LOGIN" -c "$LOGIN" -o /dev/null -w '%{http_code}' --data-urlencode "code=$OTP" "$B/login/sms/verify")
expect "correct code" "$code" 303
code=$(curl -s -b "$LOGIN" -o /tmp/sms-dash.html -w '%{http_code}' "$B/")
expect "logged in" "$code" 200
has "dashboard rendered" "پرسش" /tmp/sms-dash.html

echo "=== 4. unknown number sends nothing"
before=$(docker compose logs --no-log-prefix --tail 400 gateway 2>/dev/null | grep -c 'DRY-RUN pattern sms')
code=$(curl -s -c /tmp/cj-sms-unknown.txt -b /tmp/cj-sms-unknown.txt -o /dev/null -w '%{http_code}' --data-urlencode "phone=09129999999" "$B/login/sms")
expect "unknown number accepted" "$code" 303
sleep 1
after=$(docker compose logs --no-log-prefix --tail 400 gateway 2>/dev/null | grep -c 'DRY-RUN pattern sms')
expect "no sms for unknown" "$after" "$before"
code=$(curl -s -b /tmp/cj-sms-unknown.txt -o /tmp/sms-unknown.html -w '%{http_code}' --data-urlencode "code=123456" "$B/login/sms/verify")
expect "unknown cannot verify" "$code" 400
rm -f /tmp/cj-sms-unknown.txt

echo "=== 5. restore production settings"
docker compose up -d --force-recreate web gateway >/dev/null 2>&1
wait_web
expect "login mode restored" "$(docker compose exec -T web printenv LOGIN_MODE | tr -d '\r')" sms
RES=$(external_probe)
expect "external /login blocked again" "$(echo "$RES" | sed -n 1p)" "303 /login/sms"
docker compose exec -T db psql -U survey -d survey -qc "delete from login_codes" >/dev/null

echo
if [ "$fail" = "0" ]; then echo "ALL CHECKS PASSED"; else echo "SOME CHECKS FAILED"; fi
exit "$fail"
