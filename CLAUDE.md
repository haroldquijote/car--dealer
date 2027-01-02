# Car Dealer System

Staff-only Django app for a small car dealership: inventory, sales, customers, reports.
Portfolio project covering software engineering, data engineering, and DevOps.
Keep it small and finished. See `README.md` for setup and layout.

## Before you change anything

- Read `dealership/models.py` before touching data. Never invent models, fields, or statuses.
- If a business rule is unclear, ask. Do not guess.
- Check that a library feature exists in the version pinned in `requirements.txt`.
- Stay in the scope of the current task. Report unrelated problems; do not fix them silently.

## Team

The main session is the manager. The agents in `.claude/agents/` are `programmer`, `lead`,
`senior-lead`, and `qa`.
If you are one of those agents, follow your own file and skip this section.

- **Use the team** for changes to sales, money, permissions, or stored data. **Work alone** on styling,
  wording, docs, and small fixes.
- Plans, specs, and task logs live in the owner's Obsidian vault. `CLAUDE.local.md` has the paths.

1. Write the spec: goal, acceptance criteria, what is out of scope, open questions. The owner answers
   the questions and approves it before any code.
2. Create the branch, then give `programmer` the full spec. Agents do not see this conversation.
3. Give `lead` the spec and the branch, without your own opinion of the code.
4. On `CHANGES`, send the problems back to `programmer`, then review again. After two failed rounds,
   tell the owner and give `senior-lead` the spec and both reviews to fix it. Then `lead` reviews once
   more. If that review also returns `CHANGES`, stop and ask the owner.
5. After `APPROVED`, give `qa` the spec. On `FAIL`, return to step 2.
6. Check the results yourself, commit, write the task log, and report what was not tested.
   The owner decides on the merge.

Run only one agent at a time in this folder, because they share its files.

## Business rules

- A car's VIN is 17 letters and numbers, without I, O or Q. Small letters are saved as capitals and spaces
  at the ends are removed. A car with no standard 17-character VIN is refused. The year is from 1981 to next
  year (Manila time). The price is above zero. The car form, the admin and the database check these; the
  database checks the VIN, 1981 and the price, and the form and admin also check the newest year.
  `Car.clean_fields` is the one place for the form and admin. Migration `0006` converts `DEMO` VINs to
  `DEM0`, and stops with a list, changing nothing, if any other saved car breaks a rule.
- The car, customer and sales lists are searched word by word (each word must match a field, in any case),
  and show 20 per page. A phone number matches however it is typed. An agent's search covers only its own
  customers and sales. The shared code is `dealership/search.py`.
- A car can have only one sale that counts. Recording a sale marks it `sold`. A manager can cancel
  that sale, which frees the car.
- An agent may only sell cars they are assigned to (`Car.agents`).
- A sale makes the selling agent the customer's agent.
- A reservation holds a car for one customer for 7 days, in Manila time: reserved on Jan 1 is held through Jan 8, free from 12:00 AM on Jan 9. It is current while it is not ended and its last day is not past (`Reservation.objects.current()`, the one rule). Reserved is shown exactly when a current reservation holds the car; the stored Reserved label is never used or written, and a car with an old Reserved label shows as Available.
- At most one open reservation per car. Only the reserved customer can buy it, and the sale ends the reservation. Cancelling the sale does not bring it back.
- A manager can extend a reservation to a later date. A manager or the agent it is under can release it early. After a release or the end date, only a manager can reserve that car again for that customer.
- Reservations are never deleted. The admin shows them read-only. Reserve, extend and release go through `dealership/services.py`, and who may do them is in `dealership/access.py`.
- Who may reserve: an agent only under its own name, for its own customer, for a car assigned to it. A manager for any customer, under any active agent assigned to the car.
- Who may see the holder: a manager always. An agent only when the reservation is under its own name or the customer is its own. See the README, "Reservations".
- The sale price must be above zero. It may be higher than the list price.
- Record sales with `create_sale` in `dealership/services.py`, not `Sale.objects.create`.
- A login is a **manager** (in the Managers group, or an active superuser), an **agent** (linked to one
  active `Agent` through `Agent.user`), or neither. Every role rule lives in `dealership/access.py`.
- A login with no role sees only the "Not set up yet" page, on every page and on `/media/`. It can still
  log out. Making an agent inactive stops its login on the next page.
- An agent sees all cars, but only its own customers (`Customer.agent`) and sales (`Sale.agent`). Another
  agent's customer or sale is "not found". A sold car shows the buyer and price only for the agent's own sale.
- An agent records a sale under its own name only, for a car assigned to it and a customer of its own. Any
  other sale is recorded by a manager. Cancelling, car edits, customer agent changes and reports are managers only.
- An agent adds a customer as its own, with a phone or an email. A phone or email that another customer already
  has is refused for agents, with no detail about that customer. A manager is warned and may save anyway.
- Five wrong passwords for one username within 15 minutes block that username for the window, on the site
  and in the admin. The count is in the `FailedLogin` table. Passwords are never stored.
- Set up an agent login in the admin: a user without staff status, then the user in the agent's Login field.
  See the README, "Staff logins and roles".

## Code

- Put business rules in models or services, not in views or templates.
- Back important rules with a database constraint where possible.
- Every page requires login, except the login page and `/healthz/`.
- UI: reuse `templates/base.html` and the existing page patterns. Clear and practical, no decoration
  for its own sake.
- Reports read from DuckDB, never from the live database. DuckDB is rebuilt by
  `refresh_analytics` (dbt models in `analytics/dbt/`); never edit it by hand. Every report change
  needs a dbt test or a unit test.
- Never edit a migration that is already on `main`. Add a new one.
- Do not add a dependency or service without approval. Airflow, Kubernetes, Celery, and React were
  considered and left out on purpose.

## Checks before calling work done

```powershell
.\.venv\Scripts\python.exe -m ruff check .
.\.venv\Scripts\python.exe -m ruff format --check .
.\.venv\Scripts\python.exe manage.py makemigrations --check --dry-run
.\.venv\Scripts\python.exe manage.py test dealership analytics --parallel 4
.\.venv\Scripts\python.exe scripts/e2e.py   # browser tests; needs Docker
```

- Add tests with every behaviour change. A bug fix needs a test that fails without the fix.
- `manage.py` uses dev settings. If you touch static files, media, hosts, cookies, or `DEBUG`, also
  check with `DJANGO_SETTINGS_MODULE=config.settings.prod`.
- Report real results. Say what was not run.
- Update the README or runbook in the same change when setup or behaviour changes.

## Git

- One branch per task, from `main`. Never commit to `main` directly.
- Commit format: `[TAG][CD-00] Description`, with a body saying what, why, and how to roll back.
  Tags: `FEAT`, `FIX`, `REF`, `DOCS`, `TEST`, `CHORE`, `CI`.
- This repo is on GitHub and uses `CD-xx` task IDs. GitLab ticket and Odoo guides do not apply here.
- No AI attribution or co-author lines in commits or pull requests.
- Merging, pushing to `main`, and force pushing need the owner's approval. A push to `main` can deploy.

## AWS: Free plan only

- Never do anything that upgrades the account to the paid plan, including joining AWS Organizations or
  setting up Control Tower.
- Never run `terraform apply` or `terraform destroy` without approval of the exact plan and its cost.
- No NAT gateway, load balancer, multi-AZ database, or larger instances. Credits are limited, and the
  account closes when they run out or after six months, whichever comes first.

## Never

- Commit or print secrets: `.env`, `*.tfvars`, `*.tfstate`, or SSM values.
- Run `seed_demo --reset` or delete volumes outside a local or demo setup.
- Use real customer data in tests, screenshots, or demos.
