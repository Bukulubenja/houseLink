// Chat: send without reloading, and fetch new messages every few seconds.
(function () {
  "use strict";
  const log = document.getElementById("chat-log");
  const form = document.getElementById("chat-form");
  if (!log || !form) return;
  const body = form.querySelector("textarea");
  const error = document.getElementById("chat-error");
  const csrf = form.querySelector("input[name=csrfmiddlewaretoken]").value;
  const POLL_MS = 5000;

  const newest = () => {
    const items = log.querySelectorAll("[data-at]");
    return items.length ? items[items.length - 1].dataset.at : new Date(0).toISOString();
  };
  const scrollDown = () => log.lastElementChild && log.lastElementChild.scrollIntoView({ block: "end" });
  const append = (html) => {
    const tpl = document.createElement("template");
    tpl.innerHTML = html.trim();
    const known = new Set([...log.querySelectorAll("[data-at]")].map((li) => li.dataset.at + li.textContent));
    tpl.content.querySelectorAll("li").forEach((li) => {
      if (!known.has(li.dataset.at + li.textContent)) log.appendChild(li);
    });
    scrollDown();
  };
  const showError = (text) => { error.textContent = text; error.hidden = !text; };

  async function poll() {
    if (document.hidden) return;
    try {
      const res = await fetch(log.dataset.poll + "?after=" + encodeURIComponent(newest()), {
        headers: { "X-Requested-With": "fetch" }, credentials: "same-origin",
      });
      if (res.ok) { const html = await res.text(); if (html.trim()) append(html); }
    } catch (e) { /* offline: try again on the next tick */ }
  }

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!body.value.trim()) return;
    const data = new FormData(form);
    form.querySelector("button").disabled = true;
    try {
      const res = await fetch(form.action || location.href, {
        method: "POST", body: data, credentials: "same-origin",
        headers: { "X-Requested-With": "fetch", "X-CSRFToken": csrf },
      });
      const text = await res.text();
      if (res.ok) { append(text); body.value = ""; showError(""); }
      else showError(text || "Couldn't send. Please try again.");
    } catch (e) {
      showError("You seem to be offline. Your message wasn't sent.");
    } finally {
      form.querySelector("button").disabled = false;
      body.focus();
    }
  });
  body.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && window.matchMedia("(min-width: 760px)").matches) {
      event.preventDefault(); form.requestSubmit();
    }
  });

  scrollDown();
  setInterval(poll, POLL_MS);
})();
