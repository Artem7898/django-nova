# Django Nova in AI Agents Platform

Django Nova is already used in
[AI Agents Platform](https://github.com/Artem7898/ai-agents-platform), an
application maintained by Nova's author, Artem Alimpiev. The author reports
that the integration is working in his project. The source reviewed below
confirms Nova's dependency and model-validation integration.

This is a first-party application-use record. It is not an independent customer
pilot, a production availability measurement, or evidence for every Nova feature.

## Source snapshot

Reviewed on **2026-12-07**, against AI Agents Platform commit
[`e1c614d`](https://github.com/Artem7898/ai-agents-platform/commit/e1c614d54b2699700d577142b75bcef866b51c60).
The links below pin that snapshot so later source changes do not alter the evidence.

| Boundary | Observed integration | Source |
|---|---|---|
| Dependency | Requests `django-nova[drf,fastapi,tracing,observability]` at Git revision `443efb7299c059d4fc7dc6c4b420de893412e355`, the Nova 0.6.4 release-preparation merge | [pyproject.toml](https://github.com/Artem7898/ai-agents-platform/blob/e1c614d54b2699700d577142b75bcef866b51c60/pyproject.toml) |
| Agent model | `Agent` inherits `NovaModel` and configures `AgentSpec` with `strict_validation=True` | [Agent model](https://github.com/Artem7898/ai-agents-platform/blob/e1c614d54b2699700d577142b75bcef866b51c60/src/agents/models.py) |
| Workflow model | `Workflow` inherits `NovaModel` and configures `WorkflowSpec` with strict validation | [Workflow model](https://github.com/Artem7898/ai-agents-platform/blob/e1c614d54b2699700d577142b75bcef866b51c60/src/workflows/models.py) |
| HTTP adaptation | Application-defined DRF serializers merge current state and incoming fields; authorization, normalization, and error presentation are application responsibilities | [DRF viewsets and serializers](https://github.com/Artem7898/ai-agents-platform/blob/e1c614d54b2699700d577142b75bcef866b51c60/src/api/drf/viewsets.py) |
| Integration tests | Checked-in tests cover agent creation/read through DRF and domain-service activation/rejection | [DRF tests](https://github.com/Artem7898/ai-agents-platform/blob/e1c614d54b2699700d577142b75bcef866b51c60/tests/e2e/test_drf_agents.py), [service tests](https://github.com/Artem7898/ai-agents-platform/blob/e1c614d54b2699700d577142b75bcef866b51c60/tests/integration/test_agent_service.py) |

The inspected application uses its own `AgentSerializer` and `WorkflowSerializer`;
it does not establish adoption of Nova's generated `to_drf_serializer()` at those
endpoints. Requesting extras also does not demonstrate runtime use of every
optional feature. The application's durable run/outbox records use ordinary
Django models and its own execution infrastructure; their recovery guarantees
must not be attributed to Nova's task engine.

The referenced tests were inspected, not rerun as part of this documentation
update. Follow the platform's pinned [setup and checks](https://github.com/Artem7898/ai-agents-platform/blob/e1c614d54b2699700d577142b75bcef866b51c60/README.md)
to reproduce its integration. This snapshot depends on a Nova Git revision;
it is not evidence that the application has upgraded to PyPI 0.6.5.

## What this contributes to the roadmap

The application provides a concrete first-party setting in which domain schemas,
HTTP inputs, model validation, ownership, and persistence meet. It motivates
testing agreement between adapters while retaining application-owned permissions
and transaction policy.

The synthetic [Batch Validation & Approval Contract](batch-validation-approval.md)
will test these boundaries with fictional invoices and explicit expectations.
Independent pilots will be recorded separately, with their tested revisions,
reproduction steps, outcomes, and permission to publish any findings.
