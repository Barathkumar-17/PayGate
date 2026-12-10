(function () {
  // Light is the default; dark applies only when the viewer has chosen it with the toggle.
  var t = null;
  try { t = localStorage.getItem("paygate-theme"); } catch (e) { /* storage unavailable */ }
  document.documentElement.dataset.theme = t === "dark" ? "dark" : "light";
})();
