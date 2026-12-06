# ADR-0019 (a11oy recording): Nexus SPA lanes in this repository are noncanonical

- **Status:** Proposed recording of an already-accepted architecture decision. This file does not change runtime behavior, delete code, or relabel live `source.canonical`.
- **Source of authority:** Chakana ADR-0019, 2026-12-03, about 8:41 PM ET (America/New_York); source recording: `/workspace/chakana/ops/drafts/a11oy-docs-adr-0019-noncanonical.md` (the path cited in the PR commit description). Evidence was checked read-only against a11oy main `cd5317f3` and nexus main `684a2cd1`. Re-verified 2026-12-03 about 9:25 PM ET (America/New_York) on a11oy main `36ad4a3d`: `_SOURCE_SHA` is still `bf7765ce…` with `source.canonical = true`, `tests/test_nexus_bind.py` still asserts that prefix, and the 19 `web/src/pages/nexus/*` imports are still present with those modules still absent. Live `/api/a11oy/v1/nexus/status` still reports sha `bf7765ce`, `canonical: true`, state BIND. Nexus main is still `684a2cd1` (check rollup SUCCESS). The Nexus Hugging Face Space remains bound to `638792dc` (#113). This PR does not rebind the Space, does not change `source.canonical`, and does not deploy a11oy.
- **This PR (when opened):** documentation only. Do not merge without Stephen's named yes. Do not self-approve, admin-merge, or request reviewers.

## Decision (record only)

1. **Noncanonical in this repository:** the in-repo web SPA Nexus routes in `web/src/App.tsx` that import `./pages/nexus/*` (19 modules, all absent at those paths on main `cd5317f3`), and the in-repo root `src` route `` `${base}/nexus` `` that imports `./pages/Praxis` (file absent from `src/pages/`). Neither is a readiness claim. A standalone "Nexus SPA is ready" statement about these lanes is invalid.

2. **Canonical inside a11oy, for the operator `/nexus` path:** the prebuilt static BIND page `web/nexus.html`, served at `/nexus` and `/a11oy/nexus` by `serve.py`, and guarded by `tests/test_nexus_bind.py`. This is a BIND hologram, not a flagship and not a production certificate of a-11-oy.com.

3. **Canonical Nexus product SPA:** the `szl-holdings/nexus` repository on current `main` (verified at `684a2cd1` on 2026-12-03), not a copy of Nexus pages inside a11oy `web/src`.

4. **Restore/sync is optional later work.** Restoring the 19 missing `web/src/pages/nexus/*` modules, or copying `Praxis.tsx` from the pinned `vendor/platform` artifact, would require a separate reviewed PR and Stephen's merge yes. This recording does not authorize that work and does not delete the broken import sites.

5. **Honesty pin (out of scope here):** `web/nexus.html` still cites Nexus SHA `bf7765ce` (29 Aug) while Nexus main has moved. Relabeling `source.canonical` or updating the bind is a separate Kamay item (V-04) and needs its own named yes.

`web/README.md` already calls the in-repo `web/` tree a ROADMAP / legacy SPA. This file makes the Nexus/Praxis authority split explicit so those lanes are not described as the canonical operator or product surface.
