/* Newsletter popover and seven-day dismissal for the floating follow pill.
 * The pill persists outside Material's instant-navigation container.
 */
(() => {
  "use strict";
  const KEY = "abm-follow-dismissed";
  const WEEK = 7 * 24 * 60 * 60 * 1000;
  try {
    const t = Number(localStorage.getItem(KEY));
    if (t && Date.now() - t >= WEEK) localStorage.removeItem(KEY); // expired: show again
  } catch (e) { /* storage blocked: pill simply shows */ }

  const newsletter = document.querySelector(".abm-follow__newsletter");
  if (newsletter) {
    const trigger = newsletter.querySelector("button[aria-controls]");
    const popover = document.getElementById(trigger.getAttribute("aria-controls"));
    let hovered = false;
    let pinned = false;
    let dismissed = false;

    const update = () => {
      const focused = trigger.matches(":focus-visible") || popover.matches(":focus-within");
      const expanded = !dismissed && (hovered || focused || pinned);
      trigger.setAttribute("aria-expanded", String(expanded));
      popover.hidden = !expanded;
    };

    const close = () => {
      pinned = false;
      dismissed = true;
      update();
    };

    newsletter.addEventListener("pointerenter", (event) => {
      if (event.pointerType !== "mouse") return;
      hovered = true;
      dismissed = false;
      update();
    });
    newsletter.addEventListener("pointerleave", (event) => {
      if (event.pointerType !== "mouse") return;
      hovered = false;
      update();
    });
    newsletter.addEventListener("focusin", (event) => {
      if (!newsletter.contains(event.relatedTarget) && trigger.matches(":focus-visible")) {
        dismissed = false;
      }
      update();
    });
    newsletter.addEventListener("focusout", (event) => {
      if (newsletter.contains(event.relatedTarget)) return;
      pinned = false;
      setTimeout(update, 0);
    });
    trigger.addEventListener("click", (event) => {
      if (event.pointerType === "touch" && !popover.hidden) {
        close();
      } else {
        pinned = true;
        dismissed = false;
        update();
      }
    });
    document.addEventListener("pointerdown", (event) => {
      if (!newsletter.contains(event.target)) close();
    });
    document.addEventListener("keydown", (event) => {
      if (event.key !== "Escape" || popover.hidden || event.defaultPrevented) return;
      if (popover.contains(document.activeElement)) trigger.focus();
      close();
      event.preventDefault();
    });
  }

  document.addEventListener("click", (event) => {
    if (!event.target.closest(".abm-follow__close")) return;
    document.documentElement.classList.add("abm-follow-off");
    try { localStorage.setItem(KEY, String(Date.now())); } catch (e) { /* hide for this page view only */ }
  });
})();
