(function () {
  "use strict";

  /* ---------------------------------------------------------- utilities */

  function valuesOf(qid) {
    var nodes = document.querySelectorAll('[name="q_' + qid + '"]');
    if (!nodes.length) return [];
    var first = nodes[0];
    if (first.type === "checkbox") {
      return Array.prototype.filter
        .call(nodes, function (n) { return n.checked; })
        .map(function (n) { return n.dataset.label || n.value; });
    }
    if (first.type === "radio") {
      var checked = Array.prototype.filter.call(nodes, function (n) { return n.checked; })[0];
      return checked ? [checked.dataset.label || checked.value] : [];
    }
    var text = (first.value || "").trim();
    return text ? [first.dataset.label || text] : [];
  }

  function matrixValues(qid) {
    var out = [];
    document.querySelectorAll('[name^="m_' + qid + '_"]').forEach(function (node) {
      if (node.checked) out.push(node.dataset.label || node.value);
    });
    return out;
  }

  /* ------------------------------------------------- conditional logic */

  function answerOf(qid) {
    var values = [];
    var labels = [];
    var nodes = document.querySelectorAll('[name="q_' + qid + '"]');
    if (!nodes.length) {
      document.querySelectorAll('[name^="m_' + qid + '_"]').forEach(function (node) {
        if (node.checked) {
          values.push(node.value);
          labels.push(node.dataset.label || node.value);
        }
      });
      return { values: values, labels: labels };
    }
    var first = nodes[0];
    if (first.type === "checkbox" || first.type === "radio") {
      Array.prototype.forEach.call(nodes, function (node) {
        if (node.checked) {
          values.push(node.value);
          labels.push(node.dataset.label || node.value);
        }
      });
      return { values: values, labels: labels };
    }
    var text = (first.value || "").trim();
    if (text) {
      values.push(text);
      labels.push(first.dataset.label || text);
    }
    return { values: values, labels: labels };
  }

  function ruleHolds(rule) {
    var data = answerOf(String(rule.qid));
    var present = data.values.length > 0;
    var op = rule.op || "answered";
    if (op === "answered") return present;
    if (op === "not_answered") return !present;
    var target = String(rule.value || "").trim();
    if (!target) return true;
    var matched = data.values.indexOf(target) !== -1 || data.labels.indexOf(target) !== -1;
    if (op === "neq") return !matched;
    if (op === "gt" || op === "lt") {
      var left = parseFloat(data.values[0]);
      var right = parseFloat(target);
      if (isNaN(left) || isNaN(right)) return true;
      return op === "gt" ? left > right : left < right;
    }
    return matched;
  }

  function applyLogic() {
    document.querySelectorAll("[data-logic]").forEach(function (block) {
      var logic;
      try {
        logic = JSON.parse(block.dataset.logic);
      } catch (error) {
        return;
      }
      var rules = Array.isArray(logic.rules) ? logic.rules : logic.qid ? [logic] : [];
      rules = rules.filter(function (rule) { return rule && rule.qid; });
      if (!rules.length) return;

      var results = rules.map(ruleHolds);
      var show = logic.match === "any"
        ? results.indexOf(true) !== -1
        : results.indexOf(false) === -1;

      block.hidden = !show;
      block.querySelectorAll("input, select, textarea").forEach(function (field) {
        field.disabled = show ? field.dataset.quotaFull === "1" : true;
      });
    });
    updateStepper();
  }

  /* ----------------------------------------------------------- stepper */

  var form = document.getElementById("surveyForm");
  var onePage = form && form.dataset.onePage === "1";
  var stepIndex = 0;

  function stepList() {
    return Array.prototype.filter.call(
      document.querySelectorAll(".q-block.step"),
      function (block) { return !block.hidden; }
    );
  }

  function updateStepper() {
    if (!form || !onePage) return;
    var nav = document.getElementById("stepperNav");
    var list = stepList();
    if (!nav) return;

    // A form with a single visible question needs no pager: show the question
    // and the submit button, and keep قبلی/بعدی out of the way.
    if (list.length <= 1) {
      nav.hidden = true;
      var single = document.getElementById("submitBtn");
      list.forEach(function (block) {
        block.classList.remove("step-hidden");
      });
      if (single) single.hidden = false;
      return;
    }

    nav.hidden = false;
    if (stepIndex > list.length - 1) stepIndex = Math.max(0, list.length - 1);

    document.querySelectorAll(".q-block.step").forEach(function (block) {
      block.classList.add("step-hidden");
    });
    list.forEach(function (block, i) {
      block.classList.toggle("step-hidden", i !== stepIndex);
    });

    var info = document.getElementById("stepInfo");
    var prev = document.getElementById("prevStep");
    var next = document.getElementById("nextStep");
    var submit = document.getElementById("submitBtn");
    if (info) info.textContent = (list.length ? stepIndex + 1 : 0) + " / " + list.length;
    if (prev) prev.disabled = stepIndex === 0;
    var last = stepIndex >= list.length - 1;
    if (next) next.hidden = last;
    if (submit) submit.hidden = !last;
  }

  function currentFieldsValid() {
    var list = stepList();
    var block = list[stepIndex];
    if (!block) return true;
    var fields = block.querySelectorAll("input, select, textarea");
    for (var i = 0; i < fields.length; i += 1) {
      if (!fields[i].checkValidity()) {
        fields[i].reportValidity();
        return false;
      }
    }
    return true;
  }

  var nextBtn = document.getElementById("nextStep");
  if (nextBtn) {
    nextBtn.addEventListener("click", function () {
      if (!currentFieldsValid()) return;
      stepIndex += 1;
      updateStepper();
      window.scrollTo({ top: 0, behavior: "smooth" });
    });
  }
  var prevBtn = document.getElementById("prevStep");
  if (prevBtn) {
    prevBtn.addEventListener("click", function () {
      stepIndex = Math.max(0, stepIndex - 1);
      updateStepper();
      window.scrollTo({ top: 0, behavior: "smooth" });
    });
  }

  /* ----------------------------------------------------------- ranking */

  document.querySelectorAll(".ranking").forEach(function (list) {
    function renumber() {
      var hidden = document.querySelector('[name="' + list.dataset.target + '"]');
      var ids = [];
      list.querySelectorAll(".ranking-row").forEach(function (row, index) {
        row.querySelector(".rank-no").textContent = index + 1;
        ids.push(row.dataset.id);
      });
      if (hidden) hidden.value = ids.join(",");
    }

    list.addEventListener("click", function (event) {
      var button = event.target.closest("[data-move]");
      if (!button) return;
      var row = button.closest(".ranking-row");
      if (button.dataset.move === "up" && row.previousElementSibling) {
        list.insertBefore(row, row.previousElementSibling);
      } else if (button.dataset.move === "down" && row.nextElementSibling) {
        list.insertBefore(row.nextElementSibling, row);
      }
      renumber();
    });
    renumber();
  });

  /* ------------------------------------------------------------ slider */

  document.querySelectorAll("input.slider").forEach(function (slider) {
    var output = slider.parentElement.querySelector(".slider-value");
    function show() { if (output) output.textContent = slider.value; }
    slider.addEventListener("input", show);
    show();
  });

  /* --------------------------------------------------------- signature */

  document.querySelectorAll(".signature-canvas").forEach(function (canvas) {
    var ctx = canvas.getContext("2d");
    var drawing = false;
    var last = null;
    var hidden = document.getElementById(canvas.dataset.target);

    ctx.lineWidth = 2;
    ctx.lineCap = "round";
    ctx.strokeStyle = "#1d2333";

    function point(event) {
      var box = canvas.getBoundingClientRect();
      var source = event.touches ? event.touches[0] : event;
      return {
        x: (source.clientX - box.left) * (canvas.width / box.width),
        y: (source.clientY - box.top) * (canvas.height / box.height)
      };
    }

    function start(event) {
      drawing = true;
      last = point(event);
    }

    function move(event) {
      if (!drawing) return;
      event.preventDefault();
      var now = point(event);
      ctx.beginPath();
      ctx.moveTo(last.x, last.y);
      ctx.lineTo(now.x, now.y);
      ctx.stroke();
      last = now;
      if (hidden) hidden.value = canvas.toDataURL("image/png");
    }

    function end() { drawing = false; }

    canvas.addEventListener("mousedown", start);
    canvas.addEventListener("mousemove", move);
    window.addEventListener("mouseup", end);
    canvas.addEventListener("touchstart", start, { passive: true });
    canvas.addEventListener("touchmove", move, { passive: false });
    canvas.addEventListener("touchend", end);

    var clear = document.querySelector('[data-clear="' + canvas.dataset.target + '"]');
    if (clear) {
      clear.addEventListener("click", function () {
        ctx.clearRect(0, 0, canvas.width, canvas.height);
        if (hidden) hidden.value = "";
      });
    }
  });

  /* ------------------------------------------------------------- timer */

  if (form) {
    var minutes = parseInt(form.dataset.duration || "0", 10);
    if (minutes > 0) {
      var box = document.getElementById("timer");
      var label = box ? box.querySelector("span") : null;
      var deadline = Date.now() + minutes * 60000;
      var tick = setInterval(function () {
        var left = deadline - Date.now();
        if (left <= 0) {
          clearInterval(tick);
          form.submit();
          return;
        }
        var totalSeconds = Math.floor(left / 1000);
        var mm = Math.floor(totalSeconds / 60);
        var ss = totalSeconds % 60;
        if (label) {
          label.textContent =
            (mm < 10 ? "0" : "") + mm + ":" + (ss < 10 ? "0" : "") + ss;
        }
      }, 500);
    }
  }

  /* -------------------------------------------------------- copy helper */

  window.copyText = function (id, button) {
    var node = document.getElementById(id);
    if (!node) return;
    var text = node.value !== undefined ? node.value : node.textContent;
    navigator.clipboard.writeText(text.trim()).then(function () {
      var old = button.textContent;
      button.textContent = "کپی شد ✓";
      setTimeout(function () { button.textContent = old; }, 1600);
    });
  };

  /* ------------------------------------------------------- device fingerprint */

  function fnv(str) {
    var h = 2166136261 >>> 0;
    for (var i = 0; i < str.length; i++) {
      h ^= str.charCodeAt(i);
      h = Math.imul(h, 16777619) >>> 0;
    }
    return h.toString(36);
  }

  function deviceFingerprint() {
    var canvas = "";
    try {
      var node = document.createElement("canvas");
      node.width = 240;
      node.height = 60;
      var ctx = node.getContext("2d");
      ctx.textBaseline = "top";
      ctx.font = "16px Arial";
      ctx.fillStyle = "#0f766e";
      ctx.fillRect(0, 0, 110, 22);
      ctx.fillStyle = "#f59e0b";
      ctx.fillText("survey-fp-8z", 3, 3);
      ctx.strokeStyle = "rgba(15,118,110,.65)";
      ctx.beginPath();
      ctx.arc(70, 34, 16, 0, Math.PI * 2);
      ctx.stroke();
      canvas = node.toDataURL();
    } catch (error) {
      canvas = "no-canvas";
    }
    var nav = navigator;
    var locale = "";
    try {
      locale = Intl.DateTimeFormat().resolvedOptions().timeZone || "";
    } catch (error) {}
    return [
      fnv(canvas),
      screen.width, screen.height, screen.colorDepth,
      nav.language, (nav.languages || []).join(","),
      nav.platform, nav.hardwareConcurrency || 0, nav.deviceMemory || 0,
      nav.maxTouchPoints || 0, locale,
    ].join(".");
  }

  function fillFingerprint() {
    var field = document.getElementById("surveyFp");
    if (field) field.value = deviceFingerprint();
  }

  if (form) {
    fillFingerprint();
    form.addEventListener("submit", fillFingerprint);
  }

  /* ------------------------------------------------------- draft autosave */

  if (form && form.dataset.draftKey) {
    var draftKey = "survey-draft:" + form.dataset.draftKey;
    var draftNote = document.getElementById("draftNote");
    var draftReset = document.getElementById("draftReset");
    var saveTimer = null;

    var collectDraft = function () {
      var data = {};
      form.querySelectorAll("[name^='q_'], [name^='m_']").forEach(function (node) {
        if (node.type === "file" || node.type === "hidden") return;
        if (node.type === "radio" || node.type === "checkbox") {
          if (node.checked) data[node.name] = (data[node.name] || []).concat(node.value);
        } else {
          data[node.name] = node.value;
        }
      });
      return data;
    };

    var saveDraft = function () {
      try {
        var data = collectDraft();
        if (Object.keys(data).length) localStorage.setItem(draftKey, JSON.stringify(data));
      } catch (error) {}
    };

    var queueSave = function () {
      clearTimeout(saveTimer);
      saveTimer = setTimeout(saveDraft, 700);
    };

    try {
      var saved = JSON.parse(localStorage.getItem(draftKey) || "null");
      if (saved && draftNote) {
        var touched = false;
        Object.keys(saved).forEach(function (name) {
          var nodes = form.querySelectorAll('[name="' + name + '"]');
          if (!nodes.length) return;
          var value = saved[name];
          if (nodes[0].type === "radio" || nodes[0].type === "checkbox") {
            Array.prototype.forEach.call(nodes, function (node) {
              if (value.indexOf(node.value) !== -1) { node.checked = true; touched = true; }
            });
          } else {
            nodes[0].value = value;
            touched = true;
          }
        });
        if (touched) draftNote.hidden = false;
      }
    } catch (error) {}

    form.addEventListener("input", queueSave);
    form.addEventListener("change", queueSave);
    form.addEventListener("submit", function () {
      try { localStorage.removeItem(draftKey); } catch (error) {}
    });

    if (draftReset) {
      draftReset.addEventListener("click", function () {
        try { localStorage.removeItem(draftKey); } catch (error) {}
        form.reset();
        if (draftNote) draftNote.hidden = true;
        applyLogic();
      });
    }
  }

  /* --------------------------------------------------------------- init */

  document.addEventListener("change", applyLogic);
  document.addEventListener("input", function (event) {
    if (event.target.matches("[data-logic-qid] input, [data-logic-qid] select")) return;
    applyLogic();
  });

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", function () { applyLogic(); });
  } else {
    applyLogic();
  }

  /* A question image whose file is missing must not leave a broken icon. */
  function markMissingMedia() {
    var images = document.querySelectorAll(".q-media-zoom img.q-media");
    for (var i = 0; i < images.length; i++) {
      var image = images[i];
      if (image.complete && image.naturalWidth === 0) {
        image.closest(".q-media-zoom").classList.add("is-missing");
      }
    }
  }
  document.addEventListener("error", function (event) {
    var img = event.target;
    if (!img || !img.classList) return;
    if (!img.classList.contains("q-media")) return;
    var box = img.closest(".q-media-zoom");
    if (box) box.classList.add("is-missing");
  }, true);
  // The image request can fail before this script runs, so check again.
  markMissingMedia();
  window.addEventListener("load", markMissingMedia);

  /* ---------------------------------------------------------- media zoom */

  var overlay = document.getElementById("zoomOverlay");
  var zoomImg = document.getElementById("zoomImage");

  if (overlay && zoomImg) {
    var scale = 1;
    var tx = 0;
    var ty = 0;
    var pinchStart = 0;
    var pinchScale = 1;
    var dragX = 0;
    var dragY = 0;
    var lastTap = 0;

    function render() {
      zoomImg.style.transform =
        "translate(" + tx + "px, " + ty + "px) scale(" + scale + ")";
    }

    function zoomBy(factor) {
      scale = Math.min(6, Math.max(1, scale * factor));
      if (scale === 1) { tx = 0; ty = 0; }
      render();
    }

    function resetZoom() {
      scale = 1;
      tx = 0;
      ty = 0;
      render();
    }

    function openZoom(src) {
      zoomImg.src = src;
      overlay.hidden = false;
      document.body.style.overflow = "hidden";
      resetZoom();
    }

    function closeZoom() {
      overlay.hidden = true;
      document.body.style.overflow = "";
      zoomImg.removeAttribute("src");
    }

    document.addEventListener("click", function (event) {
      var trigger = event.target.closest("[data-zoom-src]");
      if (!trigger) return;
      event.preventDefault();
      openZoom(trigger.getAttribute("data-zoom-src"));
    });

    overlay.addEventListener("click", function (event) {
      if (event.target === overlay) { closeZoom(); return; }
      var button = event.target.closest("button");
      if (!button) return;
      if (button.hasAttribute("data-zoom-in")) zoomBy(1.5);
      else if (button.hasAttribute("data-zoom-out")) zoomBy(1 / 1.5);
      else if (button.hasAttribute("data-zoom-reset")) resetZoom();
      else if (button.hasAttribute("data-zoom-close")) closeZoom();
    });

    document.addEventListener("keydown", function (event) {
      if (overlay.hidden) return;
      if (event.key === "Escape") closeZoom();
      else if (event.key === "+" || event.key === "=") zoomBy(1.5);
      else if (event.key === "-") zoomBy(1 / 1.5);
    });

    function touchDistance(touches) {
      var dx = touches[0].clientX - touches[1].clientX;
      var dy = touches[0].clientY - touches[1].clientY;
      return Math.hypot(dx, dy);
    }

    overlay.addEventListener(
      "touchstart",
      function (event) {
        if (event.touches.length === 2) {
          pinchStart = touchDistance(event.touches);
          pinchScale = scale;
        } else if (event.touches.length === 1 && scale > 1) {
          dragX = event.touches[0].clientX - tx;
          dragY = event.touches[0].clientY - ty;
        }
        var now = Date.now();
        if (now - lastTap < 300) {
          if (scale > 1) resetZoom();
          else { scale = 2.5; render(); }
          lastTap = 0;
        } else {
          lastTap = now;
        }
      },
      { passive: true }
    );

    overlay.addEventListener(
      "touchmove",
      function (event) {
        if (event.touches.length === 2 && pinchStart) {
          event.preventDefault();
          scale = Math.min(6, Math.max(1, pinchScale * (touchDistance(event.touches) / pinchStart)));
          if (scale === 1) { tx = 0; ty = 0; }
          render();
        } else if (event.touches.length === 1 && scale > 1) {
          event.preventDefault();
          tx = event.touches[0].clientX - dragX;
          ty = event.touches[0].clientY - dragY;
          render();
        }
      },
      { passive: false }
    );
  }
})();
