const journal = document.getElementById("fire-alarm-journal");
const refreshError = document.getElementById("fire-alarm-refresh-error");

if (journal && refreshError) {
  const feedUrl = new URL(journal.dataset.feedUrl, window.location.origin);
  const isFirstPage = feedUrl.searchParams.get("page") === "1";

  async function refreshJournal() {
    try {
      const response = await fetch(feedUrl, {
        redirect: "error",
        cache: "no-store",
        signal: AbortSignal.timeout(8000),
      });
      if (!response.ok) {
        throw new Error("Fire alarm feed unavailable");
      }
      const html = await response.text();
      const updated = new DOMParser().parseFromString(html, "text/html");
      const status = updated.querySelector("[data-feed-status]");
      if (!status) {
        throw new Error("Fire alarm feed response was incomplete");
      }
      journal.querySelector("[data-feed-status]").replaceWith(status);
      if (isFirstPage) {
        journal.querySelector("[data-feed-events]").replaceWith(
          updated.querySelector("[data-feed-events]"),
        );
        const pagination = journal.querySelector("[data-feed-pagination]");
        if (!pagination.contains(document.activeElement)) {
          pagination.replaceWith(updated.querySelector("[data-feed-pagination]"));
        }
      }
      refreshError.hidden = true;
    } catch {
      journal.querySelector("[data-feed-status]").hidden = true;
      refreshError.hidden = false;
    } finally {
      window.setTimeout(refreshJournal, 10000);
    }
  }

  window.setTimeout(refreshJournal, 10000);
}
