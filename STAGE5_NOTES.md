# FormulaOne — Stage 5

## Consultation registration

The consultation menu now offers three independent services:

- Monthly plan: Start (1,650,000 Toman), Pit Stop (2,450,000 Toman), Pole Position (4,450,000 Toman).
- Academic psychology single session: 690,000 Toman.
- Specialized analysis single session: 690,000 Toman.

Each path gathers the student's details, creates a unique registration ID, records the selected category, plan, declared price, timestamp, and follow-up status, persists the record, sends a database backup using the existing mechanism, and sends an administrative report.

## Database compatibility

Existing keys are retained: `monthly_plan`, `free_analysis`, and `single_session`. New records for the two session types are stored separately in `psychology_session` and `analysis_session`. Existing rows are not migrated or deleted. Legacy single-session data remains accessible in its existing admin list.

## Admin panel

New independent lists are available for psychology-session and analysis-session registrations, including the existing view/delete operations. The menu visibility controls also manage these service entries.

## Payment limitation

Registration is a request only. No payment gateway or payment verification is implemented in this stage. Records are marked `pending_followup` and reports explicitly state that payment is not confirmed.

## Deployment

The bot's existing JSON database file is extended automatically when loaded. Back up `database.json` before deploying. For reliable persistence on Render, keep the database on a persistent disk; the same applies to the bot's existing backup-group configuration.

## Follow-up hardening applied

- Menu and feature controls are enforced in the live text handlers, not only in the keyboard builder. Free analysis and test-maker purchase default to disabled.
- The free-analysis form now writes to the retained `free_analysis` bucket and reports to `TARH3_GROUP_ID` when configured.
- Support links, membership IDs/URLs, and the monthly intro video file ID are read from environment configuration; no fake support URL or Telegram destination is used.
- The monthly-plan introduction now contains the supplied plan details, base prices, and a separately editable `consultants.json` catalogue. A missing video ID does not prevent the text introduction.
- Anonymous text and media messages can be routed to the configured admin group using copy semantics; the private reply target remains in the local anonymous-message store.
- Admins can update a registration's follow-up status (new, in progress, completed, cancelled) without changing legacy `status` values.
- Database writes are atomic. Before the first write to an existing `database.json`, a one-time `database.json.pre_migration.bak` copy is created. An unreadable database now fails closed instead of being silently replaced with empty data.
- The Telegram application is constructed only after required bot credentials are validated, rather than relying on a placeholder token.

## Important deployment notes

The supplied ZIP did not contain `database.json`. It was not fabricated or included in the patched archive. Restore the real production database to persistent storage before enabling the bot. Set all values listed in `.env.example`; in particular, membership checks remain blocked until both group and channel IDs and valid URLs are configured.

The source archive contains no test-maker checkout/payment handler, so the unused `testmaker_purchase_enabled` flag and its admin button were removed.
