const root = document.querySelector("[data-registration-status-root]");

if (root) {
  const statusUrl = root.dataset.registrationStatusUrl;
  const initialState = root.dataset.registrationStatusState || "";
  const fallbackSeconds = Number(root.dataset.registrationStatusPollSeconds || "5");
  let target = root.querySelector("[data-registration-status]");
  if (!target) {
    target = document.createElement("p");
    target.dataset.registrationStatus = "";
    target.setAttribute("role", "status");
    root.appendChild(target);
  }
  let stopped = false;
  let timer = null;
  let controller = null;
  window.addEventListener("pagehide", () => {
    stopped = true;
    window.clearTimeout(timer);
    controller?.abort();
  });

  const describe = (status) => {
    if (status.state === "waiting") {
      return `Waiting for a registration desktop. Queue position: ${status.position}.`;
    }
    if (status.state === "turn_ready") {
      return `A registration desktop is ready for ${status.seconds_remaining} more seconds.`;
    }
    if (status.state === "signing_in") return "AnkiWeb login is in progress.";
    if (status.state === "queued_for_sync") return "Your Anki sync is queued.";
    if (status.state === "syncing") return "Your Anki collection is syncing and provisioning.";
    if (status.state === "ready") return "Your Anki collection is ready.";
    if (status.state === "failed") return status.detail || "Setup needs attention.";
    return status.detail || "Complete the next setup step.";
  };

  const poll = async () => {
    if (stopped) return;
    let nextSeconds = Math.max(1, fallbackSeconds);
    controller = new AbortController();
    const timeout = window.setTimeout(() => controller.abort(), 10000);
    try {
      const response = await fetch(statusUrl, {
        credentials: "same-origin",
        cache: "no-store",
        headers: {Accept: "application/json"},
        signal: controller.signal,
      });
      if (response.status === 401 || response.status === 403) {
        stopped = true;
        target.textContent = "Setup session is unavailable. Reopen setup to continue; in Discord, use /setup for a new link.";
        return;
      }
      if (response.status === 429) {
        const seconds = Number(response.headers.get("Retry-After"));
        nextSeconds = Number.isFinite(seconds) && seconds > 0
          ? Math.min(60, Math.max(nextSeconds, seconds)) : nextSeconds;
        target.textContent = `Setup is busy. Checking again in ${nextSeconds} seconds; your request will not be resubmitted.`;
        return;
      }
      if (!response.ok) throw new Error("Status temporarily unavailable");
      const status = await response.json();
      if (!status || typeof status.state !== "string") throw new Error("Invalid status");
      if (status.state !== initialState) {
        stopped = true;
        window.location.reload();
        return;
      }
      target.textContent = describe(status);
    } catch (_error) {
      if (!stopped) target.textContent = "Reconnecting to setup status. Your queue position will be checked automatically.";
    } finally {
      window.clearTimeout(timeout);
      controller = null;
      if (!stopped) timer = window.setTimeout(poll, nextSeconds * 1000);
    }
  };

  timer = window.setTimeout(poll, Math.max(1, fallbackSeconds) * 1000);
}
