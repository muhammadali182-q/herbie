# Dashboard Baseline

Measured at H.E.R.B.I.E. integrated candidate
[`715688e001e2f6bd1fed7bbf5538cef5a438444f`](https://github.com/muhammadali182-q/herbie/commit/715688e001e2f6bd1fed7bbf5538cef5a438444f)
in [Quality run `47707463515`](https://github.com/muhammadali182-q/herbie/actions/runs/47707463515).

The Frontend job passed eight [Vitest tests](../../web/src/App.test.tsx) and
the production build. React ran in jsdom with mocked `fetch`. Tests checked
tenant-scoped same-origin GET paths and bearer headers, and rendered paginated
fleet, latest telemetry, active and stopped sessions, target and applied watts,
tariffs, usage, session charges, and platform invoices from fixture responses.
They also checked that foreign or unregistered readings and late results from
a previous tenant were not shown, and that `401`/`403` responses or a repeating
cursor did not leave a partial snapshot on screen.

The [clean-stack baseline](clean-stack-demo-baseline.md) verifies served HTML,
JavaScript, and protected reads through the real same-origin proxy on hosted
local-profile Compose. This and the Quality checks do not exercise React in a
real browser, responsive layout, or live identity-provider login. Backend
authorization is covered separately in the [tenant isolation baseline](tenant-isolation-baseline.md).
