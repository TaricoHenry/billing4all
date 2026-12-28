"""One-off quotes. A quote can mix one-off sales and subscriptions. An accepted quote waits until the work is
installed; that starts the subscriptions and raises one invoice for the lot. A company that wants its money first
can untick "Invoice after installation", and the invoice then goes out on acceptance."""

import frappe
from frappe import _
from frappe.utils import cint, flt, getdate, now_datetime, nowdate

from billing4all import billing, events, vat

TO_INSTALL, INSTALLED = "To install", "Installed"


def prepare(doc, method=None):
    if doc.company != frappe.db.get_single_value("Billing4All Settings", "company"):
        return
    doc.disable_rounded_total = 1
    for row in doc.items:
        if row.get("billing_plan"):
            plan = frappe.get_cached_doc("Billing Plan", row.billing_plan)
            price = plan.price_for(row.term_months)
            if not price:
                frappe.throw(_("Row {0}: {1} is not sold for that term.").format(row.idx, row.billing_plan))
            if flt(row.qty) != cint(row.qty):
                frappe.throw(_("Row {0}: a subscription needs a whole quantity.").format(row.idx))
            row.item_code = plan.item
    vat.apply_to_invoice(doc)


@frappe.whitelist()
def plan_price(billing_plan, term_months):
    plan = frappe.get_doc("Billing Plan", billing_plan)
    plan.check_permission("read")
    price = plan.price_for(term_months)
    return {"item_code": plan.item, "rate": price.price if price else None}


def accept(name):
    frappe.db.sql("select name from tabQuotation where name = %s for update", name)
    quote = frappe.get_doc("Quotation", name)
    if quote.docstatus != 1:
        frappe.throw(_("Submit the quote before accepting it."))
    if quote.get("accepted_on"):
        frappe.throw(_("This quote was already accepted."))
    if quote.status in ("Lost", "Ordered", "Partially Ordered"):
        frappe.throw(_("This quote is marked {0}.").format(quote.status))
    if quote.valid_till and getdate(quote.valid_till) < getdate(nowdate()):
        frappe.throw(_("This quote expired on {0}. Make a new one.").format(frappe.format(quote.valid_till, "Date")))
    conf = billing.settings()
    company = conf.company
    if quote.company != company or quote.currency != frappe.get_cached_value("Company", company, "default_currency"):
        frappe.throw(_("Only quotes from {0} in its own currency can be accepted here.").format(company))

    customer = customer_for(quote)
    quote.db_set({"accepted_on": now_datetime(), "work_status": TO_INSTALL, "accepted_customer": customer, "status": "Ordered"})
    events.queue("quote.accepted", quote, customer=customer)
    if not conf.invoice_after_install:
        return installed(name)
    return {"quotation": name, "customer": customer, "invoice": None, "subscriptions": []}


def installed(name, day=None):
    """The work is done: start the subscriptions from that day and invoice everything on the quote."""
    frappe.db.sql("select name from tabQuotation where name = %s for update", name)
    quote = frappe.get_doc("Quotation", name)
    if quote.docstatus != 1 or quote.work_status != TO_INSTALL:
        frappe.throw(_("This quote is not waiting to be installed."))
    day, customer = getdate(day or nowdate()), quote.accepted_customer
    if not getdate(quote.accepted_on) <= day <= getdate(nowdate()):
        frappe.throw(_("The installation date must be between the day the quote was accepted and today."))
    subscriptions, charges = [], []
    for row in quote.items:
        price = flt(row.net_rate, 2)  # after any discount on the quote
        if row.get("billing_plan"):
            listed = frappe.get_cached_doc("Billing Plan", row.billing_plan).price_for(row.term_months)
            custom = not listed or flt(listed.price) != price
            doc = {"doctype": "Billing Subscription", "customer": customer, "plan": row.billing_plan,
                   "term_months": row.term_months, "quantity": cint(row.qty), "start_date": day,
                   "use_custom_price": cint(custom), "custom_price": price if custom else 0,
                   "notes": f"From quote {quote.name}"}
            subscriptions.append(frappe.get_doc(doc).insert(ignore_permissions=True).name)
        else:
            doc = {"doctype": "Billing Charge", "customer": customer, "item": row.item_code, "quantity": row.qty,
                   "rate": price, "title": row.item_name, "description": row.description, "quotation": quote.name}
            charges.append(frappe.get_doc(doc).insert(ignore_permissions=True).name)
    invoice = billing.bill_customer(customer, getdate(nowdate()), {"subscriptions": subscriptions, "charges": charges})
    quote.db_set({"work_status": INSTALLED, "accepted_invoice": invoice})
    events.queue("quote.installed", quote, customer=customer, invoice=invoice, subscriptions=subscriptions)
    return {"quotation": quote.name, "customer": customer, "invoice": invoice, "subscriptions": subscriptions}


def customer_for(quote):
    """A quote can go to someone who is not a customer yet; accepting it makes them one."""
    if quote.quotation_to == "Customer":
        return quote.party_name
    if quote.quotation_to != "Lead":
        frappe.throw(_("Make the quote to a customer or a lead."))
    existing = frappe.db.get_value("Customer", {"lead_name": quote.party_name})
    if existing:
        return existing
    lead = frappe.get_doc("Lead", quote.party_name)
    return frappe.get_doc(
        {"doctype": "Customer", "customer_name": lead.company_name or lead.lead_name, "lead_name": lead.name,
         "customer_type": "Company" if lead.company_name else "Individual"}
    ).insert(ignore_permissions=True).name


def keep_accepted():
    """ERPNext marks old quotes expired unless a sales order exists. Ours go straight to an invoice."""
    frappe.db.sql("update tabQuotation set status = 'Ordered' where accepted_on is not null and status = 'Expired'")
