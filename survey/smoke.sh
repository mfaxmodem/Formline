#!/bin/bash
# End-to-end smoke test for the survey app running on 127.0.0.1:8090
set -u
cd /opt/survey || exit 1

B=http://127.0.0.1:8090
CJ=/tmp/survey-cookies.txt
rm -f "$CJ"
fail=0
check() { printf '%-22s %s\n' "$1" "$2"; }

code=$(curl -s -c "$CJ" -b "$CJ" -o /dev/null -w '%{http_code}' \
  --data-urlencode "username=admin" --data-urlencode "password=${ADMIN_PASSWORD:?set ADMIN_PASSWORD}" "$B/login")
check "login(post)" "$code"; [ "$code" = "303" ] || fail=1

code=$(curl -s -b "$CJ" -o /dev/null -w '%{http_code}' "$B/")
check "dashboard" "$code"; [ "$code" = "200" ] || fail=1

LOC=$(curl -s -b "$CJ" -c "$CJ" -o /dev/null -D - \
  --data-urlencode "title=نظرسنجی رضایت کارکنان (نمونه)" "$B/forms" \
  | grep -i '^location:' | tr -d '\r' | awk '{print $2}')
FID=$(echo "$LOC" | grep -o '[0-9]\+')
check "create form" "id=$FID"; [ -n "$FID" ] || { echo "ABORT: no form id"; exit 1; }

printf 'خیلی راضی\nراضی\nمتوسط\nناراضی\nخیلی ناراضی' > /tmp/opts.txt
printf 'بله\nخیر\nتا حدی' > /tmp/opts2.txt
printf 'خدمات اداری\nرفاه و بیمه\nمحیط کار\nآموزش' > /tmp/opts3.txt

code=$(curl -s -b "$CJ" -o /dev/null -w '%{http_code}' "$B/forms/$FID/questions" \
  --data-urlencode "qtype=radio" --data-urlencode "title=چقدر از محیط کار راضی هستید؟" \
  --data-urlencode "options@/tmp/opts.txt" --data-urlencode "required=1" --data-urlencode "help_text=۱ یعنی خیلی ناراضی، ۵ یعنی خیلی راضی")
check "add radio" "$code"; [ "$code" = "303" ] || fail=1

code=$(curl -s -b "$CJ" -o /dev/null -w '%{http_code}' "$B/forms/$FID/questions" \
  --data-urlencode "qtype=checkbox" --data-urlencode "title=کدام حوزه‌ها نیاز به بهبود دارند؟" \
  --data-urlencode "options@/tmp/opts3.txt")
check "add checkbox" "$code"; [ "$code" = "303" ] || fail=1

code=$(curl -s -b "$CJ" -o /dev/null -w '%{http_code}' "$B/forms/$FID/questions" \
  --data-urlencode "qtype=rating" --data-urlencode "title=احساس تعلق سازمانی خود را امتیاز دهید")
check "add rating" "$code"; [ "$code" = "303" ] || fail=1

code=$(curl -s -b "$CJ" -o /dev/null -w '%{http_code}' "$B/forms/$FID/questions" \
  --data-urlencode "qtype=long_text" --data-urlencode "title=پیشنهاد شما چیست؟")
check "add long_text" "$code"; [ "$code" = "303" ] || fail=1

code=$(curl -s -b "$CJ" -o /dev/null -w '%{http_code}' "$B/forms/$FID/questions" \
  --data-urlencode "qtype=radio" --data-urlencode "title=آیا با ادامه این نظرسنجی‌ها موافقید؟" \
  --data-urlencode "options@/tmp/opts2.txt")
check "add conditional base" "$code"; [ "$code" = "303" ] || fail=1

# conditional follow-up: show only when the previous answer equals "بله"
BASE_QID=$(docker compose exec -T db psql -U survey -d survey -tAc \
  "select id from questions where form_id=$FID order by position desc limit 1" | tr -d '[:space:]')
code=$(curl -s -b "$CJ" -o /dev/null -w '%{http_code}' "$B/forms/$FID/questions" \
  --data-urlencode "qtype=short_text" --data-urlencode "title=چه بازه‌ای برای تکرار مناسب‌تر است؟")
check "add follow-up" "$code"; [ "$code" = "303" ] || fail=1
FOLLOW_QID=$(docker compose exec -T db psql -U survey -d survey -tAc \
  "select id from questions where form_id=$FID order by position desc limit 1" | tr -d '[:space:]')
code=$(curl -s -b "$CJ" -o /dev/null -w '%{http_code}' "$B/questions/$FOLLOW_QID/update" \
  --data-urlencode "title=چه بازه‌ای برای تکرار مناسب‌تر است؟" \
  --data-urlencode "logic_qid=$BASE_QID" --data-urlencode "logic_op=eq" \
  --data-urlencode "logic_value=بله")
check "set logic" "$code"; [ "$code" = "303" ] || fail=1

SLUG=$(docker compose exec -T db psql -U survey -d survey -tAc \
  "select slug from forms where id=$FID" | tr -d '[:space:]')
check "slug" "$SLUG"; [ -n "$SLUG" ] || fail=1

code=$(curl -s -b "$CJ" -o /dev/null -w '%{http_code}' "$B/forms/$FID/meta" \
  --data-urlencode "title=نظرسنجی رضایت کارکنان (نمونه)" \
  --data-urlencode "description=این فرم نمونه برای بررسی سیستم ساخته شده است." \
  --data-urlencode "thanks=از مشارکت شما سپاسگزاریم." \
  --data-urlencode "status=published")
check "publish" "$code"; [ "$code" = "303" ] || fail=1

# public form must be reachable without a session
code=$(curl -s -o /tmp/pub.html -w '%{http_code}' "$B/f/$SLUG")
check "public form" "$code"; [ "$code" = "200" ] || fail=1
grep -q "چقدر از محیط کار راضی هستید" /tmp/pub.html && check "public render" "ok" || { check "public render" "MISSING"; fail=1; }

Q1=$(docker compose exec -T db psql -U survey -d survey -tAc \
  "select id from questions where form_id=$FID and qtype='radio' order by position limit 1" | tr -d '[:space:]')
Q2=$(docker compose exec -T db psql -U survey -d survey -tAc \
  "select id from questions where form_id=$FID and qtype='checkbox' order by position limit 1" | tr -d '[:space:]')
Q3=$(docker compose exec -T db psql -U survey -d survey -tAc \
  "select id from questions where form_id=$FID and qtype='rating' order by position limit 1" | tr -d '[:space:]')
Q4=$(docker compose exec -T db psql -U survey -d survey -tAc \
  "select id from questions where form_id=$FID and qtype='long_text' order by position limit 1" | tr -d '[:space:]')

code=$(curl -s -o /dev/null -w '%{http_code}' "$B/f/$SLUG" \
  --data-urlencode "q_$Q1=o2" --data-urlencode "q_$Q2=o1" --data-urlencode "q_$Q2=o3" \
  --data-urlencode "q_$Q3=4" --data-urlencode "q_$Q4=لطفاً جلسات ماهانه بازخورد برگزار شود." \
  --data-urlencode "q_$BASE_QID=o1")
check "submit answer" "$code"; [ "$code" = "303" ] || fail=1

rows=$(docker compose exec -T db psql -U survey -d survey -tAc \
  "select count(*) from responses where form_id=$FID" | tr -d '[:space:]')
check "saved responses" "$rows"; [ "$rows" = "1" ] || fail=1

code=$(curl -s -b "$CJ" -o /tmp/res.html -w '%{http_code}' "$B/forms/$FID/results")
check "results page" "$code"; [ "$code" = "200" ] || fail=1
grep -q "لطفاً جلسات ماهانه" /tmp/res.html && check "results content" "ok" || { check "results content" "MISSING"; fail=1; }

code=$(curl -s -b "$CJ" -o /tmp/res.csv -w '%{http_code}' "$B/forms/$FID/export.csv")
check "csv export" "$code"; [ "$code" = "200" ] || fail=1
head -2 /tmp/res.csv

# unanswered required question must be rejected
code=$(curl -s -o /dev/null -w '%{http_code}' "$B/f/$SLUG" --data-urlencode "q_$Q2=o1")
check "required validation" "$code"; [ "$code" = "400" ] || fail=1

echo "-----------------------------------------"
if [ "$fail" = "0" ]; then echo "ALL CHECKS PASSED (form id=$FID, slug=$SLUG)"; else echo "SOME CHECKS FAILED"; fi
exit "$fail"
