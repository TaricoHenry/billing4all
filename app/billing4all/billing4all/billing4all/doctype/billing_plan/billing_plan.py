import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint


class BillingPlan(Document):
    def validate(self):
        terms = [cint(row.term_months) for row in self.prices]
        if len(terms) != len(set(terms)):
            frappe.throw(_("Each term can have only one price."))
        self.business_line = frappe.db.get_value("Item", self.item, "business_line")
        if not self.business_line:
            frappe.throw(_("Item {0} needs a business line first.").format(self.item))

    def price_for(self, term_months):
        """The price row for a term, or None when the plan is not sold for that term."""
        return next((row for row in self.prices if cint(row.term_months) == cint(term_months)), None)
