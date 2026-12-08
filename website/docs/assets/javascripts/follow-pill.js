/* Dismiss for the floating "Stay connected" pill (partials/follow-pill.html).
 * The pill lives outside Material's instant-navigation container, so one
 * delegated listener covers every page. Dismissal is stored for 7 days; the
 * inline guard in the partial applies it before first paint on full loads.
 */
(() => {
  "use strict";
  const KEY = "abm-follow-dismissed";
  const WEEK = 7 * 24 * 60 * 60 * 1000;
  try {
    const t = Number(localStorage.getItem(KEY));
    if (t && Date.now() - t >= WEEK) localStorage.removeItem(KEY); // expired: show again
  } catch (e) { /* storage blocked: pill simply shows */ }

  document.addEventListener("click", (event) => {
    if (!event.target.closest(".abm-follow__close")) return;
    document.documentElement.classList.add("abm-follow-off");
    try { localStorage.setItem(KEY, String(Date.now())); } catch (e) { /* hide for this page view only */ }
  });
})();
