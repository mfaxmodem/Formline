(function () {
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
      var checked = Array.prototype.filter
        .call(nodes, function (n) { return n.checked; })[0];
      return checked ? [checked.dataset.label || checked.value] : [];
    }
    var text = (first.value || "").trim();
    return text ? [text] : [];
  }

  function apply() {
    var blocks = document.querySelectorAll("[data-logic-qid]");
    Array.prototype.forEach.call(blocks, function (block) {
      var qid = block.dataset.logicQid;
      var op = block.dataset.logicOp || "answered";
      var expected = block.dataset.logicValue || "";
      var values = valuesOf(qid);
      var visible;
      if (op === "answered") visible = values.length > 0;
      else if (op === "not_answered") visible = values.length === 0;
      else visible = values.indexOf(expected) !== -1;

      block.hidden = !visible;
      Array.prototype.forEach.call(
        block.querySelectorAll("input, select, textarea"),
        function (field) {
          field.disabled = !visible;
          if (!visible) {
            if (field.type === "radio" || field.type === "checkbox") field.checked = false;
            else field.value = "";
          }
        }
      );
    });
  }

  document.addEventListener("change", apply);
  document.addEventListener("input", apply);
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", apply);
  } else {
    apply();
  }
})();
