"""Emails to customers and the daily summary for staff. Each kind is off until it is switched on in Billing4All
Settings, so nothing reaches a customer by surprise."""

import frappe
from frappe import _
from frappe.utils import add_days, cint, date_diff, escape_html, fmt_money, formatdate, getdate, nowdate

from billing4all import billing


def address_of(customer):
    """The customer's billing contact, else the main contact, else any contact that has an email address."""
    main = frappe.db.get_value("Customer", customer, "customer_primary_contact")
    rows = frappe.db.sql(
        """select c.name, c.is_billing_contact, c.is_primary_contact, e.email_id from `tabContact` c
           join `tabDynamic Link` l on l.parent = c.name and l.parenttype = 'Contact'
                and l.link_doctype = 'Customer' and l.link_name = %s
           join `tabContact Email` e on e.parent = c.name order by e.is_primary desc, c.creation""",
        customer, as_dict=True)
    rows.sort(key=lambda r: (not r.is_billing_contact, r.name != main, not r.is_primary_contact))
    return rows[0].email_id if rows else None


def money(amount):
    return fmt_money(amount, currency=frappe.get_cached_value("Company", billing.settings().company, "default_currency"))


def send(customer, subject, lines, doctype, name, attachments=None):
    """Returns False when there is no address. Frappe keeps the email in its queue and retries it."""
    to = address_of(customer)
    if not to:
        return False
    conf = billing.settings()
    called = escape_html(frappe.db.get_value("Customer", customer, "customer_name"))
    foot = [conf.payment_instructions] if doctype == "Sales Invoice" else []
    body = [f"Dear {called},", *lines, *[escape_html(t).replace("\n", "<br>") for t in foot if t],
            "<br>".join(escape_html(t).replace("\n", "<br>") for t in (conf.brand_name or conf.company, conf.contact_line) if t)]
    frappe.sendmail(recipients=[to], subject=subject, message="".join(f"<p>{line}</p>" for line in body),
                    reference_doctype=doctype, reference_name=name, attachments=attachments or [])
    return True


# ---------------------------------------------------------------- invoices
def on_invoice(doc, method=None):
    conf = frappe.get_cached_doc("Billing4All Settings")
    if doc.company != conf.company or not conf.email_invoices or doc.is_return or doc.is_opening == "Yes" or not doc.grand_total:
        return
    frappe.enqueue("billing4all.emails.send_invoice", name=doc.name, enqueue_after_commit=True)


def send_invoice(name):
    doc = frappe.get_doc("Sales Invoice", name)
    if doc.docstatus != 1:
        return False
    lines = [f"Your invoice {doc.name} for {money(doc.grand_total)} is attached."]
    if doc.outstanding_amount > 0:
        lines.append(f"{money(doc.outstanding_amount)} is due by {formatdate(doc.due_date)}.")
    else:
        lines.append("It is already paid. Thank you.")
    sent = send(doc.customer, f"Invoice {doc.name}", lines, "Sales Invoice", doc.name,
                [frappe.attach_print("Sales Invoice", doc.name, print_format="Billing4All Invoice")])
    doc.add_comment("Info", _("Emailed to {0}.").format(address_of(doc.customer)) if sent else _("Not emailed: the customer has no email address."))
    return sent


# ---------------------------------------------------------------- renewals
def renewals(days, today=None):
    """Subscriptions that will renew within `days`. Monthly ones renew all the time, so they are left out."""
    today = getdate(today or nowdate())
    names = frappe.db.sql_list(
        """select name from `tabBilling Subscription`
           where status = 'Active' and periods_billed > 0 and term_months != '1' and next_bill_date between %s and %s
             and (end_date is null or end_date > next_bill_date) order by next_bill_date, name""",
        (today, add_days(today, days)))
    return [frappe.get_doc("Billing Subscription", n) for n in names]


def renewal_notices(today):
    days = cint(billing.settings().renewal_notice_days)
    if not days:
        return
    for sub in renewals(days, today):
        if sub.renewal_noticed_for and getdate(sub.renewal_noticed_for) == getdate(sub.next_bill_date):
            continue
        seats = f" for {sub.quantity}" if sub.quantity > 1 else ""
        send(sub.customer, f"{sub.plan} renews on {formatdate(sub.next_bill_date)}",
             [f"Your {escape_html(sub.plan)}{seats} renews on {formatdate(sub.next_bill_date)} for {sub.term_months} months, "
              f"at {money(sub.unit_price() * sub.quantity)}{' before VAT' if billing.settings().vat_registered else ''}.",
              "If you want to change or stop it, please tell us before that date."], "Billing Subscription", sub.name)
        sub.db_set("renewal_noticed_for", sub.next_bill_date, update_modified=False)
        frappe.db.commit()


# ---------------------------------------------------------------- staff
def staff_summary(today, result=None):
    """One email a day, only when there is something to look at."""
    conf = billing.settings()
    if not conf.staff_email:
        return
    result = result or {}
    link = lambda doctype, name: f'<a href="{frappe.utils.get_url_to_form(doctype, name)}">{escape_html(name)}</a>'
    parts = {
        "Could not be billed": [link("Customer", c) for c in result.get("failed", [])],
        "Invoices raised": [link("Sales Invoice", i) for i in result.get("invoices", [])],
        "Suspended for non-payment": [link("Billing Subscription", s) for s in result.get("suspended", [])],
        "Waiting to be installed, then invoiced": [f"{link('Quotation', q.name)} {escape_html(q.customer_name or '')}, accepted {formatdate(q.accepted_on)}"
            for q in frappe.get_all("Quotation", {"docstatus": 1, "work_status": "To install"}, ["name", "customer_name", "accepted_on"], order_by="accepted_on")],
        "Overdue": [f"{link('Sales Invoice', i.name)} {escape_html(i.customer)}: {money(i.outstanding_amount)}, "
                    f"{date_diff(today, i.due_date)} days" for i in overdue_invoices(today)],
        "Renewing in the next 30 days": [f"{link('Billing Subscription', s.name)} {escape_html(s.customer)}: {escape_html(s.plan)} "
                                         f"x {s.quantity} on {formatdate(s.next_bill_date)}" for s in renewals(30, today)],
        "Notices another system would not accept": [f"{link('Billing Event', str(e.name))} {e.event}: {escape_html(e.last_error or '')}"
            for e in frappe.get_all("Billing Event", {"status": "Failed", "modified": (">", add_days(today, -1))}, ["name", "event", "last_error"])],
        "Customers without an email address": [link("Customer", c) for c in frappe.get_all(
            "Billing Subscription", {"status": "Active"}, pluck="customer", distinct=True) if not address_of(c)],
    }
    html = "".join(f"<h4>{title}</h4><ul>{''.join(f'<li>{r}</li>' for r in rows)}</ul>" for title, rows in parts.items() if rows)
    if html:
        frappe.sendmail(recipients=[conf.staff_email], subject=f"Billing summary, {formatdate(today)}", message=html)


def overdue_invoices(today, customer=None):
    filters = {"company": billing.settings().company, "docstatus": 1, "is_return": 0, "outstanding_amount": (">", 0), "due_date": ("<", today)}
    if customer:
        filters["customer"] = customer
    return frappe.get_all("Sales Invoice", filters, ["name", "customer", "due_date", "outstanding_amount", "reminded_at_day"],
                          order_by="due_date, name")
