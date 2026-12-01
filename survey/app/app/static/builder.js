/* Builder drag and drop: move existing cards, or drop a palette item in place.
   Native HTML5 drag events only, so the panel keeps working offline. */
(function () {
  "use strict";

  var list = document.getElementById("qList");
  if (!list) return;
  var formId = list.getAttribute("data-form");
  var reorderForm = document.getElementById("reorderForm");
  var orderInput = document.getElementById("reorderOrder");
  var dragging = null;
  var marker = document.createElement("div");
  marker.className = "drop-line";
  marker.setAttribute("aria-hidden", "true");
  var DEFAULT_OPTIONS = "گزینهٔ ۱\nگزینهٔ ۲\nگزینهٔ ۳";

  function cards() {
    return Array.prototype.slice.call(list.querySelectorAll("article.question"));
  }

  function ids() {
    return cards().map(function (card) {
      return card.getAttribute("data-qid");
    });
  }

  function insertionIndex(clientY) {
    var items = cards();
    for (var i = 0; i < items.length; i += 1) {
      var box = items[i].getBoundingClientRect();
      if (clientY < box.top + box.height / 2) return i;
    }
    return items.length;
  }

  function placeMarker(index) {
    var items = cards();
    if (marker.parentNode) marker.parentNode.removeChild(marker);
    if (!items.length || index >= items.length) list.appendChild(marker);
    else list.insertBefore(marker, items[index]);
  }

  function clearMarker() {
    if (marker.parentNode) marker.parentNode.removeChild(marker);
  }

  function addQuestion(preset, index) {
    var form = document.createElement("form");
    form.method = "post";
    form.action = "/forms/" + formId + "/questions";
    function field(name, value) {
      var input = document.createElement("input");
      input.type = "hidden";
      input.name = name;
      input.value = value;
      form.appendChild(input);
    }
    field("qtype", preset.qtype || "short_text");
    field("title", preset.title || "سؤال بدون عنوان");
    field("position", String(index + 1));
    if (preset.pattern) field("pattern", preset.pattern);
    if (preset.options) field("options", preset.options);
    document.body.appendChild(form);
    form.submit();
  }

  cards().forEach(function (card) {
    var handle = card.querySelector(".drag-handle");
    if (!handle) return;
    handle.addEventListener("mousedown", function () {
      card.setAttribute("draggable", "true");
    });
    handle.addEventListener("touchstart", function () {
      card.setAttribute("draggable", "true");
    }, { passive: true });
    card.addEventListener("dragstart", function (event) {
      dragging = { kind: "move", id: card.getAttribute("data-qid") };
      card.classList.add("is-dragging");
      if (event.dataTransfer) {
        event.dataTransfer.effectAllowed = "move";
        event.dataTransfer.setData("text/plain", "q:" + dragging.id);
      }
    });
    card.addEventListener("dragend", function () {
      card.classList.remove("is-dragging");
      card.removeAttribute("draggable");
      dragging = null;
      clearMarker();
    });
  });

  Array.prototype.slice.call(document.querySelectorAll(".palette-item")).forEach(function (item) {
    var type = item.getAttribute("data-qtype");
    var preset = {
      qtype: type,
      title: item.getAttribute("data-title"),
      pattern: item.getAttribute("data-pattern") || "",
      options: ["radio", "checkbox", "select", "ranking"].indexOf(type) >= 0 ? DEFAULT_OPTIONS : ""
    };
    item.addEventListener("dragstart", function (event) {
      dragging = { kind: "new", preset: preset };
      item.classList.add("is-dragging");
      if (event.dataTransfer) {
        event.dataTransfer.effectAllowed = "copy";
        event.dataTransfer.setData("text/plain", "new:" + type);
      }
    });
    item.addEventListener("dragend", function () {
      item.classList.remove("is-dragging");
      dragging = null;
      clearMarker();
    });
    // Touch devices cannot drag: a tap appends the question instead.
    item.addEventListener("click", function () {
      addQuestion(preset, cards().length);
    });
  });

  list.addEventListener("dragover", function (event) {
    if (!dragging) return;
    event.preventDefault();
    if (event.dataTransfer) {
      event.dataTransfer.dropEffect = dragging.kind === "move" ? "move" : "copy";
    }
    placeMarker(insertionIndex(event.clientY));
  });

  list.addEventListener("dragleave", function (event) {
    if (event.target === list) clearMarker();
  });

  // Cards start folded; open the one a postback points at.
  function focusQuestion(id, flash) {
    var card = list.querySelector('[data-qid="' + id + '"]');
    if (!card) return;
    var box = card.querySelector("details");
    if (box) box.open = true;
    if (flash) {
      card.classList.add("is-new");
      window.setTimeout(function () {
        card.classList.remove("is-new");
      }, 2600);
    }
    card.scrollIntoView({ block: "center" });
  }

  // A create postback lands here with ?new=<id>; saving lands on #q<id>.
  function focusNewQuestion() {
    var params = new URLSearchParams(window.location.search);
    var newId = params.get("new");
    if (newId) {
      focusQuestion(newId, true);
      if (window.history && window.history.replaceState) {
        window.history.replaceState({}, "", window.location.pathname);
      }
      return;
    }
    var match = (window.location.hash || "").match(/^#q(\d+)$/);
    if (match) focusQuestion(match[1], false);
  }

  list.addEventListener("drop", function (event) {
    if (!dragging) return;
    event.preventDefault();
    var index = insertionIndex(event.clientY);
    var action = dragging;
    dragging = null;
    clearMarker();
    if (action.kind === "new") {
      addQuestion(action.preset, index);
      return;
    }
    var current = ids();
    var from = current.indexOf(action.id);
    if (from < 0) return;
    var next = current.slice();
    next.splice(from, 1);
    var target = index > from ? index - 1 : index;
    next.splice(target, 0, action.id);
    if (next.join(",") === current.join(",")) return;
    if (!reorderForm || !orderInput) return;
    orderInput.value = next.join(",");
    reorderForm.submit();
  });

  focusNewQuestion();
})();
