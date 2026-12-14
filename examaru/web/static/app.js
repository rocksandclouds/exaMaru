// exaMaru – keyboard shortcuts and small UI helpers. No dependencies.
(function () {
  "use strict";

  function isTyping(el) {
    if (!el) return false;
    var tag = el.tagName;
    if (tag === "TEXTAREA" || tag === "SELECT") return true;
    if (tag === "INPUT") {
      var t = (el.type || "").toLowerCase();
      return ["checkbox", "radio", "submit", "button"].indexOf(t) === -1;
    }
    return el.isContentEditable;
  }

  function missingChoice(form) {
    if (form.dataset.requireChoice) return !form.querySelector("input[name=opt]:checked");
    if (form.dataset.requireOrder) return !form.querySelector(".dd-answer .dd-item");
    return false;
  }

  function submitForm(form) {
    if (!form || form.dataset.submitting) return;
    if (missingChoice(form)) {
      flashHint(form);
      return;
    }
    form.dataset.submitting = "1";
    if (form.requestSubmit) form.requestSubmit(); else form.submit();
  }

  function flashHint(form) {
    var hint = form.querySelector(".hint") || form.querySelector(".options");
    if (!hint) return;
    hint.animate && hint.animate([{ transform: "translateX(0)" }, { transform: "translateX(-6px)" },
      { transform: "translateX(6px)" }, { transform: "translateX(0)" }], { duration: 250 });
  }

  function updateChooseHint() {
    var hint = document.querySelector(".hint[data-choose]");
    if (!hint) return;
    var need = parseInt(hint.dataset.choose, 10);
    var have = document.querySelectorAll("input[name=opt]:checked").length;
    hint.textContent = "Wähle genau " + need + " Antworten (" + have + " gewählt).";
    hint.classList.toggle("too-many", have > need);
  }

  document.addEventListener("change", function (e) {
    if (e.target && e.target.name === "opt") updateChooseHint();
  });

  // Prevent double submits on slow connections.
  document.addEventListener("submit", function (e) {
    var form = e.target;
    if (missingChoice(form)) {
      e.preventDefault();
      flashHint(form);
      return;
    }
    if (form.method.toLowerCase() === "post") {
      setTimeout(function () {
        form.querySelectorAll("button[type=submit], button:not([type])").forEach(function (b) { b.disabled = true; });
      }, 0);
    }
  });

  // ---------------------------------------------------------- ordering (drag & drop)
  var dd = null;

  function setupOrdering(root) {
    var form = root.closest("form");
    var pool = root.querySelector(".dd-pool");
    var answer = root.querySelector(".dd-answer");
    var inputs = form.querySelector(".dd-inputs");
    var steps = parseInt(root.dataset.steps, 10) || 0;
    var hint = form.querySelector("[data-dd-hint]");
    var hintText = hint ? hint.innerHTML : "";
    var dragged = null;

    function sync() {
      inputs.innerHTML = "";
      var items = answer.querySelectorAll(".dd-item");
      items.forEach(function (it) {
        var inp = document.createElement("input");
        inp.type = "hidden"; inp.name = "opt"; inp.value = it.dataset.letter;
        inputs.appendChild(inp);
      });
      answer.classList.toggle("over-limit", steps > 0 && items.length > steps);
      if (hint && steps) {
        hint.innerHTML = items.length + " von " + steps + " Schritten gewählt. " + hintText;
      }
    }

    // Pool keeps its original (shuffled) order when items go back.
    function returnToPool(it) {
      var key = parseInt(it.dataset.key, 10);
      var after = null;
      pool.querySelectorAll(".dd-item").forEach(function (o) {
        if (!after && parseInt(o.dataset.key, 10) > key) after = o;
      });
      pool.insertBefore(it, after);
    }

    function toggle(it) {
      if (it.parentNode === answer) returnToPool(it); else answer.appendChild(it);
      sync();
    }

    root.addEventListener("click", function (e) {
      var it = e.target.closest(".dd-item");
      if (!it) return;
      var btn = e.target.closest("button");
      if (btn) {
        if (btn.classList.contains("dd-up") && it.previousElementSibling) answer.insertBefore(it, it.previousElementSibling);
        if (btn.classList.contains("dd-down") && it.nextElementSibling) answer.insertBefore(it.nextElementSibling, it);
        sync();
        return;
      }
      toggle(it);
    });

    root.addEventListener("keydown", function (e) {
      var it = e.target.closest && e.target.closest(".dd-item");
      if (!it || (e.key !== " " && e.key !== "Enter")) return;
      if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) return;
      if (e.key === " ") { e.preventDefault(); toggle(it); it.focus(); }
    });

    root.addEventListener("dragstart", function (e) {
      var it = e.target.closest(".dd-item");
      if (!it) return;
      dragged = it;
      it.classList.add("dragging");
      e.dataTransfer.effectAllowed = "move";
      try { e.dataTransfer.setData("text/plain", it.dataset.letter); } catch (err) { /* IE */ }
    });
    root.addEventListener("dragend", function () {
      if (dragged) dragged.classList.remove("dragging");
      dragged = null;
      root.querySelectorAll(".drag-over").forEach(function (l) { l.classList.remove("drag-over"); });
      sync();
    });
    [pool, answer].forEach(function (list) {
      list.addEventListener("dragover", function (e) {
        if (!dragged) return;
        e.preventDefault();
        list.classList.add("drag-over");
        if (list === answer) {
          var after = null;
          answer.querySelectorAll(".dd-item:not(.dragging)").forEach(function (o) {
            var box = o.getBoundingClientRect();
            if (!after && e.clientY < box.top + box.height / 2) after = o;
          });
          if (dragged.nextElementSibling !== after || dragged.parentNode !== answer) answer.insertBefore(dragged, after);
        }
      });
      list.addEventListener("dragleave", function (e) {
        if (!list.contains(e.relatedTarget)) list.classList.remove("drag-over");
      });
      list.addEventListener("drop", function (e) {
        e.preventDefault();
        list.classList.remove("drag-over");
        if (dragged && list === pool && dragged.parentNode !== pool) returnToPool(dragged);
        sync();
      });
    });

    sync();
    return {
      onKey: function (e) {
        if (/^[1-9]$/.test(e.key)) {
          var it = root.querySelector(".dd-item[data-key='" + e.key + "']");
          if (it) { e.preventDefault(); toggle(it); return true; }
        }
        if (e.key === "Backspace") {
          var items = answer.querySelectorAll(".dd-item");
          if (items.length) { e.preventDefault(); returnToPool(items[items.length - 1]); sync(); }
          return true;
        }
        return false;
      }
    };
  }

  document.addEventListener("keydown", function (e) {
    var el = document.activeElement;
    // Flashcard answer field: Ctrl/Cmd+Enter reveals, Esc leaves the field.
    if (el && el.tagName === "TEXTAREA" && el.form && el.form.dataset.key === "enter") {
      if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); submitForm(el.form); }
      else if (e.key === "Escape") el.blur();
      return;
    }
    if (e.ctrlKey || e.metaKey || e.altKey || isTyping(el)) return;
    var key = e.key;
    if (dd && dd.onKey(e)) return;
    if (key === "Enter") {
      var active = document.activeElement;
      // Let a focused button/link do its own thing.
      if (active && (active.tagName === "BUTTON" || active.tagName === "A") && !active.closest("form[data-key=enter]")) return;
      var form = document.querySelector("form[data-key=enter]");
      if (form) { e.preventDefault(); submitForm(form); }
      return;
    }
    if (key.length !== 1) return;
    var upper = key.toUpperCase();
    var opt = document.querySelector("input[data-letter='" + upper + "']");
    if (opt) {
      e.preventDefault();
      if (opt.type === "radio") opt.checked = true; else opt.checked = !opt.checked;
      opt.dispatchEvent(new Event("change", { bubbles: true }));
      opt.focus({ preventScroll: true });
      return;
    }
    var target = document.querySelector("form[data-key='" + upper.toLowerCase() + "']");
    if (target) { e.preventDefault(); submitForm(target); }
  });

  // Import form: suggest exam code and partial flag from the file name.
  document.addEventListener("DOMContentLoaded", function () {
    var file = document.getElementById("import-file");
    var exam = document.getElementById("import-exam");
    if (file && exam) {
      file.addEventListener("change", function () {
        var f = file.files && file.files[0];
        if (!f) return;
        fetch("/admin/imports-guess?filename=" + encodeURIComponent(f.name), { credentials: "same-origin" })
          .then(function (r) { return r.ok ? r.json() : null; })
          .then(function (d) {
            if (!d) return;
            if (!exam.value) exam.placeholder = d.exam_code ? "erkannt: " + d.exam_code : exam.placeholder;
          }).catch(function () {});
      });
    }
    updateChooseHint();
    var ddRoot = document.querySelector("form .dd[data-steps]");
    if (ddRoot) dd = setupOrdering(ddRoot);
    // Auto-refresh while the image fetcher runs.
    var running = document.querySelector("[data-autorefresh]");
    if (running) setTimeout(function () { location.reload(); }, parseInt(running.dataset.autorefresh, 10) || 5000);
  });
})();
