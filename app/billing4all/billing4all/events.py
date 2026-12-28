"""Notices to other systems. Each event is saved in the same transaction as the change it describes, then sent
in order and retried until the receiver accepts it. An event can arrive more than once: use its id to skip repeats."""

import hashlib
import hmac
import json

import frappe
from frappe.utils import add_to_date, cint, now_datetime

MAX_ATTEMPTS = 20
FIELDS = {
    "Billing Subscription": ("plan", "term_months", "quantity", "status", "start_date", "end_date", "next_bill_date", "reference"),
    "Sales Invoice": ("posting_date", "due_date", "currency", "net_total", "total_taxes_and_charges", "grand_total", "outstanding_amount", "status"),
    "Payment Entry": ("posting_date", "mode_of_payment", "paid_amount", "unallocated_amount", "reference_no"),
    "Quotation": ("transaction_date", "valid_till", "currency", "grand_total"),
}


def queue(event, doc, **extra):
    if not frappe.db.get_single_value("Billing4All Settings", "notify_url"):
        return
    customer = doc.get("customer") or (doc.get("party") if doc.get("party_type") == "Customer" else None)
    data = {"name": doc.name, "customer": customer, **{f: doc.get(f) for f in FIELDS[doc.doctype]}, **extra}
    frappe.get_doc(
        {
            "doctype": "Billing Event",
            "event": event,
            "customer": customer,
            "reference_type": doc.doctype,
            "reference_name": doc.name,
            "next_try": now_datetime(),
            "payload": json.dumps({"event": event, "at": str(now_datetime()), "data": data}, default=str),
        }
    ).insert(ignore_permissions=True)
    frappe.enqueue("billing4all.events.send_pending", queue="short", enqueue_after_commit=True,
                   job_id="billing4all_events", deduplicate=True)


def on_invoice(doc, method=None):
    if doc.company == frappe.db.get_single_value("Billing4All Settings", "company"):
        queue("invoice.credited" if doc.is_return else "invoice.created", doc)


def on_payment(doc, method=None):
    if doc.payment_type != "Receive" or doc.party_type != "Customer":
        return
    queue("payment.received", doc)
    for row in doc.references:
        if row.reference_doctype == "Sales Invoice":
            invoice = frappe.get_doc("Sales Invoice", row.reference_name)
            if invoice.outstanding_amount <= 0:
                queue("invoice.paid", invoice)


def send_pending():
    """Oldest first. A notice that fails holds back later ones for the same customer, so the receiver never sees
    a resume before its suspend; other customers carry on."""
    import requests

    settings = frappe.get_single("Billing4All Settings")
    if not settings.notify_url:
        return
    lock = frappe.cache.lock("billing4all_events_lock", timeout=600, blocking=False)
    if not lock.acquire():
        return
    try:
        secret = (settings.get_password("notify_secret", raise_exception=False) or "").encode()
        stuck = set()
        for row in frappe.get_all("Billing Event", {"status": "Queued"}, ["name", "customer", "payload", "attempts", "next_try"],
                                  order_by="name asc", limit=200):
            if row.customer in stuck:
                continue
            if row.next_try and row.next_try > now_datetime():
                stuck.add(row.customer)
                continue
            body = row.payload.encode()
            values = {"attempts": cint(row.attempts) + 1}
            try:
                reply = requests.post(settings.notify_url, data=body, timeout=15, allow_redirects=False, headers={
                    "Content-Type": "application/json", "X-Billing-Event-Id": str(row.name),
                    "X-Billing-Signature": "sha256=" + hmac.new(secret, body, hashlib.sha256).hexdigest()})
                error = None if 200 <= reply.status_code < 300 else f"HTTP {reply.status_code}"
            except requests.RequestException as problem:
                error = str(problem)[:500]
            if error is None:
                values.update(status="Sent", sent_on=now_datetime(), last_error=None)
            else:
                stuck.add(row.customer)
                wait = min(2 ** values["attempts"], 360)  # minutes: 2, 4, 8 ... up to 6 hours
                values.update(last_error=error, next_try=add_to_date(now_datetime(), minutes=wait),
                              status="Failed" if values["attempts"] >= MAX_ATTEMPTS else "Queued")
            frappe.db.set_value("Billing Event", row.name, values)
            frappe.db.commit()
    finally:
        lock.release()
