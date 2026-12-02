(function () {
  const desk = document.querySelector(".cp-proc-desk");
  if (!desk) return;
  const detailWrap = desk.querySelector(".cp-proc-detail-wrap");
  if (!detailWrap) return;

  let requestId = 0;

  function markSelected(code) {
    desk.querySelectorAll(".cp-proc-row").forEach(function (row) {
      const on = row.dataset.pr === code;
      row.classList.toggle("is-selected", on);
      row.setAttribute("aria-selected", on ? "true" : "false");
    });
  }

  function applyFetched(doc) {
    const nextArticle = doc.querySelector(".cp-proc-detail");
    const current = detailWrap.querySelector(".cp-proc-detail");
    if (!nextArticle || !current) return false;
    current.replaceWith(document.importNode(nextArticle, true));
    const nextBack = doc.querySelector(".cp-proc-back");
    const back = detailWrap.querySelector(".cp-proc-back");
    if (nextBack && back) back.setAttribute("href", nextBack.getAttribute("href") || "");
    const selected = doc.querySelector(".cp-proc-row.is-selected");
    markSelected(selected ? selected.dataset.pr || "" : "");
    desk.classList.toggle("is-detail-open", Boolean(doc.querySelector(".cp-proc-desk.is-detail-open")));
    return true;
  }

  function sameSelection(row) {
    if (!row.classList.contains("is-selected")) return false;
    const target = new URL(row.dataset.selectUrl || "", window.location.href);
    return target.searchParams.get("pr") === row.dataset.pr;
  }

  async function selectRow(row, push) {
    const url = row.dataset.selectUrl;
    if (!url) return;
    if (sameSelection(row)) {
      desk.classList.add("is-detail-open");
      if (push) {
        const target = new URL(url, window.location.href);
        if (target.search !== window.location.search) {
          history.pushState({ cpProc: true }, "", url);
        }
      }
      return;
    }
    const token = ++requestId;
    const article = detailWrap.querySelector(".cp-proc-detail");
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
      if (push) history.pushState({ cpProc: true }, "", url);
    } catch (err) {
      window.location.assign(url);
    }
  }

  desk.addEventListener("click", function (event) {
    const row = event.target.closest(".cp-proc-row");
    if (!row || !desk.contains(row)) return;
    if (event.target.closest("a, button, input, select, textarea, label")) return;
    selectRow(row, true);
  });

  desk.addEventListener("keydown", function (event) {
    if (event.key !== "Enter" && event.key !== " ") return;
    const row = event.target.closest(".cp-proc-row");
    if (!row || event.target !== row) return;
    event.preventDefault();
    selectRow(row, true);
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
