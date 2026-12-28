"""The bill run: one invoice per customer for every subscription period that is due."""

import frappe
from frappe import _
from frappe.utils import add_days, cint, formatdate, getdate, nowdate

MAX_PERIODS = 60  # stops a mistyped start date from raising years of invoices in one run


def settings():
    doc = frappe.get_cached_doc("Billing4All Settings")
    if not doc.company:
        frappe.throw(_("Choose the company in Billing4All Settings first."))
    return doc


def ensure_year(day):
    """Accounts refuse an invoice dated in a year that has not been opened, so open years ahead of time."""
    company = settings().company
    for year in (getdate(day).year, getdate(day).year + 1):
        first, last = f"{year}-01-01", f"{year}-12-31"
        if not frappe.db.exists("Fiscal Year", {"year_start_date": ("<=", first), "year_end_date": (">=", first)}):
            frappe.get_doc({"doctype": "Fiscal Year", "year": f"{year}", "year_start_date": first, "year_end_date": last,
                            "companies": [{"company": company}]}).insert(ignore_permissions=True)


def due_customers(as_of):
    horizon = add_days(as_of, cint(settings().bill_ahead_days))
    return frappe.db.sql_list(
        """select customer from `tabBilling Subscription`
           where status = 'Active' and next_bill_date <= %(day)s
             and (end_date is null or next_bill_date < end_date)
           union select customer from `tabBilling Charge` where status = 'Pending'
           order by customer""",
        {"day": horizon},
    )


def run(as_of=None):
    """Bill everything due. Each customer is saved on its own, so one failure does not stop the rest."""
    as_of = getdate(as_of or nowdate())
    result = {"invoices": [], "failed": []}
    ensure_year(as_of)
    for customer in due_customers(as_of):
        try:
            frappe.db.commit()  # the lock must open a new transaction, or MariaDB rejects rows changed meanwhile
            invoice = bill_customer(customer, as_of)
            frappe.db.commit()
            if invoice:
                result["invoices"].append(invoice)
        except Exception:
            frappe.db.rollback()
            frappe.log_error(
                title=f"Billing failed for {customer}"[:140], reference_doctype="Customer", reference_name=customer
            )
            frappe.db.commit()
            result["failed"].append(customer)
    close_ended(as_of)
    return result


def close_ended(as_of):
    for name in frappe.get_all("Billing Subscription", {"status": ("!=", "Cancelled"), "end_date": ("<=", as_of)}, pluck="name"):
        doc = frappe.get_doc("Billing Subscription", name)
        if doc.status == "Suspended" or getdate(doc.next_bill_date) >= getdate(doc.end_date):
            doc.status = "Cancelled"
            doc.save(ignore_permissions=True)
    frappe.db.commit()


def bill_customer(customer, as_of, only=None):
    """One invoice for everything the customer owes that is not invoiced yet. `only` limits it to the given
    subscriptions and charges: {"subscriptions": [...], "charges": [...]}."""
    # Two runs for the same customer wait for each other here; the second then finds nothing due.
    lock_customer(customer)
    conf = settings()
    horizon = getdate(add_days(as_of, cint(conf.bill_ahead_days)))
    names = frappe.db.sql_list(
        """select name from `tabBilling Subscription` where customer = %s and status = 'Active'
           order by name for update""",
        customer,
    )
    charges = frappe.db.sql(
        "select * from `tabBilling Charge` where customer = %s and status = 'Pending' order by name for update",
        customer, as_dict=True)
    if only:
        names = [n for n in names if n in only.get("subscriptions", [])]
        charges = [c for c in charges if c.name in only.get("charges", [])]

    lines, billed = [], []
    for name in names:
        sub = frappe.get_doc("Billing Subscription", name)
        new = lines_due(sub, horizon)
        if new:
            lines += new
            billed.append((sub, len(new)))
    for charge in charges:
        lines.append(
            {
                "item_code": charge.item,
                "qty": charge.quantity,
                "rate": charge.rate,
                "price_list_rate": charge.rate,
                **({"item_name": charge.title} if charge.title else {}),
                **({"description": charge.description} if charge.description else {}),
                "billing_subscription": charge.subscription,
                "period_start": charge.period_start,
                "period_end": charge.period_end,
            }
        )
    if not lines:
        return None

    invoice = frappe.get_doc(
        {
            "doctype": "Sales Invoice",
            "customer": customer,
            "company": conf.company,
            "posting_date": as_of,
            "set_posting_time": 1,
            "due_date": add_days(as_of, cint(conf.due_days)),
            "ignore_pricing_rule": 1,
            "disable_rounded_total": 1,
            "allocate_advances_automatically": 1,  # money already on the account pays this invoice first
            "items": lines,
        }
    )
    invoice.insert(ignore_permissions=True)
    if conf.submit_invoices:
        invoice.flags.ignore_permissions = True
        invoice.submit()
    for sub, count in billed:
        sub.periods_billed = cint(sub.periods_billed) + count
        sub.save(ignore_permissions=True)
    for charge in charges:
        frappe.db.set_value("Billing Charge", charge.name, {"status": "Billed", "invoice": invoice.name})
    return invoice.name


def lock_customer(customer):
    if not frappe.db.sql("select name from `tabCustomer` where name = %s for update", customer):
        frappe.throw(_("Customer {0} does not exist.").format(customer), frappe.DoesNotExistError)


def lines_due(sub, horizon):
    lines, number = [], cint(sub.periods_billed)
    while True:
        start, end = sub.period(number)
        if start > horizon or (sub.end_date and start >= getdate(sub.end_date)):
            return lines
        if len(lines) >= MAX_PERIODS:
            frappe.throw(_("{0} has more than {1} unbilled periods. Check its start date.").format(sub.name, MAX_PERIODS))
        if already_invoiced(sub.name, start):
            frappe.throw(_("{0} already has an invoice for {1}.").format(sub.name, formatdate(start)))
        item, plan = frappe.db.get_value("Billing Plan", sub.plan, ["item", "plan_name"])
        price = sub.unit_price()
        lines.append(
            {
                "item_code": item,
                "qty": sub.quantity,
                "rate": price,
                "price_list_rate": price,
                "description": f"{plan}, {start.strftime('%d %b %Y')} to {end.strftime('%d %b %Y')}",
                "billing_subscription": sub.name,
                "period_start": start,
                "period_end": end,
            }
        )
        number += 1


def already_invoiced(subscription, period_start):
    return frappe.db.sql(
        """select 1 from `tabSales Invoice Item` line join `tabSales Invoice` inv on inv.name = line.parent
           where line.billing_subscription = %s and line.period_start = %s and inv.docstatus < 2
             and inv.is_return = 0 limit 1""",
        (subscription, period_start),
    )
