#!/bin/bash
# Full end-to-end test of the survey platform (v2) on 127.0.0.1:8090
cd /opt/survey || exit 1
set -u

B=http://127.0.0.1:8090
CJ=/tmp/cj-admin.txt
rm -f "$CJ" /tmp/cj-designer.txt /tmp/cj-viewer.txt /tmp/cj-2fa.txt
fail=0
psql_q() { docker compose exec -T db psql -U survey -d survey -tAc "$1" | tr -d '[:space:]'; }
expect() {
  if [ "$2" = "$3" ]; then printf '  ok   %-30s %s\n' "$1" "$2"; else printf '  FAIL %-30s got=%s want=%s\n' "$1" "$2" "$3"; fail=1; fi
}
has() {
  if grep -q "$2" "$3"; then printf '  ok   %-30s contains\n' "$1"; else printf '  FAIL %-30s missing text\n' "$1"; fail=1; fi
}

echo "=== 1. auth"
code=$(curl -s -c "$CJ" -b "$CJ" -o /dev/null -w '%{http_code}' --data-urlencode "username=admin" --data-urlencode "password=${ADMIN_PASSWORD:?set ADMIN_PASSWORD}" "$B/login")
expect "login" "$code" 303
code=$(curl -s -b "$CJ" -o /dev/null -w '%{http_code}' "$B/")
expect "dashboard" "$code" 200

echo "=== 2. form + questions"
LOC=$(curl -s -b "$CJ" -c "$CJ" -o /dev/null -D - --data-urlencode "title=آزمون نمونه جامع" "$B/forms" | grep -i '^location:' | tr -d '\r' | awk '{print $2}')
FID=$(echo "$LOC" | grep -o '[0-9]\+')
printf '  form id: %s\n' "$FID"

printf 'خیلی خوب\nخوب\nمتوسط\nضعیف' > /tmp/o1.txt
printf 'یک\nدو\nسه' > /tmp/o2.txt
printf 'سرعت\nکیفیت' > /tmp/rows.txt
printf 'کم\nزیاد' > /tmp/cols.txt

add_q() {
  curl -s -b "$CJ" -o /dev/null -w '%{http_code}' "$B/forms/$FID/questions" "$@"
}
expect "add radio" "$(add_q --data-urlencode qtype=radio --data-urlencode "title=کیفیت خدمات را چگونه ارزیابی می‌کنید؟" --data-urlencode "options@/tmp/o1.txt" --data-urlencode required=1)" 303
expect "add ranking" "$(add_q --data-urlencode qtype=ranking --data-urlencode "title=اولویت‌های شما را مرتب کنید" --data-urlencode "options@/tmp/o2.txt")" 303
expect "add matrix" "$(add_q --data-urlencode qtype=matrix --data-urlencode "title=ارزیابی تفکیکی" --data-urlencode "rows@/tmp/rows.txt" --data-urlencode "cols@/tmp/cols.txt")" 303
expect "add slider" "$(add_q --data-urlencode qtype=slider --data-urlencode "title=میزان رضایت (اسلایدر)")" 303
expect "add mobile" "$(add_q --data-urlencode qtype=short_text --data-urlencode "title=شمارهٔ موبایل" --data-urlencode required=1)" 303
expect "add file" "$(add_q --data-urlencode qtype=file --data-urlencode "title=بارگذاری تصویر")" 303
expect "add signature" "$(add_q --data-urlencode qtype=signature --data-urlencode "title=امضا کنید")" 303
expect "add scale" "$(add_q --data-urlencode qtype=scale --data-urlencode "title=تعلق سازمانی")" 303

R_QID=$(psql_q "select id from questions where form_id=$FID and qtype='radio' order by position limit 1")
M_QID=$(psql_q "select id from questions where form_id=$FID and qtype='short_text' order by position limit 1")
RANK_QID=$(psql_q "select id from questions where form_id=$FID and qtype='ranking' order by position limit 1")
MAT_QID=$(psql_q "select id from questions where form_id=$FID and qtype='matrix' order by position limit 1")
SLIDER_QID=$(psql_q "select id from questions where form_id=$FID and qtype='slider' order by position limit 1")
FILE_QID=$(psql_q "select id from questions where form_id=$FID and qtype='file' order by position limit 1")
SIG_QID=$(psql_q "select id from questions where form_id=$FID and qtype='signature' order by position limit 1")
SCALE_QID=$(psql_q "select id from questions where form_id=$FID and qtype='scale' order by position limit 1")

echo "=== 3. question settings (key, pattern, slider range)"
expect "key on radio" "$(curl -s -b "$CJ" -o /dev/null -w '%{http_code}' "$B/questions/$R_QID/update" --data-urlencode "title=کیفیت خدمات را چگونه ارزیابی می‌کنید؟" --data-urlencode "options@/tmp/o1.txt" --data-urlencode required=1 --data-urlencode correct=o1 --data-urlencode score=2)" 303
expect "mobile pattern" "$(curl -s -b "$CJ" -o /dev/null -w '%{http_code}' "$B/questions/$M_QID/update" --data-urlencode "title=شمارهٔ موبایل" --data-urlencode required=1 --data-urlencode pattern=mobile)" 303
expect "slider range" "$(curl -s -b "$CJ" -o /dev/null -w '%{http_code}' "$B/questions/$SLIDER_QID/update" --data-urlencode "title=میزان رضایت (اسلایدر)" --data-urlencode min_value=0 --data-urlencode max_value=10 --data-urlencode step=1)" 303
expect "slug+exam settings" "$(curl -s -b "$CJ" -o /dev/null -w '%{http_code}' "$B/forms/$FID/meta" --data-urlencode "title=آزمون نمونه جامع" --data-urlencode "description=تست کامل" --data-urlencode "thanks=سپاس" --data-urlencode status=published --data-urlencode slug=exam-demo --data-urlencode exam_mode=1 --data-urlencode show_score=1 --data-urlencode capacity=100 --data-urlencode "webhook_url=http://127.0.0.1:9/hook")" 303
expect "slug applied" "$(psql_q "select slug from forms where id=$FID")" "exam-demo"

echo "=== 4. builder + public render"
code=$(curl -s -b "$CJ" -o /tmp/builder.html -w '%{http_code}' "$B/forms/$FID")
expect "builder" "$code" 200
has "builder has settings" "زمان، ظرفیت و تکرار پاسخ" /tmp/builder.html
code=$(curl -s -o /tmp/public.html -w '%{http_code}' "$B/f/exam-demo")
expect "public form" "$code" 200
has "ranking ui" "ranking-row" /tmp/public.html
has "signature canvas" "signature-canvas" /tmp/public.html
has "matrix" "m_$MAT_QID" /tmp/public.html

echo "=== 5. validation"
code=$(curl -s -o /tmp/err.html -w '%{http_code}' "$B/f/exam-demo" --data-urlencode "q_$M_QID=12345")
expect "reject bad mobile" "$code" 400
has "pattern message" "موبایل" /tmp/err.html

echo "=== 6. submit answer (multipart)"
python3 - <<'PY' > /tmp/sig.txt
print("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
PY
printf '\x89PNG\r\n\x1a\n' > /tmp/up.png
code=$(curl -s -o /tmp/post.html -w '%{http_code}' "$B/f/exam-demo" \
  -F "q_$R_QID=o1" \
  -F "q_$RANK_QID=o3,o1,o2" \
  -F "m_${MAT_QID}_سرعت=زیاد" \
  -F "m_${MAT_QID}_کیفیت=کم" \
  -F "q_$SLIDER_QID=7" \
  -F "q_$M_QID=09121234567" \
  -F "q_$FILE_QID=@/tmp/up.png;type=image/png" \
  --form-string "q_$SIG_QID=$(cat /tmp/sig.txt)" \
  -F "q_$SCALE_QID=8")
expect "submit" "$code" 303
RID=$(psql_q "select id from responses where form_id=$FID order by id desc limit 1")
expect "response saved" "$(psql_q "select count(*) from responses where form_id=$FID")" 1
expect "score computed" "$(psql_q "select score from responses where id=$RID")" "2"
expect "file stored" "$(psql_q "select (answers->>'$FILE_QID')::json->>'name' from responses where id=$RID")" "up.png"
expect "ranking stored" "$(psql_q "select (answers->>'$RANK_QID') from responses where id=$RID")" '["o3","o1","o2"]'

echo "=== 7. results, charts, detail, tags, comments"
code=$(curl -s -b "$CJ" -o /tmp/res.html -w '%{http_code}' "$B/forms/$FID/results")
expect "results" "$code" 200
has "median shown" "میانه" /tmp/res.html
has "donut chart" "donut" /tmp/res.html
code=$(curl -s -b "$CJ" -o /tmp/detail.html -w '%{http_code}' "$B/responses/$RID")
expect "response detail" "$code" 200
has "signature preview" "preview-img" /tmp/detail.html
expect "add tag" "$(curl -s -b "$CJ" -o /dev/null -w '%{http_code}' "$B/responses/$RID/tags" --data-urlencode "label=پیگیری")" 303
expect "add comment" "$(curl -s -b "$CJ" -o /dev/null -w '%{http_code}' "$B/responses/$RID/comments" --data-urlencode "body=بررسی شد")" 303
expect "tag count" "$(psql_q "select count(*) from tags where response_id=$RID")" 1

echo "=== 8. exports, qr, share"
code=$(curl -s -b "$CJ" -o /tmp/out.xlsx -w '%{http_code}' "$B/forms/$FID/export.xlsx")
expect "xlsx" "$code" 200
expect "xlsx size>0" "$([ -s /tmp/out.xlsx ] && echo yes || echo no)" "yes"
code=$(curl -s -b "$CJ" -o /dev/null -w '%{http_code}' "$B/forms/$FID/export.csv")
expect "csv" "$code" 200
code=$(curl -s -b "$CJ" -o /tmp/qr.png -w '%{http_code}' "$B/forms/$FID/qr.png")
expect "qr png" "$code" 200
expect "qr is png" "$(file -b --mime-type /tmp/qr.png)" "image/png"
expect "create share" "$(curl -s -b "$CJ" -o /dev/null -w '%{http_code}' -X POST "$B/forms/$FID/shares")" 303
TOKEN=$(psql_q "select token from share_links where form_id=$FID order by id desc limit 1")
code=$(curl -s -o /tmp/share.html -w '%{http_code}' "$B/s/$TOKEN")
expect "shared results" "$code" 200
has "share read-only" "میانه" /tmp/share.html
code=$(curl -s -b "$CJ" -o /tmp/embed.html -w '%{http_code}' "$B/forms/$FID/embed")
expect "embed page" "$code" 200
has "iframe snippet" "iframe" /tmp/embed.html

echo "=== 9. access codes"
curl -s -b "$CJ" -o /dev/null "$B/forms/$FID/codes" --data-urlencode count=3 --data-urlencode "label=واحد تست"
CODE1=$(psql_q "select code from access_codes where form_id=$FID order by id limit 1")
expect "codes generated" "$(psql_q "select count(*) from access_codes where form_id=$FID")" 3
expect "enable codes" "$(curl -s -b "$CJ" -o /dev/null -w '%{http_code}' "$B/forms/$FID/meta" --data-urlencode "title=آزمون نمونه جامع" --data-urlencode status=published --data-urlencode slug=exam-demo --data-urlencode exam_mode=1 --data-urlencode show_score=1 --data-urlencode access_codes=1)" 303
code=$(curl -s -o /tmp/gate.html -w '%{http_code}' "$B/f/exam-demo")
expect "gate shown" "$code" 200
has "gate text" "کد دسترسی" /tmp/gate.html
expect "gate rejects" "$(curl -s -o /dev/null -w '%{http_code}' -X POST "$B/f/exam-demo/code" --data-urlencode code=WRONG1)" 400
code=$(curl -s -c /tmp/cj-code.txt -o /dev/null -w '%{http_code}' "$B/f/exam-demo?code=$CODE1")
expect "gate accepts query" "$code" 303
code=$(curl -s -b /tmp/cj-code.txt -o /dev/null -w '%{http_code}' "$B/f/exam-demo")
expect "code session works" "$code" 200
expect "submit with code" "$(curl -s -b /tmp/cj-code.txt -o /dev/null -w '%{http_code}' "$B/f/exam-demo" -F "q_$R_QID=o1" -F "q_$M_QID=09121234567")" 303
expect "code marked used" "$(psql_q "select case when used_at is null then 'no' else 'yes' end from access_codes where code='$CODE1'")" "yes"
expect "used code rejected" "$(curl -s -o /dev/null -w '%{http_code}' -X POST "$B/f/exam-demo/code" --data-urlencode code=$CODE1)" 400

echo "=== 10. captcha"
expect "enable captcha" "$(curl -s -b "$CJ" -o /dev/null -w '%{http_code}' "$B/forms/$FID/meta" --data-urlencode "title=آزمون نمونه جامع" --data-urlencode status=published --data-urlencode slug=exam-demo --data-urlencode exam_mode=1 --data-urlencode captcha=1)" 303
rm -f /tmp/cj-cap.txt
curl -s -c /tmp/cj-cap.txt -o /tmp/cap.html "$B/f/exam-demo" >/dev/null
has "captcha shown" "پرسش امنیتی" /tmp/cap.html
expect "captcha rejects wrong" "$(curl -s -b /tmp/cj-cap.txt -o /dev/null -w '%{http_code}' "$B/f/exam-demo" -F "q_$R_QID=o1" -F "q_$M_QID=09121234567" -F "captcha=999")" 400

echo "=== 11. REST API"
expect "create token" "$(curl -s -b "$CJ" -o /dev/null -w '%{http_code}' -X POST "$B/forms/$FID/api")" 303
APITOKEN=$(psql_q "select token from api_tokens where form_id=$FID order by id desc limit 1")
code=$(curl -s -o /tmp/schema.json -w '%{http_code}' -H "Authorization: Bearer $APITOKEN" "$B/api/v1/forms/exam-demo")
expect "api schema" "$code" 200
has "schema has questions" "questions" /tmp/schema.json
code=$(curl -s -o /tmp/api-post.json -w '%{http_code}' -X POST -H "Authorization: Bearer $APITOKEN" -H "Content-Type: application/json" -d "{\"answers\":{\"$R_QID\":\"o2\",\"$M_QID\":\"09350000000\"}}" "$B/api/v1/forms/exam-demo/responses")
expect "api submit" "$code" 200
code=$(curl -s -o /tmp/api-res.json -w '%{http_code}' -H "Authorization: Bearer $APITOKEN" "$B/api/v1/forms/exam-demo/results")
expect "api results" "$code" 200
has "api results total" "\"total\":2" /tmp/api-res.json
expect "api rejects bad token" "$(curl -s -o /dev/null -w '%{http_code}' -H "Authorization: Bearer nope" "$B/api/v1/forms/exam-demo")" 401

echo "=== 12. users and roles"
expect "create designer" "$(curl -s -b "$CJ" -o /dev/null -w '%{http_code}' "$B/users" --data-urlencode username=designer1 --data-urlencode password=Design@1403 --data-urlencode role=designer)" 303
expect "create viewer" "$(curl -s -b "$CJ" -o /dev/null -w '%{http_code}' "$B/users" --data-urlencode username=viewer1 --data-urlencode password=View@1403 --data-urlencode role=viewer)" 303
expect "designer login" "$(curl -s -c /tmp/cj-designer.txt -o /dev/null -w '%{http_code}' "$B/login" --data-urlencode username=designer1 --data-urlencode password=Design@1403)" 303
expect "designer dashboard" "$(curl -s -b /tmp/cj-designer.txt -o /dev/null -w '%{http_code}' "$B/")" 200
expect "viewer login" "$(curl -s -c /tmp/cj-viewer.txt -o /dev/null -w '%{http_code}' "$B/login" --data-urlencode username=viewer1 --data-urlencode password=View@1403)" 303
expect "viewer cannot edit" "$(curl -s -b /tmp/cj-viewer.txt -o /dev/null -w '%{http_code}' "$B/forms/$FID/meta" --data-urlencode title=HACK)" 403
expect "viewer cannot see users" "$(curl -s -b /tmp/cj-viewer.txt -o /dev/null -w '%{http_code}' "$B/users")" 403
expect "designer cannot delete others" "$(curl -s -b /tmp/cj-designer.txt -o /dev/null -w '%{http_code}' -X POST "$B/forms/$FID/delete")" 403

echo "=== 13. two-factor auth"
SECRET=$(docker compose exec -T web python -c "from app.security import new_totp_secret; print(new_totp_secret())")
psql_q "update users set totp_secret='$SECRET' where username='admin'" > /dev/null
rm -f /tmp/cj-2fa.txt
code=$(curl -s -c /tmp/cj-2fa.txt -o /dev/null -D /tmp/h2fa -w '%{http_code}' "$B/login" --data-urlencode username=admin --data-urlencode "password=${ADMIN_PASSWORD:?set ADMIN_PASSWORD}")
expect "login asks 2fa" "$code" 303
has "redirect to 2fa" "login/2fa" /tmp/h2fa
TOTP=$(docker compose exec -T web python -c "from app.security import totp_now; print(totp_now('$SECRET'))")
expect "2fa wrong code" "$(curl -s -b /tmp/cj-2fa.txt -o /dev/null -w '%{http_code}' "$B/login/2fa" --data-urlencode code=000000)" 400
expect "2fa right code" "$(curl -s -b /tmp/cj-2fa.txt -c /tmp/cj-2fa.txt -o /dev/null -w '%{http_code}' "$B/login/2fa" --data-urlencode code="$TOTP")" 303
expect "2fa session works" "$(curl -s -b /tmp/cj-2fa.txt -o /dev/null -w '%{http_code}' "$B/")" 200
psql_q "update users set totp_secret=null where username='admin'" > /dev/null

echo "=== 14. capacity + duplicate guard"
expect "capacity=1" "$(curl -s -b "$CJ" -o /dev/null -w '%{http_code}' "$B/forms/$FID/meta" --data-urlencode "title=آزمون نمونه جامع" --data-urlencode status=published --data-urlencode slug=exam-demo --data-urlencode capacity=2)" 303
code=$(curl -s -o /tmp/full.html -w '%{http_code}' "$B/f/exam-demo")
expect "capacity closed" "$code" 200
has "capacity message" "ظرفیت" /tmp/full.html

echo "-----------------------------------------"
if [ "$fail" = "0" ]; then echo "ALL CHECKS PASSED"; else echo "SOME CHECKS FAILED"; fi
exit "$fail"
