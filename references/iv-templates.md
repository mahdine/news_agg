# Instant View templates — instantview.telegram.org

Goal: make the iv/*.html pages (mahdine.github.io/news_agg/iv/) render in-app as Instant View with a proper template + image — a standing user requirement.

## Publishing routes (from the site docs)
- **Own audience — no approval, immediate:** send `t.me/iv?url=<encoded url>&rhash=<rhash>`. rhash pins the template revision (harvest it from the editor's "View in Telegram" link). This is the route for worker DMs: the done-message should send the t.me/iv form so the user gets the templated IV page with no Telegram wait.
- **Public — all Telegram users:** the template must be approved by the Telegram team; then any link to the domain renders as IV regardless of rhash.
- Foundation regardless of route: the generic IV parser only treats a page as an article when it has og:title/og:description/og:image + a visible hero image + a real `<title>`. A bare minimal `<article>` page opened as a plain link instead of IV (fixed by regenerating pages with og tags; final in-app confirmation was still pending at last session).

## Editor login (verified by driving the site)
1. instantview.telegram.org → header "Login" opens the popup; enter the user's phone in INTERNATIONAL format → Next. A confirmation message is sent to their Telegram account; the USER must tap it (no password anywhere in the flow).
2. The page polls /auth/login every ~700ms and reloads on success — header switches to "Logged in as …". If the user is slow, the temp_session lapses: re-request with the same phone.
3. **Session is per-tab (sessionStorage).** A new or replaced tab is anonymous again. In browser_exec, `new_tab` REPLACES the current tab — log in on it and do all editor work in that same tab; never open another tab mid-flow.
4. The phone input is React-controlled: `fill_input` / `.value` assignment silently no-ops. Use the native setter + event:
   ```js
   const el = document.querySelector('#phone-number');
   Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set.call(el, '+98…');
   el.dispatchEvent(new Event('input', {bubbles: true}));
   ```
5. Click the "Next" button INSIDE `#send-form` — a global `find(text == 'Next')` can hit the wrong button. Success signal: `#phone-number-field` shows the number and `#login-form` (the "confirm via Telegram" step) becomes visible.

## Editor (docs-verified)
- "My Templates" → type the target URL → Enter → editor: source page left, rules middle, generated IV preview right; Ctrl+S saves rules; status line at the bottom.
- Template rules: at minimum title + body; `@remove` for clutter; full syntax in the site Manual. The source pages are static single-purpose HTML (ivpage.py output), so a short static rule set should suffice.
- When processing succeeds, "View in Telegram" appears top-right — harvest its `t.me/iv?url=...&rhash=...` link.
- Optional: "Join buttons" — a template `channel` property adds a join-channel button to IV pages (we have a channel: @ai_news_agg).

## Status (update when it moves)
- [x] Pages carry og tags + hero + real title (ivpage.py), deployed to Pages.
- [x] Editor login driven end-to-end up to the user's confirmation tap (the session was lost once because the tab was replaced — see rule 3 above).
- [ ] mahdine.github.io template created + rhash harvested.
- [ ] Worker done-message switched to t.me/iv links.
- [ ] In-app render verified by the user; public approval decided.
- UNVERIFIED — do not present as fact: the public-template domain-verification mechanism (the site root currently 404s; no mahdine/mahdine.github.io repo exists), and rhash-link behavior on iOS vs Android.
