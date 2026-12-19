// History page: render stored epochs in local time, and delete a run.
(() => {
  for (const el of document.querySelectorAll("time[data-epoch]")) {
    const seconds = Number(el.dataset.epoch);
    if (!Number.isFinite(seconds) || seconds <= 0) { el.textContent = "—"; continue; }
    const when = new Date(seconds * 1000);
    el.dateTime = when.toISOString();
    el.textContent = when.toLocaleString(undefined, {
      year: "numeric", month: "short", day: "2-digit", hour: "2-digit", minute: "2-digit",
    });
  }

  // Run again: hand the original uploads and settings to the tool page. The
  // files are not re-uploaded - a staged: token points at the earlier job.
  document.addEventListener("click", (event) => {
    const button = event.target.closest(".run-again");
    if (!button) return;
    const files = JSON.parse(button.dataset.files || "[]");
    const items = files.map((f) => ({
      name: f.name, size: f.size, token: `staged:${button.dataset.job}/${f.name}`,
    }));
    U.carry(items, button.dataset.url, JSON.parse(button.dataset.params || "{}"));
  });

  // Deleting is irreversible, so name the run in the confirm rather than
  // asking "are you sure?" about nothing in particular.
  document.addEventListener("click", async (event) => {
    const button = event.target.closest(".run-delete");
    if (!button) return;
    // The button appears on a history row and on a run's own page.
    const row = button.closest("tr");
    // Named on the row, not read by column position, which shifts.
    const tool = row ? row.dataset.tool : document.querySelector("h1").textContent.trim();
    const when = (row || document).querySelector("time").textContent.trim();
    if (!confirm(`Delete the ${tool} run from ${when}?\n\nIts inputs, outputs and record are removed. This cannot be undone.`)) return;

    button.disabled = true;
    try {
      const res = await U.apiFetch(`/api/jobs/${button.dataset.job}`, {
        method: "DELETE",
        headers: { "X-CSRFToken": getCookie("csrftoken") },
      });
      if (!res.ok) throw new Error(`${res.status}`);
      if (button.dataset.after) { location.href = button.dataset.after; return; }
      row.remove();
    } catch (err) {
      button.disabled = false;
      if (err.login) {
        // The page cannot show a link in an alert, so put it where the button was.
        const note = document.createElement("span");
        U.showSignedOut(note, err.login);
        button.after(" ", note);
      } else {
        alert(`Could not delete that run (${err.message}).`);
      }
    }
  });

  function getCookie(name) {
    return document.cookie.split("; ").find((c) => c.startsWith(name + "="))?.split("=")[1] ?? "";
  }
})();
