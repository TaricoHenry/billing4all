frappe.ui.form.on("Billing Subscription", {
	refresh(frm) {
		if (frm.is_new() || frm.doc.status === "Cancelled") return;
		const act = (action, args, done) =>
			frappe.call({
				method: `billing4all.api.${action}`,
				args: { subscription: frm.doc.name, ...args },
				type: "POST",
				freeze: true,
				callback: (r) => {
					const invoice = r.message.invoice;
					frappe.show_alert({ message: done + (invoice ? ` ${__("Invoice {0} raised.", [invoice])}` : ""), indicator: "green" });
					frm.reload_doc();
				},
			});
		const reason = { fieldname: "reason", label: __("Reason"), fieldtype: "Small Text", reqd: 1 };
		const invoice_now = { fieldname: "invoice_now", label: __("Invoice any charge now"), fieldtype: "Check", default: 1 };
		const ask = (label, fields, action, done) =>
			frm.add_custom_button(label, () => frappe.prompt(fields, (v) => act(action, v, done), label, label));

		if (frm.doc.status === "Active") {
			ask(__("Change seats"), [{ fieldname: "quantity", label: __("New number of seats"), fieldtype: "Int", reqd: 1, default: frm.doc.quantity }, invoice_now],
				"change_quantity", __("Seats changed."));
			ask(__("Suspend"), [reason], "suspend_subscription", __("Suspended."));
		} else {
			ask(__("Resume"), [reason, invoice_now], "resume_subscription", __("Resumed."));
		}
		ask(__("Cancel subscription"), [{ fieldname: "end_date", label: __("Last day of billing"), fieldtype: "Date", reqd: 1, default: frappe.datetime.get_today(),
			description: __("Money already invoiced is not credited.") }, reason], "cancel_subscription", __("Cancellation saved."));
	},
});
