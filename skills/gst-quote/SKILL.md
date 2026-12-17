---
name: gst-quote
description: Prepare a GST quotation or proforma invoice in Excel. Amounts and tax are calculated by Kiwi, not the model.
metadata:
  kiwi.renderer: xlsx-quote
  kiwi.triggers: quotation, quote, proforma, invoice, estimate
---

Fill in a quotation from the request. Copy quantities, rates and GST rates exactly as given; do not
compute totals or tax, Kiwi does that. Use "" for anything not given. supplier_state is our company's state if the sources
or request say it. Notes: validity, payment and delivery terms if stated.
