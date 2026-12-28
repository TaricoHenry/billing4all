# API

Other systems can act on the platform over HTTPS: sign up a customer, start or suspend a subscription, record a payment, make a quote. The platform can also tell other systems when something happens.

## Sign in
Make one user per connected system. The secret is shown once; running it again gives a new one.
```
bench --site <site> execute billing4all.setup.api_user.create --kwargs '{"email": "link@example.com"}'
```
Send what it prints as the `Authorization` header. This user can call the actions below and nothing else: it cannot open customers, invoices or settings directly.

## Actions
`POST https://<site>/api/method/billing4all.api.<action>` with a JSON body. The answer is in `message`.

| Action | Fields (optional ones in brackets) |
| --- | --- |
| `create_customer` | `customer_name`, [`customer_type`, `email`, `phone`, `tax_id`, `address`, `city`] |
| `get_account` (GET also works) | `customer`. Gives the balance, open invoices and subscriptions |
| `create_subscription` | `customer`, `plan`, `term_months`, [`quantity`, `start_date`, `custom_price`, `reference`, `invoice_now`] |
| `change_quantity` | `subscription`, `quantity`, [`invoice_now`] |
| `suspend_subscription`, `resume_subscription` | `subscription`, [`reason`, and `invoice_now` on resume] |
| `cancel_subscription` | `subscription`, [`end_date`, `reason`] |
| `change_price` | `subscription`, [`price`]. For this customer only. Leave `price` out to go back to the price list |
| `change_plan_price` | `plan`, `term_months`, `price`. The price list |
| `create_invoice` | `customer`, `items`, [`due_date`] |
| `bill_customer_now` | `customer` |
| `record_payment` | `customer`, `amount`, `method`, [`reference`, `invoice`, `received_on`] |
| `create_quote` | `customer`, `items`, [`valid_till`] |
| `accept_quote` | `quote`. The work then waits to be installed |
| `mark_installed` | `quote`, [`installed_on`]. Starts the subscriptions and issues the invoice |
| `list_unpaid_invoices` (GET also works) | [`overdue_only`]. Every unpaid invoice with the amount left, days overdue, email and phone, for a system that sends its own reminders |

An item is `{"item": "Laptop 13 inch", "quantity": 1, "rate": 300000}`. On a quote it can also be `{"plan": "Office Suite Basic", "term_months": 12, "quantity": 5}`, with an optional `rate`. `name` and `description` change the wording on paper.

```
curl https://<site>/api/method/billing4all.api.suspend_subscription \
  -H "Authorization: token KEY:SECRET" -H "Content-Type: application/json" \
  -d '{"subscription": "SUBS-00001", "request_id": "a-unique-id-you-make"}'
```

- Each action either completes or changes nothing.
- Send a different `request_id` with each new request. If the connection drops, send the same request with the same `request_id`: you get the first answer back and nothing happens twice.
- 401 or 403 means the token is wrong or not allowed, 404 that the record does not exist, 417 that the request was refused, with the reason. After a 5xx or no answer, try again with the same `request_id`.
- Every call is kept in Billing API Call.

## Notices
Set the address and a signing secret in Billing4All Settings. Each notice is a POST with `{"event", "at", "data"}`.

Events: `subscription.created`, `subscription.suspended`, `subscription.resumed`, `subscription.cancelled`, `subscription.quantity_changed`, `invoice.created`, `invoice.credited`, `invoice.paid`, `payment.received`, `quote.accepted`, `quote.installed`.

- Check `X-Billing-Signature`: it is `sha256=` and the HMAC-SHA256 of the raw body with the secret.
- Answer with any 2xx code. Otherwise it is sent again after 2, 4, 8 minutes and so on, up to every 6 hours, 20 times.
- One customer's notices arrive in order. The same notice can arrive twice, so skip any `X-Billing-Event-Id` you have already handled.
