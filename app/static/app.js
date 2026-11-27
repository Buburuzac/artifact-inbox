// Small UI helpers. Every action also works as a plain form without JavaScript.
(function () {
  "use strict";
  document.documentElement.classList.add("js");

  document.addEventListener("submit", function (event) {
    var message = event.target.getAttribute("data-confirm");
    if (message && !window.confirm(message)) event.preventDefault();
  });

  // A project picker submits its form as soon as the value changes.
  document.addEventListener("change", function (event) {
    if (event.target.matches("[data-autosubmit]")) event.target.form.submit();
  });

  document.addEventListener("click", function (event) {
    var toggle = event.target.closest("[data-toggle-sidebar]");
    if (toggle) {
      document.getElementById("sidebar").classList.toggle("open");
      document.getElementById("sidebar-backdrop").classList.toggle("open");
      return;
    }
    if (event.target.closest("#sidebar-backdrop")) {
      document.getElementById("sidebar").classList.remove("open");
      event.target.classList.remove("open");
      return;
    }
    var button = event.target.closest("button[data-copy]");
    if (!button) return;
    var source = document.getElementById(button.getAttribute("data-copy"));
    if (!source) return;
    var text = source.textContent.trim();
    var label = button.querySelector(".label") || button;
    var initial = button.getAttribute("data-label");
    function fallback() {
      var area = document.createElement("textarea");
      area.value = text; area.style.position = "fixed"; area.style.opacity = "0";
      document.body.appendChild(area); area.select();
      var ok = document.execCommand("copy"); area.remove();
      if (!ok) throw new Error("copy failed");
    }
    var done = function () { label.textContent = button.getAttribute("data-ok"); };
    var fail = function () { label.textContent = button.getAttribute("data-fail"); };
    var run = navigator.clipboard && navigator.clipboard.writeText
      ? navigator.clipboard.writeText(text).catch(function () { fallback(); })
      : Promise.resolve().then(fallback);
    run.then(done, fail);
    setTimeout(function () { label.textContent = initial; }, 2500);
  });
})();
