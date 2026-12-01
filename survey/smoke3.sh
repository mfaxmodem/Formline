#!/bin/bash
# Isolated-gateway + SMS OTP end-to-end test (run on the server in /opt/survey).
# Starts the gateway in DRY-RUN so no real SMS is sent or charged.
cd /opt/survey || exit 1
set -u

B=http://127.0.0.1:8090
CJ=/tmp/cj-otp-admin.txt
PJ=/tmp/cj-otp-public.txt
PJ2=/tmp/cj-otp-public2.txt
rm -f "$CJ" "$PJ" "$PJ2" /tmp/otp-*.html
fail=0
psql_q() { docker compose exec -T db psql -U survey -d survey -tAc "$1" | tr -d '[:space:]'; }
expect() {
  if [ "$2" = "$3" ]; then printf '  ok   %-32s %s\n' "$1" "$2"; else printf '  FAIL %-32s got=%s want=%s\n' "$1" "$2" "$3"; fail=1; fi
}
has() {
  if grep -q "$2" "$3"; then printf '  ok   %-32s contains\n' "$1"; else printf '  FAIL %-32s missing text\n' "$1"; fail=1; fi
}

echo "=== 0. network isolation"
if docker compose exec -T web python -c "import urllib.request;urllib.request.urlopen('http://example.com',timeout=5)" >/dev/null 2>&1; then
  printf '  FAIL %-32s web reached the internet\n' "web egress"; fail=1
else
  printf '  ok   %-32s blocked\n' "web egress"
fi
GW=$(docker compose exec -T web python -c "import urllib.request,json;print(json.load(urllib.request.urlopen('http://gateway:8080/health',timeout=5))['status'])" 2>/dev/null | tr -d '\r')
expect "web -> gateway health" "$GW" ok
if docker compose exec -T gateway python -c "import socket;s=socket.create_connection(('edge.ippanel.com',443),timeout=8);s.close()" >/dev/null 2>&1; then
  printf '  ok   %-32s reachable\n' "gateway egress"
else
  printf '  FAIL %-32s edge.ippanel.com:443 unreachable\n' "gateway egress"; fail=1
fi

echo "=== 1. start gateway in dry-run"
SMS_DRY_RUN=1 OTP_COOLDOWN_SECONDS=10 LOGIN_MODE=both docker compose up -d --force-recreate gateway web >/dev/null 2>&1
for _ in $(seq 1 40); do
  [ "$(curl -s -o /dev/null -w '%{http_code}' "$B/health")" = "200" ] && break
  sleep 1
done

echo "=== 2. admin form with OTP gate"
code=$(curl -s -c "$CJ" -b "$CJ" -o /dev/null -w '%{http_code}' --data-urlencode "username=admin" --data-urlencode "password=${ADMIN_PASSWORD:?set ADMIN_PASSWORD}" "$B/login")
expect "login" "$code" 303
LOC=$(curl -s -b "$CJ" -c "$CJ" -o /dev/null -D - --data-urlencode "title=فرم پیامکی تست" "$B/forms" | grep -i '^location:' | tr -d '\r' | awk '{print $2}')
FID=$(echo "$LOC" | grep -o '[0-9]\+')
SLUG=$(psql_q "select slug from forms where id=$FID")
printf '  form id: %s slug: %s\n' "$FID" "$SLUG"
printf 'بله\nخیر' > /tmp/otp-o.txt
expect "add question" "$(curl -s -b "$CJ" -o /dev/null -w '%{http_code}' "$B/forms/$FID/questions" --data-urlencode qtype=radio --data-urlencode "title=رضایت شما چیست؟" --data-urlencode "options@/tmp/otp-o.txt" --data-urlencode required=1)" 303
QID=$(psql_q "select id from questions where form_id=$FID order by id limit 1")
expect "enable otp" "$(curl -s -b "$CJ" -o /dev/null -w '%{http_code}' "$B/forms/$FID/meta" --data-urlencode "title=فرم پیامکی تست" --data-urlencode status=published --data-urlencode otp=1 --data-urlencode "thanks=سپاس")" 303
expect "otp setting stored" "$(psql_q "select settings->>'otp' from forms where id=$FID")" true

echo "=== 3. gate + send + verify"
code=$(curl -s -c "$PJ" -b "$PJ" -o /tmp/otp-gate.html -w '%{http_code}' "$B/f/$SLUG")
expect "gate page" "$code" 200
has "gate is otp mode" "رمز یک‌بارمصرف" /tmp/otp-gate.html

code=$(curl -s -c "$PJ" -b "$PJ" -o /dev/null -w '%{http_code}' --data-urlencode "phone=09121234567" "$B/f/$SLUG/otp/send")
expect "send otp" "$code" 303

code=$(curl -s -c "$PJ2" -b "$PJ2" -o /tmp/otp-cool.html -w '%{http_code}' --data-urlencode "phone=09121234567" "$B/f/$SLUG/otp/send")
expect "cooldown blocks" "$code" 400
has "cooldown message" "ثانیه دیگر" /tmp/otp-cool.html

OTP=$(docker compose logs --no-log-prefix --tail 300 gateway 2>/dev/null | grep -o 'otp=[0-9]\{6\}' | tail -1 | cut -d= -f2)
expect "code in gateway log" "${#OTP}" 6

code=$(curl -s -c "$PJ" -b "$PJ" -o /tmp/otp-bad.html -w '%{http_code}' --data-urlencode "code=000000" "$B/f/$SLUG/otp/verify")
expect "wrong code rejected" "$code" 400
has "wrong code message" "درست نیست" /tmp/otp-bad.html

code=$(curl -s -c "$PJ" -b "$PJ" -o /dev/null -w '%{http_code}' --data-urlencode "code=$OTP" "$B/f/$SLUG/otp/verify")
expect "correct code accepted" "$code" 303
code=$(curl -s -c "$PJ" -b "$PJ" -o /tmp/otp-form.html -w '%{http_code}' "$B/f/$SLUG")
expect "form after otp" "$code" 200
has "form shows question" "q_$QID" /tmp/otp-form.html

code=$(curl -s -b "$PJ" -c "$PJ" -o /dev/null -w '%{http_code}' --data-urlencode "q_$QID=o1" "$B/f/$SLUG")
expect "submit answer" "$code" 303
expect "phone stored" "$(psql_q "select meta->>'phone' from responses where form_id=$FID order by id desc limit 1")" "09121234567"
expect "no plaintext code" "$(psql_q "select count(*) from otp_codes where code_hash ~ '^[0-9]+$'")" 0

echo "=== 4. expiry and attempt limits"
sleep 11
code=$(curl -s -c "$PJ2" -b "$PJ2" -o /dev/null -w '%{http_code}' --data-urlencode "phone=09121234567" "$B/f/$SLUG/otp/send")
expect "resend after cooldown" "$code" 303
psql_q "update otp_codes set expires_at = now() - interval '1 minute' where form_id=$FID and used_at is null" >/dev/null
code=$(curl -s -c "$PJ2" -b "$PJ2" -o /tmp/otp-exp.html -w '%{http_code}' --data-urlencode "code=123456" "$B/f/$SLUG/otp/verify")
expect "expired code rejected" "$code" 400
has "expiry message" "به پایان رسیده" /tmp/otp-exp.html

sleep 11
code=$(curl -s -c "$PJ2" -b "$PJ2" -o /dev/null -w '%{http_code}' --data-urlencode "phone=09121234567" "$B/f/$SLUG/otp/send")
expect "third send" "$code" 303
OTP3=$(docker compose logs --no-log-prefix --tail 300 gateway 2>/dev/null | grep -o 'otp=[0-9]\{6\}' | tail -1 | cut -d= -f2)
for i in 1 2 3 4 5; do
  code=$(curl -s -c "$PJ2" -b "$PJ2" -o /tmp/otp-try.html -w '%{http_code}' --data-urlencode "code=999999" "$B/f/$SLUG/otp/verify")
done
expect "attempt limit response" "$code" 400
code=$(curl -s -c "$PJ2" -b "$PJ2" -o /tmp/otp-after.html -w '%{http_code}' --data-urlencode "code=$OTP3" "$B/f/$SLUG/otp/verify")
expect "locked after 5 tries" "$code" 400
has "still gated" "رمز یک‌بارمصرف" /tmp/otp-after.html

echo "=== 5. cleanup"
curl -s -b "$CJ" -o /dev/null -X POST "$B/forms/$FID/delete"
expect "test form removed" "$(psql_q "select count(*) from forms where id=$FID")" 0
docker compose up -d --force-recreate gateway web >/dev/null 2>&1
for _ in $(seq 1 40); do
  [ "$(curl -s -o /dev/null -w '%{http_code}' "$B/health")" = "200" ] && break
  sleep 1
done

echo
if [ "$fail" = "0" ]; then echo "ALL CHECKS PASSED"; else echo "SOME CHECKS FAILED"; fi
exit "$fail"
