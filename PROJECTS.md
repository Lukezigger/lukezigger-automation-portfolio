# Evidence index

| Item | Type | What is public | Evidence status |
|---|---|---|---|
| [AI consultation endpoint](n8n-workflows/ai-consultation-engine/) | LukeZigger workflow | JSON, tests, test double, logs, screenshots | Tested 4 Oct 2026, n8n 2.41.6, 10/10 (mock model; no live Gemini call) |
| [WhatsApp lead qualification](n8n-workflows/whatsapp-lead-qualification/) | LukeZigger demo workflow | JSON, logs, screenshots | Tested 4 Oct 2026, 5/5 |
| [Call outcome → CRM → follow-up](n8n-workflows/calling-agent-crm-followup/) | LukeZigger demo workflow | JSON, tests, mock CRM, logs, screenshots | Tested 4 Oct 2026, 6/6 (mock CRM) |
| [Monday.com × Adobe Express automation](projects/monday-adobe-automation/) | Client project, sanitized | Python source, tests, test log | Tested 27 Nov 2026, Linux: 81 passed, 0 failed, 15 skipped (private client assets, labelled in the log); production evidence confidential |
| [Canadian B2B data platform](projects/canada-b2b-data-platform.md) | Client project, anonymized | Case study, logical architecture | Privately verified checkpoint; client evidence confidential ([statement](projects/canada-b2b-evidence-statement.md)) |
| [Multi-agent control plane](architecture/multi-agent-control-plane.md) | Design note | Diagram and principles | No runtime claim |

## Terms used

- **Tested:** the test output is in this repository and you can rerun it.
- **Privately verified:** checked against records that cannot be published. You cannot verify these from here.
- **Design note:** reasoning only, not evidence that a system exists.

No client outcomes, revenue figures, testimonials or certifications are claimed anywhere in this repository.
