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

  function submitForm(form) {
    if (!form || form.dataset.submitting) return;
    if (form.dataset.requireChoice && !form.querySelector("input[name=opt]:checked")) {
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
    if (form.dataset.requireChoice && !form.querySelector("input[name=opt]:checked")) {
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

  document.addEventListener("keydown", function (e) {
    if (e.ctrlKey || e.metaKey || e.altKey || isTyping(document.activeElement)) return;
    var key = e.key;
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
    // Auto-refresh while the image fetcher runs.
    var running = document.querySelector("[data-autorefresh]");
    if (running) setTimeout(function () { location.reload(); }, parseInt(running.dataset.autorefresh, 10) || 5000);
  });
})();
