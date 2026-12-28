import frappe
from frappe import _
from frappe.model.document import Document


def overdue_days(text):
    return sorted({int(part) for part in (text or "").replace(",", " ").split()})


class Billing4AllSettings(Document):
    def validate(self):
        try:
            days = overdue_days(self.reminder_days)
        except ValueError:
            days = [0]
        if any(d < 1 for d in days):
            frappe.throw(_("Write the reminder days as numbers above zero, for example 1, 7, 14."))
