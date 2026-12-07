// Share a home: the phone's share sheet when there is one, otherwise copy the link.
(function () {
  "use strict";
  const button = document.querySelector("[data-share-url]");
  if (!button) return;
  const status = document.querySelector(".share__status");
  const canShare = !!navigator.share;
  const canCopy = !!(navigator.clipboard && window.isSecureContext);
  if (!canShare && !canCopy) return;
  button.hidden = false;
  if (!canShare) button.lastChild.textContent = " Copy link";
  button.addEventListener("click", async () => {
    const url = button.dataset.shareUrl;
    try {
      if (canShare) await navigator.share({ title: button.dataset.shareTitle, url });
      else { await navigator.clipboard.writeText(url); status.textContent = "Link copied."; }
    } catch (e) { /* the person closed the share sheet */ }
  });
})();
