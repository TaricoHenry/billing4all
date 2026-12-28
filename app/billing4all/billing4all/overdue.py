"""What happens when an invoice is not paid: reminders, then suspension, then resume once it is paid."""

import frappe
from frappe.utils import add_days, cint, date_diff, formatdate, getdate, nowdate

from billing4all import billing, emails
from billing4all.billing4all.doctype.billing4all_settings.billing4all_settings import overdue_days


def reminder_steps():
    return overdue_days(billing.settings().reminder_days)


def remind(today):
    """One email per customer when any of their invoices reaches a new step. It lists everything overdue."""
    steps, by_customer = reminder_steps(), {}
    if not steps:
        return
    for inv in emails.overdue_invoices(today):
        by_customer.setdefault(inv.customer, []).append(inv)
    for customer, invoices in by_customer.items():
        if frappe.db.get_value("Customer", customer, "no_overdue_steps"):
            continue
        reached = {i.name: max((s for s in steps if s <= date_diff(today, i.due_date)), default=0) for i in invoices}
        if all(reached[i.name] <= cint(i.reminded_at_day) for i in invoices):
            continue
        total = emails.money(sum(i.outstanding_amount for i in invoices))
        rows = "".join(f"<li>{i.name}: {emails.money(i.outstanding_amount)}, due {formatdate(i.due_date)}</li>" for i in invoices)
        emails.send(customer, f"Payment reminder: {total} overdue", [f"This is a reminder that {total} is overdue:", f"<ul>{rows}</ul>",
                    "If you have already paid, please send us the payment reference."], "Sales Invoice", invoices[0].name)
        for inv in invoices:
            frappe.db.set_value("Sales Invoice", inv.name, "reminded_at_day", reached[inv.name], update_modified=False)
        frappe.db.commit()


def owes_too_long(customer, today):
    """Subscriptions of this customer on an invoice that is unpaid past the limit."""
    limit = cint(billing.settings().suspend_after_days)
    if not limit:
        return set()
    return set(frappe.db.sql_list(
        """select distinct line.billing_subscription from `tabSales Invoice Item` line
           join `tabSales Invoice` inv on inv.name = line.parent
           where inv.customer = %s and inv.docstatus = 1 and inv.is_return = 0 and inv.outstanding_amount > 0
             and inv.due_date <= %s and ifnull(line.billing_subscription, '') != ''""", (customer, add_days(today, -limit))))


def suspend(today):
    done = []
    if not cint(billing.settings().suspend_after_days):
        return done
    for customer in {i.customer for i in emails.overdue_invoices(today)}:
        if frappe.db.get_value("Customer", customer, "no_overdue_steps"):
            continue
        frappe.db.commit()  # see billing.run: the lock must open a new transaction
        billing.lock_customer(customer)
        for name in sorted(owes_too_long(customer, today)):
            sub = frappe.get_doc("Billing Subscription", name)
            if sub.status == "Active":
                sub.update({"status": "Suspended", "suspended_for_debt": 1})
                sub.save(ignore_permissions=True)
                done.append(name)
        frappe.db.commit()
    return done


def resume_paid(customer=None, today=None):
    """Only resumes what suspend() stopped. A subscription that staff suspended stays suspended."""
    filters = {"status": "Suspended", "suspended_for_debt": 1}
    if customer:
        filters["customer"] = customer
    for row in frappe.get_all("Billing Subscription", filters, ["name", "customer"]):
        if row.name in owes_too_long(row.customer, getdate(today or nowdate())):
            continue
        billing.lock_customer(row.customer)
        sub = frappe.get_doc("Billing Subscription", row.name)
        sub.status = "Active"
        sub.save(ignore_permissions=True)


def on_payment(doc, method=None):
    if doc.payment_type == "Receive" and doc.party_type == "Customer":
        resume_paid(doc.party)
