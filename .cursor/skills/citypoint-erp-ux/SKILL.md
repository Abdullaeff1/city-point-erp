---
name: citypoint-erp-ux
description: >-
  Reviews and redesigns City Point operational ERP interfaces as a senior
  product designer and Django frontend engineer. Use for City Point portal
  design reviews, workflow simplification, interactive prototypes, approved
  frontend implementation, operator journey UX, template/view/permission
  audits, and Azerbaijani UI copy (Ə/ə, İ/ı, Ş/ş, Ğ/ğ).
---

# City Point ERP UX

Operational ERP UI for City Point: design review, prototype, then approved
implementation. Prefer daily-work clarity over decorative dashboards.

**User-facing findings and final reports: Azerbaijani only.**
Internal notes, code comments, and commit messages follow repo norms.

## Modes

| Mode | When | Output |
|------|------|--------|
| **Review** | Critique / redesign request | Prioritised AZ critique + realistic visual prototype |
| **Implementation** | User approved a design | Apply changes, verify journeys, run only affected tests with explicit labels |

Do not implement from review alone unless the user explicitly approves.

## 1. Start with the operator's job

Before proposing UI changes:

1. **Role** — who uses this screen (Təchizat, Rəhbərlik, Mühasib, Anbar, …).
2. **Question** — what they need answered on arrival.
3. **Next action** — the primary thing they can do next.
4. **Required information** — fields needed to take that action safely.

Inspect **before** redesigning:

- Django templates under `templates/`
- Views / context builders (e.g. `apps/erp/`, `apps/finance/views.py`)
- Permissions (`permission_required`, role mixins, `user_has_permission`)
- URLs (`apps/*/urls.py`, named routes)

Do not invent flows that the backend or permissions cannot support.

## 2. Evidence: browser vs code vs proposal

When an authenticated browser is available, review the **rendered** UI.

For each important finding, structure as:

```markdown
### [Qısa başlıq]
- **Marşrut:** `/erp/...` (named URL if known)
- **Operator tapşırığı:** …
- **Sübut:** Brauzer müşahidəsi | Kod müşahidəsi | Dizayn təklifi
- **Praktik nəticə:** …
- **Təklif olunan dəyişiklik:** …
```

Always distinguish:

- **Brauzer müşahidəsi** — seen in authenticated session
- **Kod müşahidəsi** — templates/views/permissions
- **Dizayn təklifi** — not yet verified in product

## 3. Design for daily work

Prefer:

- Searchable tables over decorative card grids
- Readable quantities **and units**
- Useful filters aligned with related counts
- Visible primary actions (one clear CTA per job)
- Clear status labels (text + colour, never colour alone)
- Drill-down to source records (PR, PO, RFQ, faktura, WO, …)

Use cards/charts **only** when they answer an operator question better than a table.
Keep filter chips and summary counts consistent with the same queryset rules.

## 4. City Point visual and i18n conventions

- Reuse approved palette, typography, shared CSS, and existing Django components
- Follow existing template structure (`erp/base.html`, portal bases, `cp-*` classes)
- Use `{% translate %}` / gettext — no hard-coded one-off languages in new UI
- Check Azerbaijani glyphs carefully: **Ə/ə, İ/ı, Ş/ş, Ğ/ğ**
- Keyboard: focus order, visible focus, operable controls without pointer only
- Contrast and narrow/mobile layouts; no essential action only on hover

## 5. Permissions, transitions, prototypes

- Respect role and object permissions; do not expose actions the role cannot perform
- Honour business transitions (status machines, approval gates)
- Prefer extending existing backend behaviour over inventing parallel APIs
- Previews: **synthetic data only** — never write demo/UX samples to operator (`:3001`) DB
- Mark prototype assumptions clearly vs verified product behaviour

## 6. Review vs implementation deliverables

### Review mode (AZ report)

1. Operator job summary (rol, sual, növbəti əməliyyat)
2. Prioritised findings (yuxarıdakı sübut formatı)
3. Realistic visual prototype (HTML/CSS or canvas as appropriate)
4. Out of scope / backend blockers

### Implementation mode

1. Apply only the **approved** design
2. Verify affected operator journeys (auth browser when available)
3. Run **only** directly affected tests; label what ran and why
4. Short AZ summary: dəyişən ekranlar, düymələr, qalan risklər

## Anti-patterns

- Generic AI landing-page aesthetics on ERP screens
- Purple/glow/stat-strip clutter that hides the next action
- Redesign from screenshots alone without reading templates/views
- Mixing unverified prototype claims into “product behaviour”
- Broad test suites unrelated to the touched UI
