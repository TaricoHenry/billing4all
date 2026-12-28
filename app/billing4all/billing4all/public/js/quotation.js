frappe.ui.form.on("Quotation", {
	refresh(frm) {
		if (frm.doc.docstatus === 1 && !frm.doc.accepted_on && ["Open", "Replied"].includes(frm.doc.status)) {
			frm.add_custom_button(__("Accept and invoice"), () =>
				frappe.confirm(__("Raise the invoice and start any subscriptions on this quote?"), () =>
					frappe.call({
						method: "billing4all.api.accept_quote",
						args: { quote: frm.doc.name },
						type: "POST",
						freeze: true,
						callback: (r) => frappe.set_route("Form", "Sales Invoice", r.message.invoice),
					})
				)
			).addClass("btn-primary");
		}
	},
});

async function fill_from_plan(frm, cdt, cdn) {
	const row = locals[cdt][cdn];
	if (!row.billing_plan || !row.term_months) return;
	const { message } = await frappe.call("billing4all.quotes.plan_price", {
		billing_plan: row.billing_plan,
		term_months: row.term_months,
	});
	if (message.rate === null) {
		frappe.msgprint(__("{0} is not sold for that term.", [row.billing_plan]));
		return;
	}
	await frappe.model.set_value(cdt, cdn, "item_code", message.item_code);
	await frappe.after_ajax();
	await frappe.model.set_value(cdt, cdn, "rate", message.rate);
}

frappe.ui.form.on("Quotation Item", { billing_plan: fill_from_plan, term_months: fill_from_plan });
