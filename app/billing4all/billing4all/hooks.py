app_name = "billing4all"
app_title = "Billing4All"
app_publisher = "Billing4All"
app_description = "Billing for one or more companies, on ERPNext"
app_email = "billing@example.com"
app_license = "gpl-3.0"
required_apps = ["erpnext"]

add_to_apps_screen = [
    {
        "name": app_name,
        "logo": "/assets/billing4all/images/logo.svg",
        "title": app_title,
        "route": "/desk/billing-subscription",
        "has_permission": "billing4all.api.may_open",
    }
]

after_install = "billing4all.setup.fields.ensure"
after_migrate = "billing4all.setup.fields.ensure"

doc_events = {
    # Every invoice and quote, however it was made, gets its VAT from the business line or the item.
    "Sales Invoice": {
        "before_validate": "billing4all.vat.apply_to_invoice",
        "on_submit": ["billing4all.events.on_invoice", "billing4all.emails.on_invoice"],
    },
    "Quotation": {"before_validate": "billing4all.quotes.prepare"},
    "Payment Entry": {"on_submit": ["billing4all.events.on_payment", "billing4all.overdue.on_payment"]},
}

doctype_js = {"Quotation": "public/js/quotation.js", "Customer": "public/js/customer.js",
              "Billing Subscription": "public/js/billing_subscription.js"}

# In the site's time zone. Each part of the nightly work is switched on in Billing4All Settings.
scheduler_events = {
    "cron": {
        "0 1 * * *": ["billing4all.daily.start", "billing4all.quotes.keep_accepted"],
        "*/2 * * * *": ["billing4all.events.send_pending"],
    }
}
