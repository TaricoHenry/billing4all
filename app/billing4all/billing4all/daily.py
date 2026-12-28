"""The nightly work, in order. One step failing does not stop the next."""

import frappe
from frappe.utils import getdate, nowdate

from billing4all import billing, emails, overdue


def start():
    if frappe.db.get_single_value("Billing4All Settings", "company"):
        frappe.enqueue("billing4all.daily.run", queue="long", timeout=3600, job_id="billing4all_daily", deduplicate=True)


def run(today=None):
    today, result = getdate(today or nowdate()), {}

    def step(title, work):
        try:
            answer = work()
            frappe.db.commit()
            return answer
        except Exception:
            frappe.db.rollback()
            frappe.log_error(title=f"Nightly billing: {title} failed")
            frappe.db.commit()

    step("open the next year", lambda: billing.ensure_year(today))
    step("resume after payment", lambda: overdue.resume_paid(today=today))
    if billing.settings().auto_bill:
        result = step("billing", lambda: billing.run(today)) or {}
    step("reminders", lambda: overdue.remind(today))
    result["suspended"] = step("suspension", lambda: overdue.suspend(today)) or []
    step("renewal notices", lambda: emails.renewal_notices(today))
    step("staff summary", lambda: emails.staff_summary(today, result))
    return result
