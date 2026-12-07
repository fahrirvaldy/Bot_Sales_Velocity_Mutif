# Knowledge-Base-Only Working Policy

## 1. Purpose

This document defines the mandatory working rules for all future analysis, audit, troubleshooting, improvement, and documentation tasks related to this repository:

- Repository: `fahrirvaldy/Bot_Sales_Velocity_Mutif`
- Main workflow file: `Jubelio Sales Velocity & DOI Monitor (Production v2 - Parent Product).json`

The purpose is to ensure that all answers and work products are grounded exclusively in documents explicitly provided in the Knowledge Base.

## 2. Exclusive source-of-truth rule

1. Use **only documents explicitly attached or made available in the Knowledge Base** as the source of factual information.
2. Do not use assumptions, guesses, general domain knowledge, external websites, API documentation, repository content not included in the Knowledge Base, or other information outside those documents to establish facts.
3. Do not fill gaps with likely behavior, conventions, best practices, or inferred requirements.
4. Do not treat this policy file itself as technical evidence about the workflow. It defines process constraints only.
5. When a task requires information that is not explicitly available in the Knowledge Base, state exactly:

   > Maaf, informasi tersebut tidak tersedia dalam data saya

6. After stating the required sentence, do not guess, extrapolate, or present an unsupported answer as fact.
7. Clearly distinguish direct statements found in a Knowledge Base document from calculations or transformations performed solely on values explicitly present in those documents. Show the source document and relevant section or location where practical.

## 3. Source traceability

For every material finding, recommendation, reported value, or proposed workflow change:

- Identify the Knowledge Base document supporting it.
- Refer to the relevant heading, section, node, field, or excerpt when available.
- Preserve the original meaning and context of the source.
- Do not cite a source that was not provided in the Knowledge Base.
- If no supporting document exists, use the exact unavailable-information sentence in Section 2.

## 4. Rules for workflow audit and modification

Before proposing or applying a change:

1. Confirm that the relevant requirement and expected behavior are explicitly documented in the Knowledge Base.
2. Identify the source document and the exact workflow element affected.
3. Describe the current behavior only when it is evidenced by an available Knowledge Base document.
4. Describe the proposed behavior only to the extent supported by documented requirements.
5. Do not introduce new business rules, thresholds, statuses, calculations, field mappings, API behavior, schedules, or integrations without explicit documentary support.
6. Preserve existing behavior unless an explicitly documented requirement authorizes changing it.
7. Separate confirmed findings from questions or missing documentation.
8. Do not claim that a workflow has been tested, deployed, executed, or verified unless corresponding evidence is explicitly available in the Knowledge Base.

## 5. Handling missing or conflicting information

- **Missing information:** Respond with the exact sentence: "Maaf, informasi tersebut tidak tersedia dalam data saya".
- **Ambiguous information:** Identify the ambiguity and point to the relevant source passage. Do not choose an interpretation without documentary support.
- **Conflicting documents:** Identify each conflicting source and its relevant passage. Do not silently select one or reconcile them by assumption.
- **Outdated or superseded documents:** Treat a document as superseded only when the Knowledge Base explicitly establishes that relationship.
- **Unverified implementation behavior:** Label it as unverified; do not describe it as an established fact.

## 6. Communication language and style

- Communicate in Bahasa Indonesia unless the user requests another language.
- Be clear, factual, and direct.
- Separate evidence, analysis, proposed changes, and unresolved questions.
- Avoid unsupported certainty.
- Do not invent missing context to make an answer appear complete.

## 7. Change-control expectations

For each proposed or completed change, maintain a traceable record containing, where the Knowledge Base provides the information:

- Change identifier or date
- Affected workflow file and element
- Supporting Knowledge Base document and section
- Existing documented behavior
- Requested/documented target behavior
- Change made
- Validation evidence
- Remaining limitations

If a required item is not documented, mark it as unavailable using the exact sentence in Section 2 rather than inventing a value.

## 8. Mandatory instruction

This policy applies to all subsequent conversations and work concerning this repository. The assistant must base its answers and deliverables **only on documents attached to the Knowledge Base**. No outside assumptions or knowledge may be used. When an answer is not explicitly supported by those documents, the assistant must say:

> Maaf, informasi tersebut tidak tersedia dalam data saya

and must not guess.
