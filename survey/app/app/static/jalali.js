/* Jalali date fields: shows Persian (Jalali) dates in the UI while the form
   still submits ISO Gregorian values (YYYY-MM-DD or YYYY-MM-DDTHH:MM). */
(function () {
  "use strict";

  var FA_DIGITS = "۰۱۲۳۴۵۶۷۸۹";

  function div(a, b) {
    return ~~(a / b);
  }
  function mod(a, b) {
    return a - div(a, b) * b;
  }

  var BREAKS = [-61, 9, 38, 199, 426, 686, 756, 818, 1111, 1181, 1210, 1635, 2060, 2097, 2192, 2262, 2324, 2394, 2456, 3178];

  function jalCal(jy, withoutLeap) {
    var bl = BREAKS.length;
    var gy = jy + 621;
    var leapJ = -14;
    var jp = BREAKS[0];
    var jm, jump, leap, n, i;

    for (i = 1; i < bl; i += 1) {
      jm = BREAKS[i];
      jump = jm - jp;
      if (jy < jm) break;
      leapJ = leapJ + div(jump, 33) * 8 + div(mod(jump, 33), 4);
      jp = jm;
    }
    n = jy - jp;
    leapJ = leapJ + div(n, 33) * 8 + div(mod(n, 33) + 3, 4);
    if (mod(jump, 33) === 4 && jump - n === 4) leapJ += 1;

    var leapG = div(gy, 4) - div((div(gy, 100) + 1) * 3, 4) - 150;
    var march = 20 + leapJ - leapG;

    if (!withoutLeap) {
      if (jump - n < 6) n = n - jump + div(jump + 4, 33) * 33;
      leap = mod(mod(n + 1, 33) - 1, 4);
      if (leap === -1) leap = 4;
    }
    return { leap: leap, gy: gy, march: march };
  }

  function g2d(gy, gm, gd) {
    var d = div((gy + div(gm - 8, 6) + 100100) * 1461, 4) +
      div(153 * mod(gm + 9, 12) + 2, 5) + gd - 34840408;
    d = d - div(div(gy + 100100 + div(gm - 8, 6), 100) * 3, 4) + 752;
    return d;
  }

  function d2g(jdn) {
    var j = 4 * jdn + 139361631;
    j = j + div(div(4 * jdn + 183187720, 146097) * 3, 4) * 4 - 3908;
    var i = div(mod(j, 1461), 4) * 5 + 308;
    var gd = div(mod(i, 153), 5) + 1;
    var gm = mod(div(i, 153), 12) + 1;
    var gy = div(j, 1461) - 100100 + div(8 - gm, 6);
    return { gy: gy, gm: gm, gd: gd };
  }

  function j2d(jy, jm, jd) {
    var r = jalCal(jy, true);
    return g2d(r.gy, 3, r.march) + (jm - 1) * 31 - div(jm, 7) * (jm - 7) + jd - 1;
  }

  function d2j(jdn) {
    var gy = d2g(jdn).gy;
    var jy = gy - 621;
    var r = jalCal(jy, false);
    var jdn1f = g2d(gy, 3, r.march);
    var k = jdn - jdn1f;
    var jm, jd;

    if (k >= 0) {
      if (k <= 185) {
        jm = 1 + div(k, 31);
        jd = mod(k, 31) + 1;
        return { jy: jy, jm: jm, jd: jd };
      }
      k -= 186;
    } else {
      jy -= 1;
      k += 179;
      if (r.leap === 1) k += 1;
    }
    jm = 7 + div(k, 30);
    jd = mod(k, 30) + 1;
    return { jy: jy, jm: jm, jd: jd };
  }

  function isLeapJalali(jy) {
    return jalCal(jy, false).leap === 0;
  }

  function monthLength(jy, jm) {
    if (jm <= 6) return 31;
    if (jm <= 11) return 30;
    return isLeapJalali(jy) ? 30 : 29;
  }

  function toJalali(gy, gm, gd) {
    return d2j(g2d(gy, gm, gd));
  }

  function toGregorian(jy, jm, jd) {
    return d2g(j2d(jy, jm, jd));
  }

  function pad(n) {
    return (n < 10 ? "0" : "") + n;
  }

  function toEnDigits(text) {
    return String(text).replace(/[۰-۹]/g, function (ch) {
      return String(FA_DIGITS.indexOf(ch));
    }).replace(/[٠-٩]/g, function (ch) {
      return String("٠١٢٣٤٥٦٧٨٩".indexOf(ch));
    });
  }

  function toFaDigits(text) {
    return String(text).replace(/[0-9]/g, function (ch) {
      return FA_DIGITS[Number(ch)];
    });
  }

  /* "1405/9/10" or "1405-09-10" (+ optional " 14:30") -> parts, or null. */
  function parseJalali(raw, withTime) {
    var text = toEnDigits(raw || "").trim();
    if (!text) return null;
    var match = text.match(/^(\d{3,4})\s*[\/\-.]\s*(\d{1,2})\s*[\/\-.]\s*(\d{1,2})(?:[\sT]+(\d{1,2}):(\d{1,2}))?$/);
    if (!match) return null;
    var jy = Number(match[1]);
    var jm = Number(match[2]);
    var jd = Number(match[3]);
    var hh = withTime ? Number(match[4] || 0) : 0;
    var mi = withTime ? Number(match[5] || 0) : 0;
    if (jy < 1200 || jy > 1700) return null;
    if (jm < 1 || jm > 12) return null;
    if (jd < 1 || jd > monthLength(jy, jm)) return null;
    if (hh < 0 || hh > 23 || mi < 0 || mi > 59) return null;
    return { jy: jy, jm: jm, jd: jd, hh: hh, mi: mi };
  }

  function isoFromJalali(parts, withTime) {
    var g = toGregorian(parts.jy, parts.jm, parts.jd);
    var iso = g.gy + "-" + pad(g.gm) + "-" + pad(g.gd);
    if (withTime) iso += "T" + pad(parts.hh) + ":" + pad(parts.mi);
    return iso;
  }

  function jalaliTextFromIso(iso, withTime) {
    if (!iso) return "";
    var clean = String(iso).trim().replace(" ", "T");
    var datePart = clean.slice(0, 10).split("-");
    if (datePart.length !== 3) return "";
    var gy = Number(datePart[0]);
    var gm = Number(datePart[1]);
    var gd = Number(datePart[2]);
    if (!gy || !gm || !gd) return "";
    var j = toJalali(gy, gm, gd);
    var text = toFaDigits(j.jy) + "/" + toFaDigits(pad(j.jm)) + "/" + toFaDigits(pad(j.jd));
    if (withTime) {
      var time = clean.slice(11, 16);
      text += " " + toFaDigits(time || "00:00");
    }
    return text;
  }

  function enhance(input) {
    var withTime = input.dataset.jalali === "datetime";
    var hidden = null;
    if (input.dataset.valueId) {
      hidden = document.getElementById(input.dataset.valueId);
    }
    if (!hidden) hidden = input.parentNode.querySelector("input.jalali-value");
    if (!hidden) return;

    input.setAttribute("inputmode", "numeric");
    input.setAttribute("autocomplete", "off");
    input.setAttribute("dir", "rtl");
    input.classList.add("jalali-input");
    if (!input.value && hidden.value) {
      input.value = jalaliTextFromIso(hidden.value, withTime);
    }

    function sync() {
      var value = input.value.trim();
      if (!value) {
        hidden.value = "";
        input.classList.remove("is-invalid");
        input.removeAttribute("aria-invalid");
        input.setCustomValidity("");
        return true;
      }
      var parts = parseJalali(value, withTime);
      if (!parts) {
        hidden.value = "";
        input.classList.add("is-invalid");
        input.setAttribute("aria-invalid", "true");
        input.setCustomValidity("تاریخ را به شکل ۱۴۰۵/۰۹/۱۰ بنویسید");
        return false;
      }
      hidden.value = isoFromJalali(parts, withTime);
      input.classList.remove("is-invalid");
      input.removeAttribute("aria-invalid");
      input.setCustomValidity("");
      return true;
    }

    input.addEventListener("input", sync);
    input.addEventListener("blur", function () {
      if (sync() && input.value.trim()) {
        input.value = jalaliTextFromIso(hidden.value, withTime);
      }
    });
    if (input.form) {
      input.form.addEventListener("submit", function (event) {
        if (!sync() || (input.value.trim() && !hidden.value)) {
          event.preventDefault();
          input.focus();
          input.reportValidity();
        }
      });
    }
    sync();
  }

  function init() {
    document.querySelectorAll("[data-jalali]").forEach(enhance);
  }

  window.Jalali = {
    toJalali: toJalali,
    toGregorian: toGregorian,
    parse: parseJalali,
    isoFromJalali: isoFromJalali,
    textFromIso: jalaliTextFromIso,
    faDigits: toFaDigits,
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
