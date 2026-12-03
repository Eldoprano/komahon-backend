// Applied before first paint so the page does not flash the wrong theme.
(function () {
  try { var t = localStorage.getItem("kh-theme"); if (t === "light" || t === "dark") document.documentElement.dataset.theme = t; } catch (e) {}
})();
