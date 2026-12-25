# Assistant and duration baseline

The **AI Assistant** page answers questions about one analysed change from stored evidence.

## Evidence

The evidence is the content of the change's [passport](change-passport.md), as numbered items:
statements, findings, checks, dependencies, risk reasons, compatibility, contract and
experiment results, post-deployment results, and what is missing. People's names are left out.
Each statement in an answer shows the items it cites, linked to their page.

## Prepared questions (no model)

Seven questions are answered by fixed rules, on the server, at no cost. Statements are marked
**fact** (copied from evidence), **inference** or **recommendation**. When the evidence has
nothing, the answer says that this does not show there is nothing.

## Free-form questions (optional model)

Off by default, and needs both:

1. A server key: `DBCL_ANTHROPIC_API_KEY` (`DBCL_AI_MODEL`, default `claude-opus-5-6`). `DBCL_ASSISTANT_RATE_PER_HOUR` limits questions.
2. An organization administrator allowing it on the page.

This is a **paid** service. Each question sends the question and the change's evidence (object
names, statements, normalised queries, results) to Anthropic. The default model requires
30-day data retention at the provider, so it cannot be used under zero data retention.
Questions need the developer role and are limited to 20 per organization per hour.

The model has no tools and cannot read or change anything. Citations to ids that do not exist
are removed, and a "fact" left without one is shown as **unsupported**. A real id does not prove
that the evidence supports the sentence: check it. Nothing stores the question or the answer;
the audit log records the model, prompt version and a hash of the evidence. If the model
declines, the provider may answer with another model; the answer names the one that did.

**This has not been run against the real provider.** To try it (one paid request):

```bash
cd backend
DBCL_LIVE_AI=1 DBCL_ANTHROPIC_API_KEY=your-key uv run pytest -q tests/test_assistant.py -k live
```

## Duration baseline

`GET /api/v1/organizations/{org}/projects/{project}/duration-model?connection_id=…` compares
the durations reported at [verification](post-deployment-verification.md) with the predicted
ranges. From 5 samples of one connection it computes the median ratio of actual to predicted,
and offers it only if leaving each sample out in turn shows it would have been closer. The
response lists the samples used. Nothing applies the correction to estimates, and there is no
page for it yet. No data crosses organizations.

## Not built

No other learned models (query regression, anomalies, forecasting, risk, classification,
ranking): there is no data to train or evaluate them. Query regression stays rule-based.
