# Provenance Guard — Planning Document

## Architecture Narrative

A piece of text enters via `POST /submit` carrying a `text` body and a `creator_id`. The submission layer assigns a UUID as `content_id`, then fans the raw text out to two independent detection signals running in sequence. Signal 1 is an LLM call to Groq (llama-3.3-70b-versatile) that asks the model to assess whether the passage reads as human- or AI-generated, returning a numeric score 0–1 (1 = certainly AI). Signal 2 is a local stylometric analyser that computes sentence-length variance, type-token ratio, and punctuation density — properties that differ reliably between uniform AI prose and irregular human writing — and returns its own 0–1 score. The confidence scorer weights the two signals (60 % LLM, 40 % stylometric) into a single `confidence` value. That value is mapped to one of three transparency label variants. The result, both raw signal scores, the label text, and the status are written to the SQLite audit log. The full structured response is returned to the caller. Appeals arrive at `POST /appeal` with a `content_id` and `creator_reasoning`; the system updates the matching log row's status to `under_review`, appends the reasoning, and returns a confirmation.

## Architecture

```
POST /submit
    │
    ▼
[Input Validation]
    │  text, creator_id → assign content_id
    ▼
[Signal 1 — LLM (Groq)]         [Signal 2 — Stylometrics]
  prompt → llm_score 0..1          sentence variance
                                   type-token ratio        → stylo_score 0..1
                                   punctuation density
    │                                       │
    └──────────────┬────────────────────────┘
                   ▼
         [Confidence Scorer]
           confidence = 0.6·llm + 0.4·stylo
                   │
                   ▼
         [Label Generator]
           confidence ≥ 0.70 → "Likely AI-Generated"  label
           confidence ≤ 0.35 → "Likely Human-Written" label
           otherwise         → "Uncertain"             label
                   │
                   ▼
         [Audit Log — SQLite]
           INSERT row (content_id, creator_id, timestamp,
                       llm_score, stylo_score, confidence,
                       attribution, label_variant, status)
                   │
                   ▼
         JSON response → caller

POST /appeal
    │
    ▼
[Lookup content_id in audit log]
    │
    ▼
[Update status = "under_review", store creator_reasoning]
    │
    ▼
[Audit Log — append appeal entry]
    │
    ▼
JSON confirmation → caller
```

---

## Detection Signals

### Signal 1 — LLM-based Classification (Groq)

**What it measures:** Holistic semantic and stylistic coherence. The LLM has learned what AI-generated prose sounds like (hedged assertions, smooth transitions, uniform register) and can pick up on it even when individual sentences look normal.

**Output:** A JSON object `{"score": <float 0..1>, "reasoning": "<string>"}` where 1.0 = the model is certain the text is AI-generated.

**Blind spots:** The LLM can be fooled by highly edited AI output or by formal human writing (legal briefs, academic abstracts). It's also susceptible to prompt injection if the submitted text contains instructions.

### Signal 2 — Stylometric Heuristics

**What it measures:** Three statistical properties:
- **Sentence-length variance**: AI writing tends to cluster around a consistent sentence length; humans are messier.
- **Type-token ratio (TTR)**: Vocabulary diversity. AI models oversample frequent words, lowering TTR.
- **Punctuation density**: Human writers use em-dashes, ellipses, and fragments; AI tends toward clean comma/period prose.

**Output:** A float 0–1. Each sub-metric is normalized to 0–1 (where 1 = more AI-like) and averaged.

**Blind spots:** A professional human writer working in a formal register (essays, legal prose) may have low variance and low punctuation density, falsely elevating the score. Short texts (<50 words) don't provide enough variance data to be reliable.

---

## Uncertainty Representation

| confidence range | interpretation | label variant |
|---|---|---|
| ≥ 0.70 | strong evidence of AI | Likely AI-Generated |
| 0.36 – 0.69 | signals conflict or text is ambiguous | Uncertain |
| ≤ 0.35 | strong evidence of human authorship | Likely Human-Written |

A score of 0.60 means the LLM leans AI but stylometrics are inconclusive — the system is genuinely unsure and says so. A score of 0.51 lands in "Uncertain" and produces an explicit uncertainty label; it does **not** trigger the AI label. This asymmetry is intentional: false positives (labelling a human's work as AI) are more harmful than false negatives on a creative platform.

Raw signal scores are kept separate in the log so reviewers can see where disagreement came from.

---

## Transparency Label Variants

All three variants are returned in the `label` field of the `/submit` response. The label text shown to a reader on the platform:

**High-confidence AI (confidence ≥ 0.70)**
> "⚠️ AI-Generated Content — Our analysis found strong indicators that this submission was produced by an AI writing tool (confidence: {confidence}%). If you are the author and believe this is incorrect, you can submit an appeal."

**High-confidence Human (confidence ≤ 0.35)**
> "✅ Human-Written — Our analysis found strong indicators that this content was written by a person (confidence: {100 - confidence}% human). Attribution scores are not perfect; creators may always appeal."

**Uncertain (0.36 – 0.69)**
> "🔍 Attribution Unclear — Our system was unable to determine with confidence whether this content is human- or AI-written. It will be displayed without a definitive label. Creators may submit an appeal to provide additional context."

---

## Appeals Workflow

- **Who can appeal:** Any creator who submitted the content (identified by `creator_id` + `content_id`).
- **What they provide:** `content_id` and `creator_reasoning` (free-text explanation, e.g. "I am a non-native English speaker writing in a formal register").
- **What the system does:**
  1. Looks up the audit log row by `content_id`.
  2. Updates `status` from `classified` → `under_review`.
  3. Stores `creator_reasoning` in the row.
  4. Writes a second audit log entry of type `appeal` with a timestamp.
  5. Returns `{"status": "appeal_received", "content_id": "..."}`.
- **Human reviewer view:** `GET /log` returns all entries including status and reasoning fields, filtered/sorted by timestamp. An `under_review` status signals work for a human moderator.
- **No automated re-classification** — the human reviewer makes the final call.

---

## Anticipated Edge Cases

1. **Formal human academic writing** — An essay or thesis abstract may have low sentence-length variance and formal vocabulary, pushing the stylometric score high. Combined with an LLM that reads it as polished, it could land in the "Uncertain" or even "Likely AI" bucket. The asymmetric threshold (0.70 vs 0.35) and the appeals workflow exist specifically for this case.

2. **Very short text (<30 words)** — A haiku or a tweet-length post gives the stylometric analyser almost no data. Variance over three sentences is meaningless. The system will detect this condition, cap the stylometric weight at 20 % (giving 80 % to the LLM), and add a `low_data_warning: true` flag to the response.

3. **Text that explicitly claims to be AI-generated** — A creator might submit "Here is my AI-assisted poem:" followed by their work. The LLM signal may anchor on the framing rather than the poem itself. Mitigation: the prompt instructs the LLM to evaluate only the writing properties, not meta-statements.

---

## AI Tool Plan

### M3 — Submission endpoint + Signal 1
- **Spec sections provided:** Detection Signals (Signal 1), Architecture diagram.
- **What I asked for:** Flask app skeleton with `POST /submit` stub + `llm_signal()` function using Groq.
- **Verification:** Call `llm_signal()` directly on 2 known inputs before wiring into endpoint. Check the score is a float in [0, 1].

### M4 — Signal 2 + Confidence Scoring
- **Spec sections provided:** Detection Signals (Signal 2), Uncertainty Representation, Architecture diagram.
- **What I asked for:** `stylometric_signal()` function + `compute_confidence()` combiner.
- **Verification:** Run all 4 test inputs from the spec; print both raw scores side by side. Confirm clearly-AI text scores ≥ 0.70 and clearly-human text scores ≤ 0.35.

### M5 — Production layer
- **Spec sections provided:** Transparency Label Variants, Appeals Workflow, Architecture diagram.
- **What I asked for:** `generate_label()` function + `POST /appeal` endpoint.
- **Verification:** Hit `/submit` with inputs that cover all three confidence bands; confirm all three label variants appear. Submit an appeal and verify `/log` shows `under_review` status and `appeal_reasoning` field.
