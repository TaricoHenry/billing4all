import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import add_days, add_months, cint, date_diff, flt, getdate, nowdate

from billing4all import events

CATCH_UP = "Charge the missed periods too"


class BillingSubscription(Document):
    def validate(self):
        if cint(self.quantity) < 1:
            frappe.throw(_("Quantity must be at least 1."))
        if self.end_date and getdate(self.end_date) < getdate(self.start_date):
            frappe.throw(_("The end date cannot be before the start date."))
        if not self.use_custom_price and not self.plan_doc().price_for(self.term_months):
            frappe.throw(_("{0} has no price for a {1} month term.").format(self.plan, self.term_months))
        if self.status != "Suspended":
            self.suspended_for_debt = 0
        before = self.get_doc_before_save()
        if before:
            self._check_change(before)
            if before.status == "Suspended" and self.status == "Active" and not self._catches_up():
                self._skip_missed_periods()
        self.set_dates()

    def _check_change(self, before):
        if before.status == "Cancelled" and self.status != "Cancelled":
            frappe.throw(_("A cancelled subscription cannot be reopened. Start a new one."))
        if not cint(before.periods_billed):
            return
        # Periods are counted from the start date, so it and the term cannot move once billing has begun.
        for field in ("customer", "plan", "term_months", "start_date"):
            if str(before.get(field)) != str(self.get(field)):
                frappe.throw(
                    _("{0} cannot change after the first invoice. End this subscription and start a new one.").format(
                        self.meta.get_label(field)
                    )
                )

    def on_update(self):
        before = self.get_doc_before_save()
        if not before:
            events.queue("subscription.created", self)
            return
        if before.status != self.status:
            name = {"Active": "resumed", "Suspended": "suspended", "Cancelled": "cancelled"}[self.status]
            events.queue(f"subscription.{name}", self)
        if cint(before.quantity) != cint(self.quantity):
            events.queue("subscription.quantity_changed", self, previous_quantity=before.quantity)
        if self.status == "Active" and (before.status != "Active" or cint(self.quantity) > cint(before.quantity)):
            self.charge_uncovered_seats(getdate(nowdate()))

    # ---- periods
    def set_dates(self):
        billed = cint(self.periods_billed)
        self.next_bill_date = self.period(billed)[0]
        self.billed_through = self.period(billed - 1)[1] if billed else None

    def period(self, number):
        """First and last day of period `number` (0 is the first). Always counted from the start date, so a
        subscription that starts on the 31st returns to the 31st after a short month."""
        term = cint(self.term_months)
        start = getdate(add_months(self.start_date, number * term))
        return start, getdate(add_days(add_months(self.start_date, (number + 1) * term), -1))

    # ---- suspend and resume
    def _catches_up(self):
        return frappe.get_cached_value("Business Line", self.plan_doc().business_line, "on_resume") == CATCH_UP

    def _skip_missed_periods(self):
        """Move past every period that began while suspended. charge_uncovered_seats then bills what is left of
        the current one, from today."""
        today = getdate(nowdate())
        while self.period(cint(self.periods_billed))[0] < today:
            self.periods_billed = cint(self.periods_billed) + 1

    # ---- part periods
    def charge_uncovered_seats(self, today):
        """Charge seats that no invoice covers yet for the paid-up periods still running, by the day."""
        number = cint(self.periods_billed) - 1
        while number >= 0:
            start, end = self.period(number)
            if end < today:
                return
            extra = cint(self.quantity) - self.seats_covered(end)
            if extra > 0:
                first = max(start, today)
                days, length = date_diff(end, first) + 1, date_diff(end, start) + 1
                rate = flt(self.unit_price() * days / length, 2)
                note = "" if days == length else f" ({days} of {length} days)"
                if rate:
                    frappe.get_doc(
                        {
                            "doctype": "Billing Charge",
                            "customer": self.customer,
                            "subscription": self.name,
                            "item": self.plan_doc().item,
                            "quantity": extra,
                            "rate": rate,
                            "description": f"{self.plan}, {first:%d %b %Y} to {end:%d %b %Y}{note}",
                            "period_start": first,
                            "period_end": end,
                        }
                    ).insert(ignore_permissions=True)
            number -= 1

    def seats_covered(self, period_end):
        invoiced = frappe.db.sql(
            """select ifnull(sum(line.qty), 0) from `tabSales Invoice Item` line
               join `tabSales Invoice` inv on inv.name = line.parent
               where line.billing_subscription = %s and line.period_end = %s and inv.docstatus < 2 and inv.is_return = 0""",
            (self.name, period_end),
        )[0][0]
        waiting = frappe.db.sql(
            """select ifnull(sum(quantity), 0) from `tabBilling Charge`
               where subscription = %s and period_end = %s and status = 'Pending'""",
            (self.name, period_end),
        )[0][0]
        return cint(invoiced) + cint(waiting)

    # ---- price
    def plan_doc(self):
        return frappe.get_cached_doc("Billing Plan", self.plan)

    def unit_price(self):
        if self.use_custom_price:
            return flt(self.custom_price)
        row = self.plan_doc().price_for(self.term_months)
        if not row:
            frappe.throw(_("{0} has no price for a {1} month term.").format(self.plan, self.term_months))
        return flt(row.price)

    def on_trash(self):
        if cint(self.periods_billed):
            frappe.throw(_("This subscription has been billed. Cancel it instead of deleting it."))
