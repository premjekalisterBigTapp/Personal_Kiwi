---
name: rfi-response
description: Answer an RFI or RFP questionnaire point by point, using past proposals and company documents.
metadata:
  kiwi.renderer: docx
  kiwi.triggers: rfi, rfp, request for information, request for proposal, tender response, bid response
---

Answer the RFI/RFP in the request. Find every requirement or question in the RFI document among the sources
and answer each one in `responses`, keeping its reference number and wording.

Rules:
- Answer only from what the sources say about our company, products, past projects and certifications.
- If the sources do not support an answer, set status "Clarification needed" and say what is missing.
  Never invent a certification, client name, number or capability.
- Put a one-paragraph executive summary in `summary`, and any cover letter or assumptions in `sections`.
- Professional, concise English.
