(function () {
  const desk = document.querySelector(".cp-wh-desk");
  if (!desk) return;

  let requestId = 0;

  function markSelected(key) {
    desk.querySelectorAll("tr.cp-wh-pick").forEach(function (row) {
      const on = row.dataset.rowKey === key;
      row.classList.toggle("is-selected", on);
      row.setAttribute("aria-selected", on ? "true" : "false");
    });
  }

  function applyFetched(doc) {
    const nextWrap = doc.querySelector(".cp-wh-detail-wrap");
    const current = desk.querySelector(".cp-wh-detail-wrap");
    if (!nextWrap || !current) return false;
    current.replaceWith(document.importNode(nextWrap, true));
    const selected = doc.querySelector("tr.cp-wh-pick.is-selected");
    markSelected(selected ? selected.dataset.rowKey || "" : "");
    desk.classList.toggle(
      "is-detail-open",
      Boolean(doc.querySelector(".cp-wh-desk.is-detail-open"))
    );
    return true;
  }

  function sameSelection(el) {
    const row = el.closest("tr.cp-wh-pick");
    if (row && !row.classList.contains("is-selected")) return false;
    const target = new URL(el.dataset.selectUrl || "", window.location.href);
    const current = new URL(window.location.href);
    return (
      target.searchParams.get("sel_sku") === current.searchParams.get("sel_sku") &&
      target.searchParams.get("sel_wh") === current.searchParams.get("sel_wh") &&
      target.searchParams.get("sel_line") === current.searchParams.get("sel_line") &&
      (target.searchParams.get("view") || "products") ===
        (current.searchParams.get("view") || "products") &&
      current.searchParams.get("detail") === "1"
    );
  }

  async function selectEl(el, push) {
    const url = el.dataset.selectUrl;
    if (!url) return;
    if (sameSelection(el)) {
      desk.classList.add("is-detail-open");
      if (push && new URL(url, window.location.href).search !== window.location.search) {
        history.pushState({ cpWh: true }, "", url);
      }
      return;
    }
    const token = ++requestId;
    const article = desk.querySelector(".cp-wh-detail");
    if (article) article.setAttribute("aria-busy", "true");
    try {
      const response = await fetch(url, {
        headers: { "X-Requested-With": "XMLHttpRequest" },
        credentials: "same-origin",
      });
      if (!response.ok) throw new Error("desk-select");
      const html = await response.text();
      if (token !== requestId) return;
      const doc = new DOMParser().parseFromString(html, "text/html");
      if (!applyFetched(doc)) throw new Error("desk-parse");
      if (push) history.pushState({ cpWh: true }, "", url);
    } catch (err) {
      window.location.assign(url);
    }
  }

  desk.addEventListener("click", function (event) {
    const selectable = event.target.closest("[data-select-url]");
    if (!selectable || !desk.contains(selectable)) return;
    const link = event.target.closest("a, button, input, select, textarea, label");
    if (link && link !== selectable) return;
    if (selectable.tagName === "A") event.preventDefault();
    selectEl(selectable, true);
  });

  desk.addEventListener("keydown", function (event) {
    if (event.key !== "Enter" && event.key !== " ") return;
    const row = event.target.closest("tr.cp-wh-pick");
    if (!row || event.target !== row) return;
    event.preventDefault();
    selectEl(row, true);
  });

  window.addEventListener("popstate", function () {
    const url = window.location.pathname + window.location.search;
    const token = ++requestId;
    fetch(url, {
      headers: { "X-Requested-With": "XMLHttpRequest" },
      credentials: "same-origin",
    })
      .then(function (response) {
        if (!response.ok) throw new Error("desk-pop");
        return response.text();
      })
      .then(function (html) {
        if (token !== requestId) return;
        const doc = new DOMParser().parseFromString(html, "text/html");
        if (!applyFetched(doc)) throw new Error("desk-parse");
      })
      .catch(function () {
        window.location.reload();
      });
  });
})();
