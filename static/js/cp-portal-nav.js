/**
 * Tab-local portal back stack (sessionStorage). Server validates destinations.
 */
(function () {
  var STORAGE_KEY = "cp_portal_nav_stack_v1";
  var MAX_STACK = 40;

  function currentUrl() {
    return window.location.pathname + window.location.search;
  }

  function normalize(url) {
    if (!url) return "";
    try {
      var a = document.createElement("a");
      a.href = url;
      var path = a.pathname || "/";
      var params = new URLSearchParams(a.search || "");
      params.delete("from");
      var q = params.toString();
      return path + (q ? "?" + q : "");
    } catch (e) {
      return "";
    }
  }

  function isFormPath(url) {
    return /\/(new|create|edit|reorder)(\/|$|\?)/.test(url || "");
  }

  function isInternal(url) {
    if (!url || url.charAt(0) !== "/") return false;
    if (url.indexOf("//") === 0) return false;
    return (
      url.indexOf("/erp/") === 0 ||
      url.indexOf("/finance/") === 0 ||
      url.indexOf("/security/") === 0 ||
      url.indexOf("/portal/") === 0 ||
      url.indexOf("/management/") === 0
    );
  }

  function readStack() {
    try {
      var raw = sessionStorage.getItem(STORAGE_KEY);
      var list = raw ? JSON.parse(raw) : [];
      return Array.isArray(list) ? list.map(normalize).filter(isInternal) : [];
    } catch (e) {
      return [];
    }
  }

  function writeStack(list) {
    try {
      sessionStorage.setItem(STORAGE_KEY, JSON.stringify(list.slice(-MAX_STACK)));
    } catch (e) {}
  }

  function navigationType() {
    try {
      var entries = performance.getEntriesByType("navigation");
      if (entries && entries[0] && entries[0].type) return entries[0].type;
    } catch (e) {}
    try {
      if (performance.navigation) {
        if (performance.navigation.type === 1) return "reload";
        if (performance.navigation.type === 2) return "back_forward";
      }
    } catch (e2) {}
    return "navigate";
  }

  function pushCurrent() {
    var cur = normalize(currentUrl());
    if (!isInternal(cur)) return;
    if (/^\/nav\//.test(cur) || /^\/i18n\//.test(cur) || /^\/login/.test(cur)) return;

    var type = navigationType();
    if (type === "reload" || type === "back_forward") return;

    var stack = readStack();
    if (stack.length && stack[stack.length - 1] === cur) return;

    // Successful save lands on a non-form page — drop stale form entries.
    if (!isFormPath(cur)) {
      stack = stack.filter(function (u) {
        return !isFormPath(u);
      });
    }

    // Avoid A/B/A bounce from oscillating two pages: if cur already exists as
    // previous entry, trim back to that point instead of appending.
    var idx = stack.lastIndexOf(cur);
    if (idx >= 0) {
      stack = stack.slice(0, idx + 1);
    } else {
      stack.push(cur);
    }
    writeStack(stack);
  }

  function popCurrent() {
    var cur = normalize(currentUrl());
    var stack = readStack();
    if (stack.length && stack[stack.length - 1] === cur) {
      stack.pop();
      writeStack(stack);
    }
    return stack;
  }

  function previousTarget(fallback) {
    var cur = normalize(currentUrl());
    var stack = popCurrent();
    while (stack.length) {
      var prev = stack.pop();
      if (prev && prev !== cur && isInternal(prev)) {
        writeStack(stack);
        return prev;
      }
    }
    writeStack(stack);
    return fallback || "";
  }

  function buildBackHref(to, fallback) {
    var base = "/nav/back/";
    var params = new URLSearchParams();
    if (to) params.set("to", to);
    if (fallback) params.set("fallback", fallback);
    var q = params.toString();
    return q ? base + "?" + q : base;
  }

  function wireBackLinks() {
    var nodes = document.querySelectorAll("[data-cp-portal-back]");
    if (!nodes.length) return;
    var fallback = "";
    var first = nodes[0];
    if (first && first.getAttribute("data-fallback")) {
      fallback = normalize(first.getAttribute("data-fallback"));
    }
    var fromParam = "";
    try {
      fromParam = normalize(new URLSearchParams(window.location.search).get("from") || "");
    } catch (e) {}

    var stack = readStack();
    var cur = normalize(currentUrl());
    var peek = stack.slice();
    if (peek.length && peek[peek.length - 1] === cur) peek.pop();
    var stacked = "";
    while (peek.length) {
      var cand = peek.pop();
      if (cand && cand !== cur) {
        stacked = cand;
        break;
      }
    }

    var preferred = "";
    if (fromParam && fromParam !== cur) preferred = fromParam;
    else if (stacked) preferred = stacked;
    else preferred = fallback;

    nodes.forEach(function (el) {
      if (!preferred) {
        el.hidden = true;
        el.setAttribute("aria-hidden", "true");
        return;
      }
      el.hidden = false;
      el.removeAttribute("aria-hidden");
      el.setAttribute("href", buildBackHref(preferred, fallback));
      el.addEventListener("click", function (ev) {
        ev.preventDefault();
        // Prefer explicit ``from`` on this page once, then walk the tab stack.
        var cur = normalize(currentUrl());
        var origin = "";
        try {
          origin = normalize(new URLSearchParams(window.location.search).get("from") || "");
        } catch (e2) {}
        var to = "";
        if (origin && origin !== cur) {
          popCurrent();
          to = origin;
        } else {
          to = previousTarget(fallback);
        }
        if (!to) to = fallback || "";
        if (!to) return;
        window.location.assign(buildBackHref(to, fallback));
      });
    });
  }

  function onReady() {
    pushCurrent();
    wireBackLinks();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", onReady);
  } else {
    onReady();
  }
})();
