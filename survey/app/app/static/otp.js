/* Six-box one-time-code input: moves focus as digits are typed, distributes a
   pasted or auto-filled code, and submits as soon as all boxes are filled. */
(function () {
  "use strict";

  var FA = "۰۱۲۳۴۵۶۷۸۹";

  function toEnDigits(text) {
    return String(text || "")
      .replace(/[۰-۹]/g, function (ch) { return String(FA.indexOf(ch)); })
      .replace(/[٠-٩]/g, function (ch) { return String("٠١٢٣٤٥٦٧٨٩".indexOf(ch)); })
      .replace(/\D/g, "");
  }

  function init() {
    var wrap = document.querySelector("[data-otp]");
    if (!wrap) return;
    var inputs = Array.prototype.slice.call(wrap.querySelectorAll(".otp-box"));
    var hidden = document.getElementById("otpValue");
    var form = wrap.closest("form");
    if (!inputs.length || !hidden || !form) return;
    var length = inputs.length;
    var submitting = false;

    function sync(allowSubmit) {
      var code = inputs.map(function (el) { return el.value; }).join("");
      hidden.value = code;
      inputs.forEach(function (el) {
        el.classList.toggle("is-filled", Boolean(el.value));
        el.removeAttribute("aria-invalid");
      });
      if (code.length === length && allowSubmit && !submitting) {
        submitting = true;
        if (form.requestSubmit) form.requestSubmit();
        else form.submit();
      }
    }

    function distribute(text, startIndex) {
      var digits = toEnDigits(text);
      var index = startIndex || 0;
      for (var i = 0; i < digits.length && index < length; i += 1) {
        inputs[index].value = digits.charAt(i);
        index += 1;
      }
      var focusIndex = Math.min(index, length - 1);
      inputs[focusIndex].focus();
      sync(index >= length);
    }

    inputs.forEach(function (el, i) {
      el.addEventListener("input", function () {
        var digits = toEnDigits(el.value);
        if (digits.length > 1) {
          distribute(digits, i);
          return;
        }
        el.value = digits.slice(0, 1);
        if (el.value && i < length - 1) inputs[i + 1].focus();
        sync(true);
      });

      el.addEventListener("keydown", function (event) {
        if (event.key === "Backspace" && !el.value && i > 0) {
          event.preventDefault();
          inputs[i - 1].value = "";
          inputs[i - 1].focus();
          sync(false);
        } else if (event.key === "ArrowLeft" && i < length - 1) {
          event.preventDefault();
          inputs[i + 1].focus();
        } else if (event.key === "ArrowRight" && i > 0) {
          event.preventDefault();
          inputs[i - 1].focus();
        }
      });

      el.addEventListener("paste", function (event) {
        event.preventDefault();
        var data = event.clipboardData || window.clipboardData;
        distribute(data ? data.getData("text") : "", i);
      });

      el.addEventListener("focus", function () { el.select(); });
    });

    /* WebOTP (Android Chrome): read the code straight from the SMS. */
    if (window.OTPCredential && navigator.credentials && navigator.credentials.get) {
      var controller = new AbortController();
      var timer = setTimeout(function () { controller.abort(); }, 120000);
      navigator.credentials
        .get({ otp: { transport: ["sms"] }, signal: controller.signal })
        .then(function (credential) {
          clearTimeout(timer);
          if (credential && credential.code) distribute(credential.code, 0);
        })
        .catch(function () { clearTimeout(timer); });
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
