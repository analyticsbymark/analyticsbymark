/* Newsletter attribution: when the current page URL carries UTM parameters
 * from one of our tracked short links (docs/brand/links.yml), add one extra
 * hidden Buttondown `tag` to any subscribe form at submit time, e.g.
 * ?utm_source=excel&utm_campaign=join-deletes-failures&utm_content=xlsx
 *   -> tag "excel:join-deletes-failures:xlsx"
 * The form's own section tag is kept; Buttondown accepts repeated `tag` inputs.
 * Reads the URL only at submit, stores nothing, sets no cookies. Sources are
 * allowlisted so arbitrary URLs cannot create arbitrary tags; keep SOURCES in
 * step with the channel sources in docs/brand/links.yml (a test checks this).
 */
(() => {
  "use strict";

  const SOURCES = ["linkedin", "buttondown", "x", "buffer", "excel"];
  const ACTION = "https://buttondown.com/api/emails/embed-subscribe/";

  const clean = (value) =>
    (value || "").toLowerCase().replace(/[^a-z0-9_-]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 50);

  const utmTag = (search) => {
    const params = new URLSearchParams(search);
    const source = clean(params.get("utm_source"));
    const campaign = clean(params.get("utm_campaign"));
    if (!SOURCES.includes(source) || !campaign) return null;
    const content = clean(params.get("utm_content"));
    return [source, campaign, content].filter(Boolean).join(":");
  };

  document.addEventListener("submit", (event) => {
    const form = event.target;
    if (!(form instanceof HTMLFormElement) || !form.action.startsWith(ACTION)) return;
    form.querySelectorAll("input[data-abm-utm]").forEach((input) => input.remove());
    const tag = utmTag(window.location.search);
    if (!tag) return;
    const input = document.createElement("input");
    input.type = "hidden";
    input.name = "tag";
    input.value = tag;
    input.dataset.abmUtm = "";
    form.append(input);
  }, true);
})();
