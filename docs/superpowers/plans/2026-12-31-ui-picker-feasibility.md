# Visual field picker feasibility

**Date:** 2026-12-31  
**Status:** Discovery; not an implementation approval. No screenshots or their metadata are reproduced here.

## Conclusion

A snapshot-first picker is feasible, but a faithful, safely interactive reproduction of arbitrary websites is not a small UI change. Recommend a time-boxed prototype of an **inert, app-generated structural preview** coupled to Selector Lab, then a separate security/design decision before shipping. Select an element or repeating container, propose editable CSS, and confirm through the existing extraction endpoint. Keep the existing manual selector workflow. Do not weaken the raw HTML download endpoint or load untrusted snapshot markup directly into the application origin.

## Existing capabilities and constraints

- Lab selects a captured job, edits CSS/XPath/text fields and optional CSS/XPath item selector, tests a snapshot without re-fetching, and saves profiles ([`app/templates/lab.html`](../../../app/templates/lab.html#L4-L55), [test and save](../../../app/templates/lab.html#L198-L240)). HTML artifacts are deliberately `text/plain`, attachment, `nosniff`, and CSP `sandbox` ([`app/main.py`](../../../app/main.py#L623-L660)); that response is not an embeddable interactive preview.
- The test endpoint reads `raw.html`, runs the production parser off the event loop, returns fields and rows, and supports `auto_save: false` ([`app/main.py`](../../../app/main.py#L662-L713)). Missing/pruned snapshots fail; the picker should explain this and offer another job, not silently fetch a new page.
- The parser uses BeautifulSoup/SoupSieve CSS or lxml XPath, selects the **first** matching field per root, and extracts text or a named attribute ([`app/parser.py`](../../../app/parser.py#L186-L242)). Repeating mode selects containers then extracts each field relative to each container; default limit is 500, while Lab uses the configured limit ([`app/parser.py`](../../../app/parser.py#L335-L402), [`app/main.py`](../../../app/main.py#L683-L693)). Single-record behavior must remain intact. Browser CSS support and browser DOM normalization are not proof that selectors work identically in this parser.

## Approaches

| Approach | Feasibility and tradeoff |
| --- | --- |
| App-generated inert tree/preview from snapshot | Recommended prototype. Render a bounded, escaped representation of allowed tags/text using app-owned controls, not snapshot HTML; associate each displayed node with a server-generated identifier/path. No remote resources or original scripts; loses much of the original styling and interactive state. Requires careful mapping to the production parser and a usable navigation UI. |
| Isolated rendered snapshot iframe | More visually familiar, but significantly harder. A fully sandboxed iframe has an opaque origin and disables scripts, preventing the parent from inspecting its DOM; resource requests also need explicit controls ([WHATWG](https://html.spec.whatwg.org/multipage/iframe-embed-object.html), [MDN CSP](https://developer.mozilla.org/en-US/docs/Web/HTTP/Guides/CSP)). A controlled bridge requires a separately reviewed isolation architecture, strict messages, no untrusted script execution, no automatic network loads, and a trustworthy mapping to the original parser tree. A sandbox alone is not a sanitizer or network firewall. |
| Live target site in iframe | Not a reliable baseline: cross-origin access is restricted and sites may forbid embedding ([MDN same-origin policy](https://developer.mozilla.org/en-US/docs/Web/Security/Defenses/Same-origin_policy)). It can also trigger site activity and differ from the captured snapshot. |
| Screenshot plus DOM hit boxes / remote browser | More faithful appearance but requires capture-time geometry, scrolling/viewport and state synchronization, trusted mapping, and potentially a new browser interaction service. Screenshot coordinates alone cannot generate reliable selectors. High operational and security scope; defer. |
| Manual selectors only | Safest and already available; fails the visual-discovery goal, but remains the fallback for unsupported content and all users. |

## Interaction and selector quality

1. Open a chosen existing snapshot; identify whether it is truncated/unavailable and disclose that a structural preview may not resemble the original page. Offer tree/search navigation and selection with a visible highlight, tag/context and sample text, with text vs. attribute choice. Escape all snapshot-derived content and avoid logging samples or sensitive URLs unnecessarily.
2. Generate a short, editable selector anchored by stable attributes/classes where appropriate; avoid generated IDs, transient classes, excessive positional selectors and embedding sensitive text. Treat stability as a heuristic, not a guarantee. Prefer a conservative CSS subset supported by the production parser; handle escaped identifiers and duplicate matches.
3. For lists, let the user select a representative repeated **container**, inspect/highlight all candidate containers and counts, then select a field inside one item and generate a selector relative to that item. Show multiple rows, missing values and ambiguity, not only the first match. Prevent or explain selecting outside the item, nested repeats, one-off containers, changing row structures, and `max_extract_items` limits.
4. Call `/api/v1/lab/test` with `auto_save: false`; show authoritative production-parser results and errors before explicit profile save. Verify selected-node correspondence and first-match behavior, not just that some values exist. Flag mismatch between the preview and parsed snapshot. Test at least a second representative snapshot when available; selection from one page cannot establish future resilience. Preserve editable CSS/XPath/text, `attr`, adaptive and required settings.

## Security and privacy requirements

- Treat snapshots, CSS, attributes, URLs, and any selector/bridge messages as hostile. Construct preview via safe DOM APIs and text nodes, or a narrowly specified and independently reviewed sanitizer with a strict allowlist; do not insert source HTML with `innerHTML`. Strip event handlers, scripts, forms, active SVG/MathML, frames, links/navigation and resource-bearing URLs/styles; block outbound subresources rather than assuming sandboxing prevents them. Enforce bounds on snapshot size, node count, depth, response size and processing time.
- Maintain existing authentication/scopes and artifact access; avoid a public preview endpoint, cross-user leaks, persistent previews, sensitive data in logs, and new SSRF paths. No server fetches of snapshot-provided resources; preserve existing network protections. Do not expose cookies/tokens to untrusted content. Apply CSRF protections consistent with the deployment and verify authorization for both preview and save.
- If a frame/bridge is pursued, use a separately isolated origin and strict CSP/network and navigation restrictions. Authenticate and validate messages by expected source and protocol; opaque-origin messages may report `null`, so origin alone is insufficient. Never combine same-origin untrusted content with both `allow-scripts` and `allow-same-origin`: it can escape iframe sandbox restrictions ([MDN iframe guidance](https://developer.mozilla.org/en-US/docs/Web/HTML/Reference/Elements/iframe)). Keep the existing download security headers unchanged.
- Add adversarial tests for script/event execution, CSS/resource exfiltration, navigation, malicious messages, huge/deep DOMs, snapshot ownership/scopes, and missing artifacts. Review the precise deployment architecture and CSP before shipping; no single control proves safety.

## Accessibility and validation

Provide a labelled, keyboard-operable searchable tree/list of selectable elements, visible focus, clear names/context, selection and result announcements, and focus return on cancel; do not require hover, color recognition, dragging, or precision clicking. Pointer/touch selection must also work without complex gestures. Manual selectors are an important fallback but are not necessarily an equivalent nonvisual discovery experience. Test with keyboard, screen readers, zoom, touch, phone layouts, and realistic tasks. WCAG requires keyboard operation and an alternative to multipoint/path-based gestures ([W3C keyboard](https://www.w3.org/WAI/WCAG22/Understanding/keyboard.html), [W3C pointer gestures](https://www.w3.org/WAI/WCAG22/Understanding/pointer-gestures.html)).

## Rough scope and decision gates

Engineering estimates are exploratory, one experienced engineer, not commitments: **2–4 days** for a disposable inert-tree prototype and parser correspondence tests; **2–4 weeks** for a production single-field picker including security, accessibility, error handling and review; **1–3 additional weeks** for robust repeating-list selection and multi-row validation. Browser-isolated fidelity or remote screenshots can add several weeks and deployment complexity. Estimates exclude broad redesign, new dependencies, and unknown cross-browser/security findings.

Proceed only if a prototype demonstrates useful discovery on representative snapshots, correct node-to-parser mapping, acceptable keyboard/screen-reader navigation, bounded processing, and no unintended resource requests. Otherwise retain manual Lab and defer; assign an owner and release decision after discovery. Existing project constraints include no new app runtime dependencies and preserving API/schema compatibility ([`AGENTS.md`](../../../AGENTS.md)).

## Decision (release owner)

Recorded 2027-01-01 in the [release decisions](2026-12-31-web-ui-approachability.md#release-decisions-2027-01-01): **deferred for the v0.6.0 release.** No prototype is authorized now; manual Selector Lab (including the seven starter patterns) remains the selector workflow. Owner = release owner; revisit trigger = participant testing surfaces selector-entry blockers as the obstacle to useful output.
