# Billing4All

Quotes, billing and books in one place.

A shared base for subscription billing, quotes and accounting, on standard ERPNext 16. Each company gets its own site and keeps its own settings, prices and branding outside this repository. Other systems can use it through the [API](API.md).

| Folder | What is in it |
| --- | --- |
| `app/billing4all` | The app: business lines, plans, subscriptions, the bill run, quotes, VAT, the API and the paper layout |
| `companies` | One settings file per company. `sample.json` is made-up data. Real ones go in `companies/private`, which git ignores: clone the company's own private repository there |
| `docker` | The image and the local test system |

## How it works
- **Business line** sets the VAT treatment (Standard, Zero-rated or Exempt). An item can override its line. A company that is not VAT registered charges none.
- **Billing plan** is an item sold on a term of 1, 3, 6 or 12 months, with a price and our cost for each term.
- **Billing subscription** is a customer on a plan, with a quantity and an optional custom price. Periods are counted from the start date and billed in advance. Seats added part way are charged by the day for the rest of the period; seats removed stop at the next period.
- **Prices** are changed on the plan. New sales use the new price at once and existing customers get it from their next invoice. A custom price on a subscription keeps one customer apart from the list.
- **Suspending** stops the billing. On resume, the business line decides if the missed periods are charged or only the days from today.
- **Quotes** are ordinary Quotations and can mix one-off sales, free lines and subscriptions. "Customer accepted" puts the work on the list to install. "Installed, send invoice" starts the subscriptions and issues one invoice. Only the subscriptions renew. A company can choose to invoice on acceptance instead.
- **Invoice status** follows the money by itself: Draft, Unpaid (issued, nothing paid yet), Partly Paid, Paid, Overdue or Cancelled. Recording a payment is what marks an invoice paid.
- **One-off sales** are ordinary Sales Invoices. They get their VAT the same way.
- **The bill run** makes one invoice per customer for everything due. It never bills a period twice. 
- **The nightly work** bills what is due, sends overdue reminders, suspends for non-payment, tells customers about renewals and sends staff a summary. Each part is off until it is switched on in Billing4All Settings. A payment resumes what non-payment suspended, and never what staff suspended.
- **Emails** need an outgoing Email Account in ERPNext. "Never remind or suspend automatically" on a customer leaves them out.
- **Accounting** is ERPNext's own. Each business line gets its own sales and cost accounts, each payment method its own account, and VAT on sales and purchases are kept apart.

## Who can do what
| Role | Can |
| --- | --- |
| Billing Staff | Look after customers and quotes, start, change, suspend and cancel subscriptions, record payments. Suspending and cancelling ask for a reason. Cannot change prices, cancel invoices or see the books |
| Accounts Manager | All of that, plus prices, credit notes, settings, margins and the books |
| Billing API | Only the API |

The Subscription Margin report compares price and cost per month and flags low margins.

Cancelling an invoice or crediting it does not bill the period again. Raise a new invoice by hand if it is still owed.

## Run it locally
```
docker build -f docker/Dockerfile -t billing4all:dev .
docker compose -f docker/compose.yml up -d
alias b="docker compose -f docker/compose.yml exec backend bench"
b new-site sample.localhost --db-root-password local-only --admin-password admin --mariadb-user-host-login-scope=% --install-app erpnext --install-app billing4all
b --site sample.localhost set-config host_name http://sample.localhost:8080
b --site sample.localhost execute billing4all.setup.company.apply --kwargs '{"path": "/companies/sample.json"}'
```
Open http://sample.localhost:8080 and sign in as Administrator / admin. These passwords are for a local test system only.

After changing the app, run `b --site sample.localhost migrate` and restart the containers.

## Tests
Make a second site called `test.localhost` the same way, then:
```
b --site test.localhost set-config allow_tests true
b --site test.localhost run-tests --module billing4all.tests.test_billing
b --site test.localhost run-tests --module billing4all.tests.test_api
b --site test.localhost run-tests --module billing4all.tests.test_daily
```
`tests/http_check.py` checks the API and the notices over the network; its first lines say how.

## Not built yet
Online payment, payroll, stock counts and opening balances.

## Licence
GNU General Public License, version 3. See [LICENSE](LICENSE). ERPNext, which this extends, uses the same licence.
