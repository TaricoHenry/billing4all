"""Actions other systems can call: POST /api/method/billing4all.api.<name>. See API.md.

Every action is all or nothing. Send a request_id with each one: repeating a call with the same request_id
returns the first answer instead of acting twice.
"""

import contextlib
import functools
import hashlib
import inspect
import json
import random
import time

import frappe
from frappe import _
from frappe.utils import cint, flt, getdate, nowdate

from billing4all import billing, emails, quotes

TRIES = 8
MANAGERS = {"Billing API", "Accounts Manager", "System Manager"}
ROLES = MANAGERS | {"Accounts User", "Billing Staff"}


def check_access(allowed=ROLES):
    if frappe.session.user != "Administrator" and not allowed & set(frappe.get_roles()):
        raise frappe.PermissionError(_("Your role does not allow this."))


def may_open():
    """Who sees the app on the home screen."""
    return frappe.session.user == "Administrator" or bool((ROLES - {"Billing API"}) & set(frappe.get_roles()))


@contextlib.contextmanager
def full_access():
    """ERPNext checks the caller's own rights deep inside invoices and payments. An API user has none, on purpose:
    it can only call the actions here. So the action itself runs with full rights, and Billing API Call keeps who asked."""
    def switch(user):
        frappe.local.session.user = user
        frappe.local.role_permissions, frappe.local.user_perms, frappe.local.cache = {}, None, {}

    caller = frappe.session.user
    switch("Administrator")
    try:
        yield
    finally:
        switch(caller)


def note(doc, text, reason=None):
    """Leave who did it, and why, on the record itself."""
    who = frappe.flags.billing_caller or frappe.session.user
    text = _("{0} by {1}.").format(text, who) + (" " + _("Reason: {0}").format(frappe.utils.escape_html(reason)) if reason else "")
    doc.add_comment("Info", text, comment_email=who)


def action(fn=None, *, allowed=ROLES):
    if fn is None:
        return functools.partial(action, allowed=allowed)
    names = list(inspect.signature(fn).parameters)

    @functools.wraps(fn)
    def call(*args, request_id=None, **kwargs):
        check_access(allowed)
        frappe.flags.billing_caller = frappe.session.user
        given = {**dict(zip(names, args, strict=False)), **{k: v for k, v in kwargs.items() if k in names}}
        request = json.dumps(given, sort_keys=True, default=str)
        log = {"doctype": "Billing API Call", "action": fn.__name__, "user": frappe.session.user,
               "request_id": request_id, "request": request}
        for attempt in range(1, TRIES + 1):
            try:
                return attempt_once(fn, given, log)
            except frappe.QueryDeadlockError:  # another call changed the same records first; nothing was saved
                frappe.db.rollback()
                if attempt == TRIES:
                    raise
                time.sleep(random.uniform(0.05, 0.2) * attempt)
            except Exception as problem:
                frappe.db.rollback()
                frappe.get_doc({**log, "outcome": "Rejected", "response": json.dumps({"error": str(problem)[:1000]})}).insert(
                    ignore_permissions=True, set_name=frappe.generate_hash(length=20))
                frappe.db.commit()
                raise

    signature = inspect.signature(fn)
    extra = inspect.Parameter("request_id", inspect.Parameter.KEYWORD_ONLY, default=None)
    call.__signature__ = signature.replace(parameters=[*signature.parameters.values(), extra])
    return frappe.whitelist(methods=["POST"])(call)


def attempt_once(fn, given, log):
    frappe.db.commit()  # nothing is written yet; this starts a new transaction so locks see current data
    name = frappe.generate_hash(length=20)
    if log["request_id"]:
        name = hashlib.sha256(f"{log['user']}\n{log['request_id']}".encode()).hexdigest()[:40]
    try:  # a second copy of the same call waits here until the first one is saved
        entry = frappe.get_doc({**log, "outcome": "Done"}).insert(ignore_permissions=True, set_name=name)
    except frappe.DuplicateEntryError:
        frappe.db.rollback()
        frappe.clear_messages()
        return earlier_answer(name, log["action"], log["request"])
    with full_access():
        answer = fn(**given)
    entry.db_set("response", json.dumps(answer, default=str), update_modified=False)
    frappe.db.commit()
    return answer


def earlier_answer(name, action_name, request):
    entry = frappe.db.get_value("Billing API Call", name, ["action", "request", "response"], as_dict=True)
    if entry.action != action_name or entry.request != request:
        frappe.throw(_("This request_id was already used for a different request."))
    return json.loads(entry.response)


# ---------------------------------------------------------------- reading
@frappe.whitelist(methods=["GET", "POST"])
def get_account(customer):
    """Balance, open invoices and subscriptions of one customer."""
    check_access()
    if not frappe.db.exists("Customer", customer):
        raise frappe.DoesNotExistError(_("Customer {0} does not exist.").format(customer))
    balance = frappe.db.sql(
        """select ifnull(sum(amount), 0) from `tabPayment Ledger Entry`
           where party_type = 'Customer' and party = %s and company = %s and delinked = 0""",
        (customer, billing.settings().company))[0][0]
    return {
        "customer": customer,
        "customer_name": frappe.db.get_value("Customer", customer, "customer_name"),
        "balance": flt(balance, 2),  # below zero means the customer is in credit
        "open_invoices": frappe.get_all(
            "Sales Invoice", {"customer": customer, "docstatus": 1, "outstanding_amount": (">", 0)},
            ["name", "posting_date", "due_date", "grand_total", "outstanding_amount"], order_by="due_date, name"),
        "subscriptions": [describe(frappe.get_doc("Billing Subscription", n)) for n in frappe.get_all(
            "Billing Subscription", {"customer": customer}, order_by="name", pluck="name")],
    }


@frappe.whitelist(methods=["GET", "POST"])
def list_unpaid_invoices(overdue_only=0):
    """For a system that sends its own reminders. Oldest first, with who to contact."""
    check_access()
    due = {"due_date": ("<", nowdate())} if cint(overdue_only) else {}
    rows = frappe.get_all(
        "Sales Invoice", {"company": billing.settings().company, "docstatus": 1, "is_return": 0, "outstanding_amount": (">", 0), **due},
        ["name as invoice", "customer", "customer_name", "status", "posting_date", "due_date", "currency", "grand_total",
         "outstanding_amount", "contact_mobile"], order_by="due_date, name")
    today = getdate(nowdate())
    for row in rows:
        row.days_overdue = max((today - getdate(row.due_date)).days, 0)
        row.email = emails.address_of(row.customer)
        row.phone = row.pop("contact_mobile") or phone_of(row.customer)
    return rows


def phone_of(customer):
    contact = frappe.db.get_value("Customer", customer, "customer_primary_contact")
    return frappe.db.get_value("Contact", contact, "mobile_no") or frappe.db.get_value("Contact", contact, "phone") if contact else None


def describe(sub):
    return {f: sub.get(f) for f in ("name", "customer", "plan", "term_months", "quantity", "status", "start_date",
                                    "end_date", "next_bill_date", "billed_through", "reference")} | {"unit_price": sub.unit_price()}


# ---------------------------------------------------------------- customers and subscriptions
@action
def create_customer(customer_name, customer_type="Company", email=None, phone=None, tax_id=None, address=None, city=None):
    doc = frappe.get_doc({"doctype": "Customer", "customer_name": customer_name, "customer_type": customer_type,
                          "tax_id": tax_id}).insert(ignore_permissions=True)
    if address:
        place = frappe.get_doc({"doctype": "Address", "address_title": customer_name, "address_type": "Billing",
                                "address_line1": address, "city": city or "Georgetown", "is_primary_address": 1,
                                "country": frappe.get_cached_value("Company", billing.settings().company, "country"),
                                "links": [{"link_doctype": "Customer", "link_name": doc.name}]}).insert(ignore_permissions=True)
        doc.db_set("customer_primary_address", place.name)
    if email or phone:
        contact = frappe.get_doc({"doctype": "Contact", "first_name": customer_name, "is_primary_contact": 1,
                                  "links": [{"link_doctype": "Customer", "link_name": doc.name}]})
        if email:
            contact.append("email_ids", {"email_id": email, "is_primary": 1})
        if phone:
            contact.append("phone_nos", {"phone": phone, "is_primary_phone": 1})
        contact.insert(ignore_permissions=True)
        doc.db_set("customer_primary_contact", contact.name)
    return {"customer": doc.name}


@action
def create_subscription(customer, plan, term_months, quantity=1, start_date=None, custom_price=None, reference=None, invoice_now=0):
    billing.lock_customer(customer)
    priced = custom_price not in (None, "")
    if priced and not may_set_prices():
        raise frappe.PermissionError(_("Only a manager can give a custom price."))
    sub = frappe.get_doc({
        "doctype": "Billing Subscription", "customer": customer, "plan": plan, "term_months": str(term_months),
        "quantity": quantity, "start_date": start_date or nowdate(), "reference": reference,
        "use_custom_price": cint(priced), "custom_price": flt(custom_price) if priced else 0}).insert(ignore_permissions=True)
    note(sub, _("Started"))
    return finish(sub, invoice_now)


@action
def change_quantity(subscription, quantity, invoice_now=0):
    """Added seats are charged for the rest of the paid period. Removed seats stop at the next period."""
    return change(subscription, invoice_now, _("Quantity changed to {0}").format(cint(quantity)), quantity=cint(quantity))


@action
def suspend_subscription(subscription, reason=None):
    return change(subscription, 0, _("Suspended"), reason, status="Suspended", allowed=("Active",))


@action
def resume_subscription(subscription, invoice_now=0, reason=None):
    return change(subscription, invoice_now, _("Resumed"), reason, status="Active", allowed=("Suspended",))


@action
def cancel_subscription(subscription, end_date=None, reason=None):
    """Without a date it ends today. Nothing already invoiced is credited."""
    if end_date and getdate(end_date) > getdate(nowdate()):
        return change(subscription, 0, _("Set to end on {0}").format(end_date), reason, end_date=getdate(end_date))
    return change(subscription, 0, _("Cancelled"), reason, end_date=getdate(end_date or nowdate()), status="Cancelled")


@action(allowed=MANAGERS)
def change_price(subscription, price=None):
    """A price for this customer only, for one unit and the whole term. Empty goes back to the price list.
    It counts from the next invoice."""
    custom = price not in (None, "")
    if custom and flt(price) < 0:
        frappe.throw(_("The price cannot be below zero."))
    text = _("Price set to {0}").format(flt(price)) if custom else _("Back on the price list")
    return change(subscription, 0, text, use_custom_price=cint(custom), custom_price=flt(price) if custom else 0)


@action(allowed=MANAGERS)
def change_plan_price(plan, term_months, price):
    """The price list. New sales use it at once, existing customers from their next invoice."""
    if price in (None, "") or flt(price) < 0:
        frappe.throw(_("Give a price of zero or more."))
    doc = frappe.get_doc("Billing Plan", plan, for_update=True)
    row = doc.price_for(term_months)
    if row:
        row.price = flt(price)
    else:
        doc.append("prices", {"term_months": str(term_months), "price": flt(price)})
    doc.save(ignore_permissions=True)
    return {"plan": doc.name, "prices": {r.term_months: r.price for r in doc.prices}}


def may_set_prices():
    who = frappe.flags.billing_caller or frappe.session.user
    return who == "Administrator" or bool(MANAGERS & set(frappe.get_roles(who)))


def change(name, invoice_now, text, reason=None, allowed=("Active", "Suspended"), **values):
    customer = frappe.db.get_value("Billing Subscription", name, "customer")
    if not customer:
        raise frappe.DoesNotExistError(_("Subscription {0} does not exist.").format(name))
    billing.lock_customer(customer)
    sub = frappe.get_doc("Billing Subscription", name, for_update=True)
    if sub.status not in allowed:
        frappe.throw(_("{0} is {1}.").format(name, sub.status))
    if values.get("end_date"):
        values["end_date"] = max(values["end_date"], getdate(sub.start_date))
    sub.update(values)
    sub.save(ignore_permissions=True)
    note(sub, text, reason)
    return finish(sub, invoice_now)


def finish(sub, invoice_now):
    invoice = None
    if cint(invoice_now):
        charges = frappe.get_all("Billing Charge", {"subscription": sub.name, "status": "Pending"}, pluck="name")
        invoice = billing.bill_customer(sub.customer, getdate(nowdate()), {"subscriptions": [sub.name], "charges": charges})
        sub.reload()
    return {"subscription": describe(sub), "invoice": invoice}


# ---------------------------------------------------------------- money
@action
def create_invoice(customer, items, due_date=None):
    """A one-off sale. items: [{"item": "...", "quantity": 1, "rate": 1000, "description": "..."}]"""
    billing.lock_customer(customer)
    conf = billing.settings()
    doc = frappe.get_doc({
        "doctype": "Sales Invoice", "customer": customer, "company": conf.company, "posting_date": nowdate(),
        "due_date": due_date or frappe.utils.add_days(nowdate(), cint(conf.due_days)), "disable_rounded_total": 1,
        "ignore_pricing_rule": 1, "allocate_advances_automatically": 1, "items": item_rows(items)})
    doc.flags.ignore_permissions = True
    doc.insert()
    doc.submit()
    return invoice_answer(doc)


@action
def bill_customer_now(customer):
    """Invoice everything due for one customer."""
    name = billing.bill_customer(customer, getdate(nowdate()))
    return invoice_answer(frappe.get_doc("Sales Invoice", name)) if name else {"invoice": None}


@action
def record_payment(customer, amount, method, reference=None, invoice=None, received_on=None):
    """Pays the given invoice first, then the oldest. Anything left stays on the account for the next invoice."""
    billing.lock_customer(customer)
    company, amount = billing.settings().company, flt(amount, 2)
    if amount <= 0:
        frappe.throw(_("The amount must be more than zero."))
    day = getdate(received_on or nowdate())
    if day > getdate(nowdate()):
        frappe.throw(_("The payment date is in the future."))
    paid_to = frappe.db.get_value("Mode of Payment Account", {"parent": method, "company": company}, "default_account")
    if not paid_to or not frappe.db.get_value("Mode of Payment", method, "enabled"):
        frappe.throw(_("{0} is not a payment method here.").format(method))
    if reference and frappe.db.exists("Payment Entry", {"mode_of_payment": method, "reference_no": reference, "docstatus": 1}):
        frappe.throw(_("A {0} payment with reference {1} is already recorded.").format(method, reference))
    unpaid = frappe.get_all("Sales Invoice", {"customer": customer, "company": company, "docstatus": 1, "outstanding_amount": (">", 0)},
                            ["name", "outstanding_amount", "debit_to"], order_by="due_date, posting_date, name")
    if invoice:
        if invoice not in [i.name for i in unpaid]:
            frappe.throw(_("{0} is not an unpaid invoice of this customer.").format(invoice))
        unpaid.sort(key=lambda i: i.name != invoice)
    rows, left = [], amount
    for row in unpaid:
        part = min(left, flt(row.outstanding_amount, 2))
        if part > 0:
            rows.append({"reference_doctype": "Sales Invoice", "reference_name": row.name, "allocated_amount": part})
            left = flt(left - part, 2)
    doc = frappe.get_doc({
        "doctype": "Payment Entry", "payment_type": "Receive", "company": company, "posting_date": day,
        "mode_of_payment": method, "party_type": "Customer", "party": customer,
        "paid_from": unpaid[0].debit_to if unpaid else frappe.get_cached_value("Company", company, "default_receivable_account"),
        "paid_to": paid_to, "paid_amount": amount, "received_amount": amount, "source_exchange_rate": 1, "target_exchange_rate": 1,
        "reference_no": reference or frappe.generate_hash(length=10), "reference_date": day, "references": rows})
    doc.flags.ignore_permissions = True
    doc.insert()
    doc.submit()
    note(doc, _("Recorded"))
    return {"payment": doc.name, "applied": [{"invoice": r["reference_name"], "amount": r["allocated_amount"]} for r in rows],
            "left_on_account": left}


# ---------------------------------------------------------------- quotes
@action
def create_quote(customer, items, valid_till=None):
    """items take either {"item", "quantity", "rate"} or {"plan", "term_months", "quantity"} with an optional rate.
    "name" and "description" change the wording on paper. The usual validity applies when valid_till is empty."""
    billing.lock_customer(customer)
    company = billing.settings().company
    doc = frappe.get_doc({
        "doctype": "Quotation", "quotation_to": "Customer", "party_name": customer, "company": company, "order_type": "Sales",
        "transaction_date": nowdate(), "valid_till": valid_till,
        "ignore_pricing_rule": 1, "items": item_rows(items, plans=True)})
    doc.flags.ignore_permissions = True
    doc.insert()
    doc.submit()
    return {"quote": doc.name, "valid_till": doc.valid_till, "net_total": doc.net_total,
            "vat": doc.total_taxes_and_charges, "total": doc.grand_total}


@action
def accept_quote(quote):
    """The work now waits to be installed. Nothing is invoiced yet, unless the settings say to invoice on acceptance."""
    return on_quote(quote, quotes.accept(checked(quote)), _("Accepted"))


@action
def mark_installed(quote, installed_on=None):
    """Starts the subscriptions on the quote and raises the invoice."""
    return on_quote(quote, quotes.installed(checked(quote), installed_on), _("Installed"))


def checked(quote):
    if not frappe.db.exists("Quotation", quote):
        raise frappe.DoesNotExistError(_("Quote {0} does not exist.").format(quote))
    return quote


def on_quote(name, answer, text):
    note(frappe.get_doc("Quotation", name), text)
    return answer


def item_rows(items, plans=False):
    items = json.loads(items) if isinstance(items, str) else items
    if not items or not isinstance(items, list):
        frappe.throw(_("Give at least one item."))
    rows = []
    for number, item in enumerate(items, 1):
        row = {"qty": flt(item.get("quantity") or 1)}
        rate = item.get("rate")
        if plans and item.get("plan"):
            plan = frappe.get_doc("Billing Plan", item["plan"])
            price = plan.price_for(item.get("term_months"))
            if not price:
                frappe.throw(_("Item {0}: {1} is not sold for that term.").format(number, plan.name))
            row.update(item_code=plan.item, billing_plan=plan.name, term_months=str(item["term_months"]))
            rate = price.price if rate is None else rate
        elif item.get("item"):
            row["item_code"] = item["item"]
        else:
            frappe.throw(_("Item {0} needs a name.").format(number))
        if rate is None or flt(rate) < 0 or row["qty"] <= 0:
            frappe.throw(_("Item {0} needs a price and a quantity above zero.").format(number))
        row.update(rate=flt(rate), price_list_rate=flt(rate))
        if item.get("name"):
            row["item_name"] = item["name"]
        if item.get("description"):
            row["description"] = frappe.utils.escape_html(item["description"])
        rows.append(row)
    return rows


def invoice_answer(doc):
    return {"invoice": doc.name, "due_date": doc.due_date, "net_total": doc.net_total, "vat": doc.total_taxes_and_charges,
            "total": doc.grand_total, "outstanding": doc.outstanding_amount}
