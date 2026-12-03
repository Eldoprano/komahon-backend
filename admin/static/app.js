// Actions, confirm dialog, theme toggle. No framework.
(function () {
  var csrf = (document.querySelector('meta[name="csrf"]') || {}).content || "";
  var banner = document.getElementById("banner");
  var dlg = document.getElementById("dlg");

  function say(msg, bad) {
    if (!banner) return;
    banner.hidden = false;
    banner.className = "banner" + (bad ? " bad" : "");
    banner.textContent = msg;
  }

  function confirmThen(text, go) {
    if (!dlg || !dlg.showModal) { if (window.confirm(text)) go(); return; }
    document.getElementById("dlg-text").textContent = text;
    dlg.returnValue = "";
    dlg.onclose = function () { if (dlg.returnValue === "yes") go(); };
    dlg.showModal();
  }

  function post(url, body, btn) {
    if (btn) btn.disabled = true;
    say("working on it…");
    return fetch(url, { method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf }, body: JSON.stringify(body) })
      .then(function (r) {
        if (r.status === 401) { location.href = "/login"; throw new Error("login"); }
        return r.json();
      })
      .then(function (j) {
        say(j.msg || "done", !j.ok);
        if (j.ok && j.reload) setTimeout(function () { location.reload(); }, 700);
        else if (btn) btn.disabled = false;
        if (j.ok && j.poll) poll();
      })
      .catch(function (e) { if (e.message !== "login") { say("That did not work (；′⌒`)", true); if (btn) btn.disabled = false; } });
  }

  function poll() {
    fetch("/api/jobs", { credentials: "same-origin" }).then(function (r) { return r.json(); }).then(function (j) {
      var running = false, last = "";
      Object.keys(j).forEach(function (k) {
        if (j[k].state === "running") running = true;
        last = k + ": " + j[k].msg;
      });
      if (last) say(last, false);
      if (running) setTimeout(poll, 2000);
      else if (last) setTimeout(function () { location.reload(); }, 1500);
    });
  }

  document.addEventListener("click", function (ev) {
    var b = ev.target.closest("[data-act]");
    if (!b) return;
    ev.preventDefault();
    var body = {};
    ["name", "pkg", "url"].forEach(function (k) { if (b.dataset[k] !== undefined) body[k] = b.dataset[k]; });
    confirmThen(b.dataset.confirm || "Are you sure?", function () { post(b.dataset.act, body, b); });
  });

  var add = document.getElementById("repo-add");
  if (add) add.addEventListener("submit", function (ev) {
    ev.preventDefault();
    var url = add.elements.url.value.trim();
    if (!url) return;
    confirmThen("Add this repository? Extensions from it can be installed by every reader.\n" + url, function () {
      post("/api/repo/add", { url: url }, add.querySelector("button"));
    });
  });

  var t = document.getElementById("theme");
  if (t) t.addEventListener("click", function () {
    var cur = document.documentElement.dataset.theme ||
      (window.matchMedia && matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark");
    var next = cur === "light" ? "dark" : "light";
    document.documentElement.dataset.theme = next;
    try { localStorage.setItem("kh-theme", next); } catch (e) {}
  });

  // Show the result of a job that is still running after a reload.
  if (banner && document.querySelector("[data-act='/api/ext/updateall']")) {
    fetch("/api/jobs", { credentials: "same-origin" }).then(function (r) { return r.json(); }).then(function (j) {
      if (Object.keys(j).some(function (k) { return j[k].state === "running"; })) poll();
    });
  }
})();
