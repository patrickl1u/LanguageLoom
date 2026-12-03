/* Persisted progress only: one bounded, read-only request at a time. */
(() => {
  const root = document.querySelector("[data-audio-refresh-root]");
  if (!root) return;
  const status = root.querySelector("[data-audio-refresh-status]");
  const url = new URL(root.dataset.audioRefreshUrl, window.location.href);
  if (url.origin !== window.location.origin) return;
  const deadline = Date.now() + 15 * 60 * 1000;
  let timer = null;
  let controller = null;
  let stopped = false;
  let failures = 0;
  let requests = 0;

  const stop = (message) => {
    stopped = true;
    window.clearTimeout(timer);
    controller?.abort();
    if (message) status.textContent = message;
  };
  window.addEventListener("pagehide", () => stop());

  const cell = (row, lines) => {
    const td = document.createElement("td");
    lines.forEach((line, index) => {
      if (index) td.appendChild(document.createElement("br"));
      td.appendChild(document.createTextNode(String(line)));
    });
    row.appendChild(td);
    return td;
  };
  const render = (payload) => {
    if (root.dataset.audioJobId) {
      const job = payload.job;
      if (!job || job.id !== root.dataset.audioJobId) throw new Error("Unexpected job");
      root.querySelectorAll("[data-audio-field]").forEach((field) => {
        field.textContent = String(job[field.dataset.audioField] || "None");
      });
      if (!job.active) stop("This update has settled. Reload this page to check for a later retry.");
      return;
    }
    if (!Array.isArray(payload.jobs) || payload.jobs.length > 25) throw new Error("Invalid page");
    const rows = document.createDocumentFragment();
    for (const job of payload.jobs) {
      const row = document.createElement("tr");
      const link = document.createElement("a");
      link.href = `/admin/audio-refresh/${encodeURIComponent(job.id)}`;
      link.textContent = job.state_label;
      cell(row, []).appendChild(link);
      cell(row, [job.profile_id, `User ${job.app_user_id}`]);
      cell(row, [job.deck_name, job.voice]);
      cell(row, [job.notes]);
      cell(row, [job.clips]);
      cell(row, [job.phase, job.sync, ...(job.reason ? [job.reason] : [])]);
      cell(row, [job.updated_at]);
      rows.appendChild(row);
    }
    if (!payload.jobs.length) {
      const row = document.createElement("tr");
      cell(row, ["No audio updates match these filters."]).colSpan = 7;
      rows.appendChild(row);
    }
    root.querySelector("[data-audio-jobs]").replaceChildren(rows);
    root.querySelector("[data-audio-next]").hidden = !payload.has_next;
  };

  const poll = async () => {
    if (stopped) return;
    if (Date.now() >= deadline || requests >= 180) {
      stop("Automatic refresh paused after 15 minutes. Reload this page to continue.");
      return;
    }
    if (document.hidden) {
      timer = window.setTimeout(poll, 5000);
      return;
    }
    controller = new AbortController();
    const timeout = window.setTimeout(() => controller?.abort(), 8000);
    requests += 1;
    try {
      const response = await fetch(url, {
        method: "GET", credentials: "same-origin", cache: "no-store",
        headers: {Accept: "application/json"}, signal: controller.signal,
      });
      if ([401, 403, 404].includes(response.status)) {
        stop("This progress view is unavailable. Reload the page to reopen it.");
        return;
      }
      if (!response.ok) throw new Error("Progress unavailable");
      const payload = await response.json();
      if (stopped) return;
      render(payload);
      failures = 0;
      if (!stopped) status.textContent = "Progress refreshed. Checking again in 5 seconds.";
    } catch (_error) {
      if (stopped) return;
      failures += 1;
      if (failures >= 3) stop("Automatic refresh paused because progress is unavailable. Reload to try again; work is unaffected.");
      else status.textContent = "Progress is temporarily unavailable. Checking again in 5 seconds; work is unaffected.";
    } finally {
      window.clearTimeout(timeout);
      controller = null;
      if (!stopped) timer = window.setTimeout(poll, 5000);
    }
  };
  timer = window.setTimeout(poll, 5000);
})();
